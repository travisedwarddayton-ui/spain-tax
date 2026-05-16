"""Systematic validation LangGraph — grades the persisted ontology
along schema, structural, semantic, citation, operationalisation,
lifecycle, and coverage dimensions.

═══════════════════════════════════════════════════════════════════════
Architectural separation (read this before extending the graph):

    BUILDER (Qwen 14B vLLM)            JUDGE (Claude orchestrator)
    ─────────────────────────────      ─────────────────────────────
    build_ontology_graph node:         validate_ontology_graph (this):
        enrich_one_chunk               ↳ runs pure-code checks
        validate_one_decision          ↳ produces structured verdict
        persist_decisions              ↳ never calls any LLM
        autogen_lever_for_one          ↳ outputs human-graded report

    Qwen WRITES the ontology.          Claude READS the verdict and
    Trust contracts (V1-V8 in          decides what to fix, when to
    deduction_validators) gate         re-build, and what corpus
    Qwen's output BEFORE persist.      gaps to chase.

This graph runs DETERMINISTIC checks only (regex, enum membership,
graph-traversal, vector-cosine). NO LLM JUDGE — the judge is Claude
reading the verdict outside the graph. The `services/llm_judge.py`
module exists as a documented future "second-opinion from worker"
option but is NOT wired into this pipeline by default.

═══════════════════════════════════════════════════════════════════════

Topology:

  load_universe
        │   (CheckTarget × N from FalkorDB)
        ▼
  ┌── Send-fan-out per :Deduction ─────────────────┐
  │                                                │
  │   run_per_target_sync   (V1, V2, V3, V4, V5,   │
  │                          V6, V7, V9, V10, V12, │
  │                          V14)                  │
  │   run_per_target_async  (V8 citations resolve, │
  │                          V11 dispatcher r/t,   │
  │                          V13 citation rel)     │
  │                                                │
  └────────────── findings aggregate ──────────────┘
        │
        ▼
  run_universe_checks  (U1–U8)
        │
        ▼
  compute_verdict   (score + grade + blockers)
        │
        ▼
  persist_findings_to_graph
        │   (creates :ValidationRun + N :ValidationFinding nodes)
        ▼
  write_report       (markdown to /tmp + state)
        │
        ▼
  record_to_hivemind (Decision row so future sessions see the verdict)
        │
        ▼
  END

WHY persist findings into FalkorDB as :ValidationFinding nodes:
  - The verdict ages — what was a "warning" today may be "ok" tomorrow.
    We want a queryable trend: "show me which checks have regressed
    over the last 5 runs".
  - The findings ARE evidence. If a :Deduction is later challenged,
    we can show "validated 5 times, passed every check on the 4 most
    recent runs".
  - Without persistence, the validation is forgotten — defeats the
    "kept for reference" requirement.

WHY also write to HiveMind:
  - HiveMind decisions are workspace-rooted; a single-line summary
    ("ontology validation grade B+, 14 warnings, 0 critical") shows up
    in cross-session recall.
"""

from __future__ import annotations
import asyncio
import json
import os
import uuid
from datetime import datetime
from typing import Optional

from langgraph.graph import StateGraph, END
from langgraph.constants import Send

from spain_tax.graphs.state import (
    OntologyValidationState, CheckTarget, ValidationFinding,
    ValidationVerdict,
)
from spain_tax.services.ontology_validators import (
    SYNC_PER_TARGET_CHECKS, ASYNC_PER_TARGET_CHECKS, ASYNC_VECTOR_CHECKS,
    UNIVERSE_CHECKS, score_findings,
)


_PER_TARGET_SEM = asyncio.Semaphore(int(os.environ.get("VALIDATION_TARGET_CONCURRENCY", "16")))


