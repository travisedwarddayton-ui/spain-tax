"""Accuracy evaluation LangGraph — Layer 2 (reference) + Layer 3 (judge).

Distinct from the comprehensive_ontology_validation_graph (Layer 1, structural).
This graph asks: do the persisted :Deduction nodes describe Spanish tax
law correctly? — versus Layer 1 which asks: are they well-formed?

Pipeline:

    START
      ↓
    phase_0_load_golden        # read spec/golden_deductions.yaml
    phase_1_load_extracted     # MATCH (d:Deduction) ... RETURN
      ↓
    phase_2_identity_match     # A1: golden ↔ extracted
      ↓
    phase_3_score_a2_numeric   # ±2% rate/cap/flat_amount
    phase_4_score_a3_elig      # Jaccard requires_attributes
    phase_5_score_a4_citation  # CITES overlap (with article-stem tolerance)
      ↓
    phase_6_select_judge       # pick 30 random non-golden :Deduction
    phase_7_load_rulings       # read :JudgeRuling rows from prior judge passes
    phase_8_score_a5_judge     # approve/weak/reject → score
      ↓
    phase_9_aggregate_gate     # overall pass/fail
    phase_10_persist           # :AccuracyRun + per-axis :AccuracyAxis +
                                # :JudgeQueueItem (queue for Claude to grade)
    phase_11_report            # markdown summary
      ↓
    END

The graph is idempotent — re-running picks up new :JudgeRuling rows that
the Claude judge has persisted since the prior run. A5 progresses across
sessions as rulings accumulate.
"""

from __future__ import annotations
import asyncio
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Optional, TypedDict
import operator

from langgraph.graph import StateGraph, END

from spain_tax.services.falkor import query_corpus
from spain_tax.services.accuracy_eval import (
    GoldenDeck, GoldenSpec, IdentityMatch, AxisResult,
    load_golden_deck, match_golden,
    score_a1_identity, score_a2_numeric, score_a3_eligibility,
    score_a4_citation, select_judge_samples, score_a5_judge,
    overall_gate,
)


# ═════════════════════════════════════════════════════════════════════
# State
# ═════════════════════════════════════════════════════════════════════
class AccuracyState(TypedDict, total=False):
    run_id: str
    started_at: datetime
    golden_yaml_path: str
    n_judge_samples: int
    judge_sample_seed: int
    persist_to_graph: bool

    # Loaded data
    golden_deck: GoldenDeck
    extracted_by_cid: dict[str, dict]
    extracted_list: list[dict]

    # Intermediate
    matches: list[IdentityMatch]
    judge_samples: list[dict]
    rulings: list[dict]

    # Axis scores
    axis_results: Annotated[list[AxisResult], operator.add]

    # Final
    overall_passed: bool
    failing_axes: list[str]
    report_md: Optional[str]
    report_md_path: Optional[str]


# ═════════════════════════════════════════════════════════════════════
# Phase 0 — load golden deck from YAML
# ═════════════════════════════════════════════════════════════════════
async def phase_0_load_golden(state: AccuracyState) -> dict:
    path = state.get("golden_yaml_path") or "spec/golden_deductions.yaml"
    deck = load_golden_deck(path)
    return {"golden_deck": deck}


# ═════════════════════════════════════════════════════════════════════
# Phase 1 — load extracted :Deduction snapshot
# ═════════════════════════════════════════════════════════════════════
async def phase_1_load_extracted(state: AccuracyState) -> dict:
    rows = await query_corpus(
        """
        MATCH (d:Deduction)
        OPTIONAL MATCH (d)-[:CITES]->(n:Norm)
        OPTIONAL MATCH (d)-[:EXTRACTED_FROM]->(p:PdfDoc)
        RETURN d.canonical_id AS canonical_id,
                coalesce(d.name, '') AS name,
                coalesce(d.tax, '') AS tax,
                coalesce(d.scope, '') AS scope,
                coalesce(d.formula_type, '') AS formula_type,
                coalesce(d.formula_template_json, '{}') AS formula_template_json,
                coalesce(d.description_es, '') AS description_es,
                coalesce(d.requires_attributes, []) AS requires_attributes,
                coalesce(d.confidence, 'high') AS confidence,
                coalesce(d.seed_status, '') AS seed_status,
                p.sha256 AS extracted_from_sha,
                collect(DISTINCT n.canonical_id) AS citations
        """, {})
    extracted_list = [dict(r) for r in rows]
    by_cid = {r["canonical_id"]: r for r in extracted_list}
    return {"extracted_list": extracted_list, "extracted_by_cid": by_cid}