# ─────────────────────────────────────────────────────────────────────
# Phase 1 — load the universe of :Deduction + their adjacencies
# ─────────────────────────────────────────────────────────────────────
async def load_universe(state: OntologyValidationState) -> dict:
    """Single Cypher round-trip pulling every :Deduction with the
    fields the validators need. Including LEFT JOIN-style optional
    matches for CITES citations + IMPLEMENTS lever + EXTRACTED_FROM."""
    from spain_tax.services.falkor import query_corpus

    rows = await query_corpus(
        """
        MATCH (d:Deduction)
        OPTIONAL MATCH (d)-[:CITES]->(n:Norm)
        OPTIONAL MATCH (d)-[:EXTRACTED_FROM]->(p:PdfDoc)
        OPTIONAL MATCH (l:Lever)-[:IMPLEMENTS]->(d)
        WITH d, collect(DISTINCT n.canonical_id) AS cites,
                  collect(DISTINCT p.sha256)[0] AS sha,
                  collect(DISTINCT l.canonical_id)[0] AS lever_cid
        RETURN d.canonical_id           AS canonical_id,
               coalesce(d.name, '')     AS name,
               coalesce(d.tax, '')      AS tax,
               coalesce(d.scope, '')    AS scope,
               coalesce(d.formula_type, '') AS formula_type,
               coalesce(d.formula_template_json, '{}') AS formula_template_json,
               coalesce(d.description_es, d.description_template, '') AS description_es,
               coalesce(d.requires_attributes, []) AS requires_attributes,
               coalesce(d.regime_scope, []) AS regime_scope,
               coalesce(d.entity_scope, []) AS entity_scope,
               coalesce(d.ccaa_scope, []) AS ccaa_scope,
               coalesce(d.seed_status, '') AS seed_status,
               coalesce(d.extractor_model, '') AS extractor_model,
               coalesce(d.extracted_at, '') AS extracted_at,
               cites                    AS citations,
               sha                      AS extracted_from_sha,
               lever_cid                AS lever_canonical_id
        """
    )

    targets: list[CheckTarget] = []
    for r in rows:
        # filter out nulls from collect() — falkor returns [None] for no match
        cites = [c for c in (r.get("citations") or []) if c]
        targets.append(CheckTarget(
            canonical_id=r["canonical_id"],
            name=r["name"],
            tax=r["tax"],
            scope=r["scope"],
            formula_type=r["formula_type"],
            formula_template_json=r["formula_template_json"] or "{}",
            description_es=r["description_es"],
            requires_attributes=r.get("requires_attributes") or [],
            regime_scope=r.get("regime_scope") or [],
            entity_scope=r.get("entity_scope") or [],
            ccaa_scope=r.get("ccaa_scope") or [],
            seed_status=r["seed_status"],
            extractor_model=r["extractor_model"],
            extracted_at=r["extracted_at"],
            citations=cites,
            has_lever=bool(r.get("lever_canonical_id")),
            lever_canonical_id=r.get("lever_canonical_id"),
            extracted_from_sha=r.get("extracted_from_sha"),
        ))

    # Optional sampling — for very large universes during iterative dev
    if state.get("sample_size", 0) and state["sample_size"] < len(targets):
        import random
        rng = random.Random(state["run_id"])
        targets = rng.sample(targets, state["sample_size"])

    summary = {
        "total": len(targets),
        "with_lever": sum(1 for t in targets if t["has_lever"]),
        "with_citations": sum(1 for t in targets if t["citations"]),
        "by_seed_status": {},
        "by_tax": {},
    }
    for t in targets:
        s = t["seed_status"] or "(unset)"
        summary["by_seed_status"][s] = summary["by_seed_status"].get(s, 0) + 1
        summary["by_tax"][t["tax"]] = summary["by_tax"].get(t["tax"], 0) + 1

    return {"universe_targets": targets, "universe_summary": summary}


# ─────────────────────────────────────────────────────────────────────
# Phase 2 — per-target Send fan-out
# ─────────────────────────────────────────────────────────────────────
def target_dispatch(state: OntologyValidationState) -> list[Send]:
    return [Send("run_per_target", {
        "target": t,
        "use_vector": state.get("use_vector_citation_check", False),
    }) for t in state.get("universe_targets", [])]


async def run_per_target(payload: dict) -> dict:
    """Run all V-checks against one target — both sync and async, all
    concurrent within the per-target semaphore."""
    target: CheckTarget = payload["target"]
    use_vector = bool(payload.get("use_vector", False))

    async with _PER_TARGET_SEM:
        findings: list[ValidationFinding] = []

        # Sync checks — fast, list comprehension; each returns list
        for check in SYNC_PER_TARGET_CHECKS:
            try:
                findings.extend(check(target))
            except Exception as e:
                findings.append(ValidationFinding(
                    check_id=check.__name__,
                    check_dimension="meta",
                    target_kind="Deduction",
                    target_id=target["canonical_id"],
                    severity="critical", passed=False,
                    reason=f"check raised: {type(e).__name__}: {e}",
                    metric=None, evidence={},
                ))

        # Async checks — graph-touching
        for check in ASYNC_PER_TARGET_CHECKS:
            try:
                findings.extend(await check(target))
            except Exception as e:
                findings.append(ValidationFinding(
                    check_id=check.__name__,
                    check_dimension="meta",
                    target_kind="Deduction",
                    target_id=target["canonical_id"],
                    severity="critical", passed=False,
                    reason=f"check raised: {type(e).__name__}: {e}",
                    metric=None, evidence={},
                ))

        if use_vector:
            for check in ASYNC_VECTOR_CHECKS:
                try:
                    findings.extend(await check(target))
                except Exception as e:
                    findings.append(ValidationFinding(
                        check_id=check.__name__,
                        check_dimension="meta",
                        target_kind="Deduction",
                        target_id=target["canonical_id"],
                        severity="critical", passed=False,
                        reason=f"check raised: {type(e).__name__}: {e}",
                        metric=None, evidence={},
                    ))

    return {"findings": findings}


# ─────────────────────────────────────────────────────────────────────
# Phase 3 — universe-wide checks (run after V-fan-in)
# ─────────────────────────────────────────────────────────────────────
async def run_universe_checks(state: OntologyValidationState) -> dict:
    targets = state.get("universe_targets", [])
    all_u_findings: list[ValidationFinding] = []
    for check in UNIVERSE_CHECKS:
        try:
            all_u_findings.extend(await check(targets))
        except Exception as e:
            all_u_findings.append(ValidationFinding(
                check_id=check.__name__,
                check_dimension="meta",
                target_kind="universe", target_id="universe",
                severity="critical", passed=False,
                reason=f"universe-check raised: {type(e).__name__}: {e}",
                metric=None, evidence={},
            ))
    return {"findings": all_u_findings}


# ─────────────────────────────────────────────────────────────────────
# Phase 4 — verdict
# ─────────────────────────────────────────────────────────────────────
async def compute_verdict(state: OntologyValidationState) -> dict:
    findings = state.get("findings", [])
    targets = state.get("universe_targets", [])
    by_sev:  dict[str, int] = {}
    by_check: dict[str, int] = {}
    by_dim:  dict[str, int] = {}
    nodes_with_critical: set[str] = set()
    nodes_with_error:    set[str] = set()
    nodes_with_any_ok:   set[str] = set()
    blockers:            set[str] = set()
    for f in findings:
        by_sev[f["severity"]] = by_sev.get(f["severity"], 0) + 1
        by_check[f["check_id"]] = by_check.get(f["check_id"], 0) + 1
        by_dim[f["check_dimension"]] = by_dim.get(f["check_dimension"], 0) + 1
        if f["target_kind"] == "Deduction":
            if f["severity"] == "critical":
                nodes_with_critical.add(f["target_id"])
            if f["severity"] == "error":
                nodes_with_error.add(f["target_id"])
            if f["severity"] == "ok":
                nodes_with_any_ok.add(f["target_id"])
        if f["severity"] == "critical":
            blockers.add(f["check_id"])
    score, grade = score_findings(findings)
    fully_passing = len(
        nodes_with_any_ok - nodes_with_critical - nodes_with_error
    )
    verdict = ValidationVerdict(
        run_id=state["run_id"],
        started_at=state["started_at"].isoformat(),
        completed_at=datetime.utcnow().isoformat(),
        total_targets=len(targets),
        findings_by_severity=by_sev,
        findings_by_check=by_check,
        findings_by_dimension=by_dim,
        overall_score=score,
        overall_grade=grade,
        nodes_fully_passing=fully_passing,
        nodes_with_critical=len(nodes_with_critical),
        blockers=sorted(blockers),
        report_md_path="",
        findings_persisted=0,
    )
    return {"verdict": verdict}