# ═════════════════════════════════════════════════════════════════════
# Phase 2 — identity matching (A1 prep)
# ═════════════════════════════════════════════════════════════════════
async def phase_2_identity_match(state: AccuracyState) -> dict:
    deck = state["golden_deck"]
    extracted = state["extracted_by_cid"]
    matches = [match_golden(g, extracted) for g in deck.deductions]
    a1 = score_a1_identity(deck, matches)
    return {"matches": matches, "axis_results": [a1]}


# ═════════════════════════════════════════════════════════════════════
# Phases 3-5 — A2, A3, A4 scoring (deterministic, fast)
# ═════════════════════════════════════════════════════════════════════
async def phase_3_score_a2(state: AccuracyState) -> dict:
    return {"axis_results": [score_a2_numeric(state["golden_deck"], state["matches"])]}


async def phase_4_score_a3(state: AccuracyState) -> dict:
    return {"axis_results": [score_a3_eligibility(state["golden_deck"], state["matches"])]}


async def phase_5_score_a4(state: AccuracyState) -> dict:
    return {"axis_results": [score_a4_citation(state["golden_deck"], state["matches"])]}


# ═════════════════════════════════════════════════════════════════════
# Phase 6 — select 30 random non-golden samples for Claude judge
# ═════════════════════════════════════════════════════════════════════
async def phase_6_select_judge(state: AccuracyState) -> dict:
    n = int(state.get("n_judge_samples") or 30)
    seed = int(state.get("judge_sample_seed") or 0)
    samples = select_judge_samples(state["extracted_list"], state["golden_deck"],
                                     n=n, seed=seed)
    return {"judge_samples": samples}


# ═════════════════════════════════════════════════════════════════════
# Phase 7 — load existing :JudgeRuling rows
# ═════════════════════════════════════════════════════════════════════
async def phase_7_load_rulings(state: AccuracyState) -> dict:
    rows = await query_corpus(
        """
        MATCH (jr:JudgeRuling)
        RETURN coalesce(jr.canonical_id, '') AS canonical_id,
                coalesce(jr.verdict, '') AS verdict,
                coalesce(jr.reason, '') AS reason,
                coalesce(jr.judged_at, '') AS judged_at,
                coalesce(jr.judged_by, '') AS judged_by
        ORDER BY jr.judged_at DESC
        """, {})
    rulings = [dict(r) for r in rows]
    return {"rulings": rulings}


# ═════════════════════════════════════════════════════════════════════
# Phase 8 — A5 scoring
# ═════════════════════════════════════════════════════════════════════
async def phase_8_score_a5(state: AccuracyState) -> dict:
    return {"axis_results": [score_a5_judge(state["golden_deck"], state["rulings"])]}


# ═════════════════════════════════════════════════════════════════════
# Phase 9 — aggregate gate
# ═════════════════════════════════════════════════════════════════════
async def phase_9_aggregate(state: AccuracyState) -> dict:
    axes = state.get("axis_results") or []
    passed, failing = overall_gate(axes)
    return {"overall_passed": passed, "failing_axes": failing}