# ─────────────────────────────────────────────────────────────────────
# Phase 5 — persist findings as graph data
# ─────────────────────────────────────────────────────────────────────
async def persist_findings_to_graph(state: OntologyValidationState) -> dict:
    """:ValidationRun → N :ValidationFinding.

    Each finding gets an EVALUATED edge to its target :Deduction (or no
    edge for universe-level findings). Findings carry severity + check_id
    + reason as properties so a Cypher query later can answer questions
    like "show every Deduction that failed V8 over the last 30 days"."""
    if not state.get("persist_findings_to_graph", True):
        return {}
    from spain_tax.services.falkor import query_corpus

    verdict = state["verdict"]
    if not verdict:
        return {}

    # 1. :ValidationRun node
    await query_corpus(
        """
        MERGE (r:ValidationRun {run_id: $rid})
        SET r += $props
        """,
        {"rid": verdict["run_id"], "props": {
            "run_id":           verdict["run_id"],
            "started_at":       verdict["started_at"],
            "completed_at":     verdict["completed_at"],
            "total_targets":    verdict["total_targets"],
            "overall_score":    verdict["overall_score"],
            "overall_grade":    verdict["overall_grade"],
            "nodes_fully_passing":  verdict["nodes_fully_passing"],
            "nodes_with_critical":  verdict["nodes_with_critical"],
            "blockers":         verdict["blockers"],
            "findings_count":   sum(verdict["findings_by_severity"].values()),
            "by_severity_json": json.dumps(verdict["findings_by_severity"]),
            "by_check_json":    json.dumps(verdict["findings_by_check"]),
            "by_dimension_json": json.dumps(verdict["findings_by_dimension"]),
        }},
    )

    # 2. Findings — chunked UNWIND for batched insert
    findings = state.get("findings", [])
    persisted = 0
    BATCH = 100
    for i in range(0, len(findings), BATCH):
        batch = findings[i:i+BATCH]
        rows = [{
            "run_id":     verdict["run_id"],
            "finding_id": f"{verdict['run_id']}::{i+j}",
            "check_id":   f["check_id"],
            "dimension":  f["check_dimension"],
            "target_kind": f["target_kind"],
            "target_id":  f["target_id"],
            "severity":   f["severity"],
            "passed":     f["passed"],
            "reason":     (f["reason"] or "")[:600],
            "metric":     f["metric"],
            "evidence_json": json.dumps(f.get("evidence") or {}, ensure_ascii=False)[:800],
        } for j, f in enumerate(batch)]
        try:
            await query_corpus(
                """
                UNWIND $rows AS row
                MATCH (r:ValidationRun {run_id: row.run_id})
                CREATE (f:ValidationFinding {
                    finding_id:   row.finding_id,
                    run_id:       row.run_id,
                    check_id:     row.check_id,
                    dimension:    row.dimension,
                    target_kind:  row.target_kind,
                    target_id:    row.target_id,
                    severity:     row.severity,
                    passed:       row.passed,
                    reason:       row.reason,
                    metric:       row.metric,
                    evidence_json: row.evidence_json
                })
                CREATE (r)-[:PRODUCED]->(f)
                """,
                {"rows": rows},
            )
            persisted += len(rows)
        except Exception:
            continue

    # 3. EVALUATED edges from finding → :Deduction target (Deduction findings only)
    try:
        await query_corpus(
            """
            MATCH (f:ValidationFinding {run_id: $rid})
            WHERE f.target_kind = 'Deduction'
            MATCH (d:Deduction {canonical_id: f.target_id})
            MERGE (f)-[:EVALUATED]->(d)
            """,
            {"rid": verdict["run_id"]},
        )
    except Exception:
        pass

    verdict = dict(verdict)
    verdict["findings_persisted"] = persisted
    return {"verdict": verdict}


# ─────────────────────────────────────────────────────────────────────
# Phase 6 — markdown report
# ─────────────────────────────────────────────────────────────────────
def _render_report(state: OntologyValidationState) -> str:
    verdict = state["verdict"] or {}
    summary = state.get("universe_summary") or {}
    findings = state.get("findings", [])

    # Failing findings by check, sorted by severity weight
    SEV_ORDER = {"critical": 0, "error": 1, "warning": 2, "info": 3, "ok": 4}
    failing = [f for f in findings if not f["passed"]]
    failing.sort(key=lambda f: (SEV_ORDER.get(f["severity"], 9),
                                  f["check_id"], f["target_id"]))

    # Group failing per-deduction by check_id for the body
    by_check_failing: dict[str, list[ValidationFinding]] = {}
    for f in failing:
        by_check_failing.setdefault(f["check_id"], []).append(f)

    sev_line = " ".join(
        f"`{k}`={v}" for k, v in sorted(verdict.get("findings_by_severity", {}).items(),
                                          key=lambda x: SEV_ORDER.get(x[0], 9))
    )
    dim_line = " ".join(
        f"`{k}`={v}" for k, v in sorted(verdict.get("findings_by_dimension", {}).items())
    )

    grade_emoji = {"A":"🟢","B":"🟢","C":"🟡","D":"🟠","F":"🔴"}.get(
        verdict.get("overall_grade", "F"), "⚪")

    md = f"""# Ontology validation report — `{verdict.get('run_id','?')}`

**started:**   {verdict.get('started_at','?')}
**completed:** {verdict.get('completed_at','?')}
**score:**     **{verdict.get('overall_score',0):.1f} / 100**  → grade {grade_emoji} **{verdict.get('overall_grade','?')}**

## universe summary
| metric | value |
|---|---:|
| :Deduction nodes evaluated | {verdict.get('total_targets', 0)} |
| with :Lever                | {summary.get('with_lever', 0)} |
| with ≥1 citation           | {summary.get('with_citations', 0)} |
| nodes fully passing        | {verdict.get('nodes_fully_passing', 0)} |
| nodes with critical issue  | {verdict.get('nodes_with_critical', 0)} |
| findings persisted         | {verdict.get('findings_persisted', 0)} |

### by seed_status
{chr(10).join(f"- {k}: {v}" for k, v in (summary.get('by_seed_status') or {}).items()) or "_(none)_"}

### by tax
{chr(10).join(f"- {k}: {v}" for k, v in sorted((summary.get('by_tax') or {}).items())) or "_(none)_"}

## findings — overall
- by severity:  {sev_line or '_(none)_'}
- by dimension: {dim_line or '_(none)_'}
- blockers (≥1 critical): {verdict.get('blockers', []) or '_(none)_'}

## failing findings — by check

{_render_failing_by_check(by_check_failing)}

## passing-check summary
{_render_passing_summary(findings)}

---
*Full findings persisted as :ValidationRun + :ValidationFinding subgraph.
Query example:*
```cypher
MATCH (r:ValidationRun {{run_id: '{verdict.get('run_id','?')}'}})-[:PRODUCED]->(f:ValidationFinding)
WHERE f.severity IN ['error','critical']
RETURN f.check_id, f.target_id, f.reason
ORDER BY f.severity, f.check_id
```
"""
    return md


def _render_failing_by_check(by_check: dict[str, list[ValidationFinding]]) -> str:
    if not by_check:
        return "_(no failing checks — all green)_"
    out = []
    for cid, items in sorted(by_check.items(),
                                key=lambda x: -len(x[1])):
        sev = items[0]["severity"]
        out.append(f"### `{cid}` ({sev}, {len(items)} occurrences)")
        for f in items[:12]:
            metric_str = f" [metric={f['metric']:.3f}]" if f.get("metric") is not None else ""
            out.append(f"- **{f['target_id']}** — {f['reason']}{metric_str}")
        if len(items) > 12:
            out.append(f"- _…and {len(items)-12} more_")
        out.append("")
    return "\n".join(out)


def _render_passing_summary(findings: list[ValidationFinding]) -> str:
    by_check: dict[str, tuple[int, int]] = {}
    for f in findings:
        ok, total = by_check.get(f["check_id"], (0, 0))
        if f["severity"] == "ok":
            ok += 1
        total += 1
        by_check[f["check_id"]] = (ok, total)
    rows = []
    for cid, (ok, total) in sorted(by_check.items()):
        rows.append(f"- `{cid}`: {ok}/{total} ok ({(ok/max(1,total))*100:.0f}%)")
    return "\n".join(rows) or "_(none)_"