# ═════════════════════════════════════════════════════════════════════
# Phase 10 — persist :AccuracyRun + per-axis + :JudgeQueueItem
# ═════════════════════════════════════════════════════════════════════
async def phase_10_persist(state: AccuracyState) -> dict:
    if not state.get("persist_to_graph", True):
        return {}
    rid = state["run_id"]
    axes = state.get("axis_results") or []
    by_axis = {a.axis_id: a for a in axes}

    # 10a) :AccuracyRun
    await query_corpus(
        """
        MERGE (r:AccuracyRun {run_id: $rid})
        SET r.started_at      = $started,
            r.completed_at    = $completed,
            r.golden_deck_n   = $gn,
            r.extracted_n     = $en,
            r.overall_passed  = $passed,
            r.failing_axes    = $failing,
            r.a1_score        = $a1,
            r.a2_score        = $a2,
            r.a3_score        = $a3,
            r.a4_score        = $a4,
            r.a5_score        = $a5,
            r.a1_passed       = $a1p,
            r.a2_passed       = $a2p,
            r.a3_passed       = $a3p,
            r.a4_passed       = $a4p,
            r.a5_passed       = $a5p,
            r.kind            = 'accuracy_v1'
        """,
        {
            "rid": rid,
            "started":   state["started_at"].isoformat(),
            "completed": datetime.now(timezone.utc).isoformat(),
            "gn": len(state["golden_deck"].deductions),
            "en": len(state["extracted_list"]),
            "passed":  bool(state.get("overall_passed")),
            "failing": list(state.get("failing_axes") or []),
            "a1": by_axis.get("A1").score if "A1" in by_axis else None,
            "a2": by_axis.get("A2").score if "A2" in by_axis else None,
            "a3": by_axis.get("A3").score if "A3" in by_axis else None,
            "a4": by_axis.get("A4").score if "A4" in by_axis else None,
            "a5": by_axis.get("A5").score if "A5" in by_axis else None,
            "a1p": bool(by_axis.get("A1").passed) if "A1" in by_axis else False,
            "a2p": bool(by_axis.get("A2").passed) if "A2" in by_axis else False,
            "a3p": bool(by_axis.get("A3").passed) if "A3" in by_axis else False,
            "a4p": bool(by_axis.get("A4").passed) if "A4" in by_axis else False,
            "a5p": bool(by_axis.get("A5").passed) if "A5" in by_axis else False,
        },
    )

    # 10b) Per-axis :AccuracyAxis nodes with detail JSON
    for a in axes:
        await query_corpus(
            """
            MERGE (ax:AccuracyAxis {run_id: $rid, axis_id: $aid})
            SET ax.score      = $score,
                ax.threshold  = $thr,
                ax.passed     = $passed,
                ax.detail_json= $detail
            WITH ax
            MATCH (run:AccuracyRun {run_id: $rid})
            MERGE (run)-[:HAS_AXIS]->(ax)
            """,
            {"rid": rid, "aid": a.axis_id,
              "score": float(a.score), "thr": float(a.threshold),
              "passed": bool(a.passed),
              "detail": json.dumps(a.detail, ensure_ascii=False, default=str)[:6000]},
        )

    # 10c) :JudgeQueueItem rows for Claude to grade (idempotent on canonical_id+run_id)
    # MERGE keyed on canonical_id, not run-scoped queue_id, so re-runs
    # don't accumulate duplicate queue items for the same spec.
    # Wave 9b: caught when round-5 sampling hit 4 dupes of
    # pension_compensatoria across 4 accumulated runs (163 rows / 38 cids).
    queue_rows = []
    for s in state.get("judge_samples") or []:
        queue_rows.append({
            "canonical_id":s["canonical_id"],
            "qid":         f"judge:{s['canonical_id']}",     # global, not run-scoped
            "rid":         rid,
            "tax":         s.get("tax", ""),
            "scope":       s.get("scope", ""),
            "name":        s.get("name", ""),
            "description_es": s.get("description_es", "")[:1500],
            "formula_template_json": s.get("formula_template_json", "{}")[:1500],
            "requires_attributes": s.get("requires_attributes") or [],
            "citations": s.get("citations") or [],
            "extracted_from_sha": s.get("extracted_from_sha") or "",
            "queued_at": datetime.now(timezone.utc).isoformat(),
            "status": "pending",
        })
    if queue_rows:
        await query_corpus(
            """
            UNWIND $rows AS r
            MERGE (q:JudgeQueueItem {canonical_id: r.canonical_id})
            SET q.queue_id = r.qid,
                q.run_id = r.rid,
                q.tax = r.tax,
                q.scope = r.scope,
                q.name = r.name,
                q.description_es = r.description_es,
                q.formula_template_json = r.formula_template_json,
                q.requires_attributes = r.requires_attributes,
                q.citations = r.citations,
                q.extracted_from_sha = r.extracted_from_sha,
                q.queued_at = r.queued_at,
                q.status = r.status
            WITH q, r
            MATCH (run:AccuracyRun {run_id: r.rid})
            MERGE (run)-[:QUEUED]->(q)
            """,
            {"rows": queue_rows},
        )

    return {}