async def write_report(state: OntologyValidationState) -> dict:
    md = _render_report(state)
    verdict = dict(state.get("verdict") or {})
    out = f"/tmp/ontology_validation_{verdict.get('run_id','run')}.md"
    try:
        with open(out, "w", encoding="utf-8") as f:
            f.write(md)
        verdict["report_md_path"] = out
    except Exception:
        out = ""
        verdict["report_md_path"] = ""
    return {"report_md": md, "report_md_path": out, "verdict": verdict}


# ─────────────────────────────────────────────────────────────────────
# Phase 7 — HiveMind record (cross-session memory)
# ─────────────────────────────────────────────────────────────────────
async def record_to_hivemind(state: OntologyValidationState) -> dict:
    """Best-effort. HiveMind may not be reachable; we don't block on it."""
    verdict = state.get("verdict") or {}
    if not verdict:
        return {}
    try:
        import sys
        sys.path.insert(0, "/home/darthship/workbench/hivemind")
        from hivemind import record_decision  # type: ignore
        summary = (
            f"Ontology validation `{verdict.get('run_id')}`: "
            f"score {verdict.get('overall_score'):.1f}/100 → {verdict.get('overall_grade')} "
            f"({verdict.get('total_targets')} :Deduction; "
            f"{verdict.get('nodes_with_critical', 0)} with critical; "
            f"blockers={verdict.get('blockers') or 'none'})"
        )
        record_decision(
            summary=summary,
            rationale=(f"Run of validate_ontology_graph against persisted :Deduction set. "
                       f"by_dimension={verdict.get('findings_by_dimension')}. "
                       f"Report at {verdict.get('report_md_path')}."),
            workspace="spain-tax",
            tags=["ontology", "validation", f"grade:{verdict.get('overall_grade','?')}"],
        )
    except Exception:
        # HiveMind offline / module not importable. The :ValidationRun
        # node in FalkorDB is still the authoritative record.
        pass
    return {}


# ─────────────────────────────────────────────────────────────────────
# Build the graph
# ─────────────────────────────────────────────────────────────────────
def build_validate_ontology_graph():
    g = StateGraph(OntologyValidationState)

    g.add_node("load_universe",              load_universe)
    g.add_node("run_per_target",             run_per_target)
    g.add_node("run_universe_checks",        run_universe_checks)
    g.add_node("compute_verdict",            compute_verdict)
    g.add_node("persist_findings_to_graph",  persist_findings_to_graph)
    g.add_node("write_report",               write_report)
    g.add_node("record_to_hivemind",         record_to_hivemind)

    g.set_entry_point("load_universe")
    g.add_conditional_edges("load_universe", target_dispatch, ["run_per_target"])
    g.add_edge("run_per_target",             "run_universe_checks")
    g.add_edge("run_universe_checks",        "compute_verdict")
    g.add_edge("compute_verdict",            "persist_findings_to_graph")
    g.add_edge("persist_findings_to_graph",  "write_report")
    g.add_edge("write_report",               "record_to_hivemind")
    g.add_edge("record_to_hivemind",         END)
    return g


# ─────────────────────────────────────────────────────────────────────
# Convenience launcher
# ─────────────────────────────────────────────────────────────────────
async def run_validate_ontology(
    use_llm_judge: bool = False,
    use_vector_citation_check: bool = False,
    persist_findings_to_graph: bool = True,
    sample_size: int = 0,
) -> dict:
    graph = build_validate_ontology_graph().compile()
    initial: OntologyValidationState = {
        "run_id":                       f"validate-{uuid.uuid4().hex[:8]}",
        "started_at":                   datetime.utcnow(),
        "use_llm_judge":                use_llm_judge,
        "use_vector_citation_check":    use_vector_citation_check,
        "persist_findings_to_graph":    persist_findings_to_graph,
        "sample_size":                  sample_size,
        "universe_targets":             [],
        "universe_summary":             {},
        "findings":                     [],
        "verdict":                      None,
        "report_md":                    None,
        "report_md_path":               None,
    }
    return await graph.ainvoke(initial, {"recursion_limit": 500})