# ═════════════════════════════════════════════════════════════════════
# Phase 11 — render Markdown report
# ═════════════════════════════════════════════════════════════════════
async def phase_11_report(state: AccuracyState) -> dict:
    axes = state.get("axis_results") or []
    by_axis = {a.axis_id: a for a in axes}
    rid = state["run_id"]
    deck = state["golden_deck"]
    extracted_n = len(state.get("extracted_list") or [])

    lines: list[str] = []
    lines.append(f"# Ontology Accuracy Run — `{rid}`")
    lines.append("")
    overall = state.get("overall_passed")
    icon = "✅" if overall else "❌"
    lines.append(f"## {icon} Overall: **{'PASS' if overall else 'FAIL'}**")
    if state.get("failing_axes"):
        lines.append(f"- Failing axes: {state['failing_axes']}")
    lines.append("")
    lines.append(f"- Golden deck:    {len(deck.deductions)} reference specs (period {deck.period_year})")
    lines.append(f"- Extracted set:  {extracted_n} :Deduction in graph")
    lines.append(f"- Judge samples queued: {len(state.get('judge_samples') or [])}")
    lines.append(f"- Judge rulings loaded: {len(state.get('rulings') or [])}")
    lines.append("")

    lines.append("## Per-axis scores")
    for aid in ("A1", "A2", "A3", "A4", "A5"):
        a = by_axis.get(aid)
        if not a:
            lines.append(f"- **{aid}**: (not run)")
            continue
        pass_ico = "✅" if a.passed else "❌"
        lines.append(f"- **{aid}** {pass_ico}: {a.score:.3f} / threshold {a.threshold:.2f}")
    lines.append("")

    # Drill-down per axis
    for aid in ("A1", "A2", "A3", "A4", "A5"):
        a = by_axis.get(aid)
        if not a:
            continue
        lines.append(f"### {aid}: {_axis_title(aid)}")
        lines.append(f"- Score: **{a.score:.3f}** (threshold {a.threshold:.2f}, "
                      f"{'passed' if a.passed else 'failed'})")
        for k, v in (a.detail or {}).items():
            if isinstance(v, (list, dict)) and len(str(v)) > 240:
                lines.append(f"- {k}: ({len(v) if isinstance(v, (list, dict)) else '?'} items)")
            else:
                lines.append(f"- {k}: `{v}`")
        lines.append("")

    # Judge queue preview
    samples = state.get("judge_samples") or []
    if samples:
        lines.append("## Judge queue (first 10 — full list in :JudgeQueueItem)")
        for s in samples[:10]:
            lines.append(f"- `{s['canonical_id']}` — {s.get('tax')}/{s.get('scope')} — {(s.get('name') or '')[:60]}")
        lines.append("")
        lines.append("To grade: read each item, fetch source PDF excerpt via "
                      ":EXTRACTED_FROM, persist :JudgeRuling row with verdict in "
                      "{approve, weak, reject}. Next accuracy run scores A5 from these rulings.")
        lines.append("")

    md = "\n".join(lines)
    path = f"/tmp/accuracy_eval_{rid}.md"
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(md)
    except Exception:
        path = ""
    return {"report_md": md, "report_md_path": path}


def _axis_title(aid: str) -> str:
    return {
        "A1": "Identity recall — golden matched by some extracted",
        "A2": "Numeric accuracy — rate / cap / flat_amount within tolerance",
        "A3": "Eligibility — requires_attributes Jaccard overlap",
        "A4": "Citation — at least one golden citation present in CITES",
        "A5": "Judge — Claude grades sampled extracted specs against source PDF",
    }.get(aid, aid)


# ═════════════════════════════════════════════════════════════════════
# Graph build + run
# ═════════════════════════════════════════════════════════════════════
def build_accuracy_eval_graph():
    g = StateGraph(AccuracyState)
    g.add_node("phase_0_load_golden",       phase_0_load_golden)
    g.add_node("phase_1_load_extracted",    phase_1_load_extracted)
    g.add_node("phase_2_identity_match",    phase_2_identity_match)
    g.add_node("phase_3_score_a2",          phase_3_score_a2)
    g.add_node("phase_4_score_a3",          phase_4_score_a3)
    g.add_node("phase_5_score_a4",          phase_5_score_a4)
    g.add_node("phase_6_select_judge",      phase_6_select_judge)
    g.add_node("phase_7_load_rulings",      phase_7_load_rulings)
    g.add_node("phase_8_score_a5",          phase_8_score_a5)
    g.add_node("phase_9_aggregate",         phase_9_aggregate)
    g.add_node("phase_10_persist",          phase_10_persist)
    g.add_node("phase_11_report",           phase_11_report)

    g.set_entry_point("phase_0_load_golden")
    g.add_edge("phase_0_load_golden",     "phase_1_load_extracted")
    g.add_edge("phase_1_load_extracted",  "phase_2_identity_match")
    g.add_edge("phase_2_identity_match",  "phase_3_score_a2")
    g.add_edge("phase_3_score_a2",        "phase_4_score_a3")
    g.add_edge("phase_4_score_a3",        "phase_5_score_a4")
    g.add_edge("phase_5_score_a4",        "phase_6_select_judge")
    g.add_edge("phase_6_select_judge",    "phase_7_load_rulings")
    g.add_edge("phase_7_load_rulings",    "phase_8_score_a5")
    g.add_edge("phase_8_score_a5",        "phase_9_aggregate")
    g.add_edge("phase_9_aggregate",       "phase_10_persist")
    g.add_edge("phase_10_persist",        "phase_11_report")
    g.add_edge("phase_11_report",         END)
    return g


async def run_accuracy_eval(
    golden_yaml_path: str = "spec/golden_deductions.yaml",
    n_judge_samples: int = 30,
    judge_sample_seed: int = 0,
    persist_to_graph: bool = True,
) -> dict:
    rid = f"accuracy-{uuid.uuid4().hex[:10]}"
    state: AccuracyState = {
        "run_id": rid,
        "started_at": datetime.now(timezone.utc),
        "golden_yaml_path": golden_yaml_path,
        "n_judge_samples": n_judge_samples,
        "judge_sample_seed": judge_sample_seed,
        "persist_to_graph": persist_to_graph,
        "axis_results": [],
    }
    graph = build_accuracy_eval_graph().compile()
    final = await graph.ainvoke(state)
    axes = final.get("axis_results") or []
    return {
        "run_id": rid,
        "overall_passed": final.get("overall_passed"),
        "failing_axes":   final.get("failing_axes"),
        "axes": {a.axis_id: {"score": a.score, "threshold": a.threshold,
                              "passed": a.passed, "detail": a.detail}
                  for a in axes},
        "judge_queue_size": len(final.get("judge_samples") or []),
        "rulings_loaded":   len(final.get("rulings") or []),
        "report_md_path":   final.get("report_md_path"),
        "report_md":        final.get("report_md"),
    }
