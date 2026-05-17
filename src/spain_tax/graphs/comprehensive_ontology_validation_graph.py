"""Comprehensive ontology validation LangGraph (v2).

Second-generation validator. Supersets the existing `validate_ontology_graph`
(V1–V14 + U1–U8 = 22 checks across 7 dimensions) by adding 28 more checks
across 8 new dimensions:

    L1–L5    Lever integrity              (per-:Lever)
    F1–F4    Form/Casilla integrity       (per-:Form)
    P1–P5    Provenance/lineage           (per-:Deduction)
    R1–R4    :RejectedSpec analytics      (universe)
    C1–C4    Citation network health      (universe)
    D1–D3    Discovery quality per :PdfDoc(universe)
    S1–S3    Semantic near-dup            (universe)
    J1–J3    Triage queue for judge       (universe; no auto-grade)

Total: 50 distinct checks across 15 dimensions.

Topology (15 phases):

    START
      ↓
    phase_0_load_snapshot           # one read sweep: deductions, levers, forms, casillas,
                                    # norms_meta, pdfdocs, rejected, edges
      ↓
    phase_1_core_V                  # V1-V14 — fan out via Send per :Deduction
    phase_2_core_U                  # U1-U8 — sequential after V fan-in
      ↓
    phase_3_lever_L_sync            # L1-L3, L5 per :Lever
    phase_4_lever_L_async           # L4 evaluator roundtrip per :Lever
      ↓
    phase_5_form_F                  # F1-F4 per :Form
      ↓
    phase_6_provenance_P            # P1-P5 per :Deduction
      ↓
    phase_7_rejection_R             # R1-R4 (universe)
    phase_8_citation_C              # C1-C4 (universe)
    phase_9_discovery_D             # D1-D3 (universe)
    phase_10_semantic_S             # S1-S3 (universe)
    phase_11_triage_J               # J1-J3 (universe) — uses prior findings
      ↓
    phase_12_aggregate_score        # severity-weighted score + delta vs prior run
    phase_13_persist_findings       # :ValidationRun + batched :ValidationFinding
    phase_14_emit_report            # Markdown + JSON; per-dimension drill-down
    phase_15_record_hivemind        # Decision row in `spain-tax` workspace
      ↓
    END

All findings flow into a single Annotated[list, operator.add] reducer so
phases can run independently and the verdict aggregator sees everything.

Idempotent: re-runs overwrite the prior :ValidationRun with the same run_id
key, but each run is a NEW run_id unless `--rerun-of <id>` is passed.
"""

from __future__ import annotations
import asyncio
import json
import operator
import os
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Annotated, Any, Optional, TypedDict

from langgraph.graph import StateGraph, END
from langgraph.constants import Send

from spain_tax.graphs.state import ValidationFinding, CheckTarget, ValidationVerdict
from spain_tax.services.ontology_validators import (
    SYNC_PER_TARGET_CHECKS, ASYNC_PER_TARGET_CHECKS, ASYNC_VECTOR_CHECKS,
    UNIVERSE_CHECKS, score_findings,
)
from spain_tax.services.ontology_validators_extended import (
    LEVER_CHECKS_SYNC, LEVER_CHECKS_ASYNC,
    FORM_CHECKS, PROVENANCE_CHECKS,
    REJECTION_CHECKS, CITATION_NETWORK_CHECKS,
    DISCOVERY_QUALITY_CHECKS, SEMANTIC_CHECKS, TRIAGE_CHECKS,
    EXTENDED_DIMENSIONS,
)
from spain_tax.services.falkor import query_corpus


# ═════════════════════════════════════════════════════════════════════
# State
# ═════════════════════════════════════════════════════════════════════
class ComprehensiveState(TypedDict, total=False):
    # Configuration
    run_id: str
    started_at: datetime
    use_vector_citation_check: bool      # opt-in V13
    persist_findings_to_graph: bool      # default True
    sample_size: int                     # 0 = all deductions
    rerun_of: Optional[str]              # optional prior run_id to delta against
    # Snapshot (filled by phase_0)
    snapshot: dict[str, Any]
    universe_targets: list[CheckTarget]
    # Findings accumulator (every phase contributes)
    findings: Annotated[list[ValidationFinding], operator.add]
    # Verdict (filled by phase_12)
    verdict: Optional[ValidationVerdict]
    # Delta vs prior run
    prior_score: Optional[float]
    delta_score: Optional[float]
    # Output
    report_md: Optional[str]
    report_md_path: Optional[str]


# Concurrency cap for per-target fan-out (each Send becomes a node invocation;
# the runtime serialises within a super-step but parallelises Send dispatch
# until this many are in-flight).
_TARGET_SEM = asyncio.Semaphore(int(os.environ.get("VALIDATION_TARGET_CONCURRENCY", "16")))


# ═════════════════════════════════════════════════════════════════════
# Phase 0 — Load snapshot (one-shot fetch)
# ═════════════════════════════════════════════════════════════════════
async def phase_0_load_snapshot(state: ComprehensiveState) -> dict:
    """Single graph read sweep. All later phases operate on the snapshot —
    no further Cypher reads during V/U/L/F/P/R/C/D/S/J grading."""
    sample_size = state.get("sample_size", 0)

    # 0a) :Deduction with citations + lever + provenance.
    # Use staged WITH/collect to prevent OPTIONAL MATCH cartesian product
    # (each Deduction × |citations| × |levers| would otherwise multiply
    # into hundreds of duplicate rows).
    ded_cypher = """
        MATCH (d:Deduction)
        OPTIONAL MATCH (d)-[:CITES]->(n:Norm)
        WITH d, collect(DISTINCT n.canonical_id) AS citations
        OPTIONAL MATCH (lev:Lever)-[:IMPLEMENTS]->(d)
        WITH d, citations, head(collect(DISTINCT lev.canonical_id)) AS lever_canonical_id
        OPTIONAL MATCH (d)-[:EXTRACTED_FROM]->(p:PdfDoc)
        WITH d, citations, lever_canonical_id, p.sha256 AS extracted_from_sha
        RETURN d.canonical_id AS canonical_id,
                d.name AS name,
                d.tax AS tax,
                d.scope AS scope,
                d.formula_type AS formula_type,
                coalesce(d.formula_template_json, '{}') AS formula_template_json,
                coalesce(d.description_es, '') AS description_es,
                coalesce(d.requires_attributes, []) AS requires_attributes,
                coalesce(d.regime_scope, []) AS regime_scope,
                coalesce(d.entity_scope, []) AS entity_scope,
                coalesce(d.ccaa_scope, []) AS ccaa_scope,
                coalesce(d.seed_status, '') AS seed_status,
                coalesce(d.extractor_model, '') AS extractor_model,
                coalesce(d.extracted_at, '') AS extracted_at,
                coalesce(d.parent_canonical_id, '') AS parent_canonical_id,
                coalesce(d.confidence, 'high') AS confidence,
                coalesce(d.unknown_attribute_slugs, []) AS unknown_attribute_slugs,
                extracted_from_sha,
                citations,
                lever_canonical_id
    """
    rows = await query_corpus(ded_cypher, {})
    # Defense: dedupe by canonical_id. FalkorDB's WITH-aggregate behavior
    # doesn't fully collapse cartesian products from chained OPTIONAL MATCH;
    # Python-side dedup is the simplest invariant guard.
    seen_cids: set = set()
    deduped_rows = []
    for r in rows:
        cid = r.get("canonical_id")
        if cid and cid not in seen_cids:
            seen_cids.add(cid)
            deduped_rows.append(r)
    rows = deduped_rows
    targets: list[CheckTarget] = []
    for r in rows:
        cits = [c for c in (r.get("citations") or []) if c]
        lever_cid = r.get("lever_canonical_id")
        targets.append(CheckTarget(
            canonical_id=r["canonical_id"],
            name=r.get("name") or "",
            tax=r.get("tax") or "",
            scope=r.get("scope") or "",
            formula_type=r.get("formula_type") or "",
            formula_template_json=r.get("formula_template_json") or "{}",
            description_es=r.get("description_es") or "",
            requires_attributes=r.get("requires_attributes") or [],
            regime_scope=r.get("regime_scope") or [],
            entity_scope=r.get("entity_scope") or [],
            ccaa_scope=r.get("ccaa_scope") or [],
            seed_status=r.get("seed_status") or "",
            extractor_model=r.get("extractor_model") or "",
            extracted_at=r.get("extracted_at") or "",
            citations=cits,
            has_lever=bool(lever_cid),
            lever_canonical_id=lever_cid,
            extracted_from_sha=r.get("extracted_from_sha"),
        ))
    # Extra fields (not in TypedDict) we still want on the snapshot
    for r, t in zip(rows, targets):
        t["confidence"] = r.get("confidence") or "high"           # type: ignore[typeddict-unknown-key]
        t["parent_canonical_id"] = r.get("parent_canonical_id") or ""   # type: ignore[typeddict-unknown-key]
        t["unknown_attribute_slugs"] = r.get("unknown_attribute_slugs") or []   # type: ignore[typeddict-unknown-key]

    if sample_size and sample_size < len(targets):
        import random
        targets = random.sample(targets, sample_size)

    # 0b) :Lever
    lever_rows = await query_corpus(
        """
        MATCH (lev:Lever)
        OPTIONAL MATCH (lev)-[:IMPLEMENTS]->(d:Deduction)
        OPTIONAL MATCH (lev)-[:GROUNDED_IN]->(n:Norm)
        RETURN lev.canonical_id AS canonical_id,
                coalesce(lev.evaluator_fn, '') AS evaluator_fn,
                coalesce(lev.applicability_regimes, []) AS applicability_regimes,
                coalesce(lev.applicability_entities, []) AS applicability_entities,
                coalesce(lev.ccaa_scope, []) AS ccaa_scope,
                coalesce(lev.confidence, 'high') AS confidence,
                coalesce(lev.output_form_code, '') AS output_form_code,
                coalesce(lev.output_casilla_id, '') AS output_casilla_id,
                d.canonical_id AS deduction_canonical_id,
                collect(DISTINCT n.canonical_id) AS grounded_in_norms
        """, {})
    levers: list[dict] = []
    lever_to_ded: dict[str, str] = {}
    for r in lever_rows:
        cid = r["canonical_id"]
        levers.append({
            "canonical_id": cid,
            "evaluator_fn": r["evaluator_fn"],
            "applicability_regimes": r["applicability_regimes"],
            "applicability_entities": r["applicability_entities"],
            "ccaa_scope": r["ccaa_scope"],
            "confidence": r["confidence"],
            "output_form_code": r["output_form_code"],
            "output_casilla_id": r["output_casilla_id"],
            "grounded_in_norms": [n for n in (r["grounded_in_norms"] or []) if n],
        })
        if r.get("deduction_canonical_id"):
            lever_to_ded[cid] = r["deduction_canonical_id"]

    # 0c) :Form + :Casilla
    form_rows = await query_corpus(
        "MATCH (f:Form) RETURN coalesce(f.code, f.form_code) AS code, "
        "coalesce(f.name, '') AS name, coalesce(f.tax, '') AS tax", {})
    forms: list[dict] = [{"code": r["code"], "name": r["name"], "tax": r["tax"]}
                         for r in form_rows if r.get("code")]
    cas_rows = await query_corpus(
        "MATCH (c:Casilla) RETURN coalesce(c.form_code, '') AS form_code, "
        "coalesce(c.casilla_code, c.code) AS casilla_code, "
        "coalesce(c.tipo, '') AS tipo, coalesce(c.descripcion, '') AS descripcion", {})
    casillas: dict[str, list[dict]] = defaultdict(list)
    for r in cas_rows:
        if r.get("form_code"):
            casillas[r["form_code"]].append({
                "casilla_code": r["casilla_code"],
                "tipo": r["tipo"],
                "descripcion": r["descripcion"],
            })

    # 0d) :Norm meta
    norm_rows = await query_corpus(
        """
        MATCH (n:Norm)
        RETURN n.canonical_id AS canonical_id,
                coalesce(n.kind, '') AS kind,
                coalesce(n.tax, '') AS tax,
                coalesce(n.taxes_touched, []) AS taxes_touched,
                coalesce(n.vigencia_status, 'vigente') AS vigencia_status,
                coalesce(n.body_chars, 0) AS body_chars
        """, {})
    norms_meta: dict[str, dict] = {}
    for r in norm_rows:
        norms_meta[r["canonical_id"]] = {
            "kind": r["kind"], "tax": r["tax"],
            "taxes_touched": r["taxes_touched"],
            "vigencia_status": r["vigencia_status"],
            "body_chars": r["body_chars"],
        }

    # 0e) :PdfDoc meta
    pdf_rows = await query_corpus(
        """
        MATCH (p:PdfDoc)
        RETURN p.sha256 AS sha256,
                coalesce(p.filename, '') AS filename,
                coalesce(p.tier, '') AS tier,
                coalesce(p.body_chars_full, p.body_chars, 0) AS body_chars_full,
                coalesce(p.classifier_decision, '') AS classifier_decision
        """, {})
    pdfdocs: dict[str, dict] = {r["sha256"]: dict(r) for r in pdf_rows if r.get("sha256")}

    # 0f) :RejectedSpec
    rej_rows = await query_corpus(
        """
        MATCH (r:RejectedSpec)
        RETURN coalesce(r.canonical_id_attempt, '') AS canonical_id_attempt,
                coalesce(r.reason, '') AS reason,
                coalesce(r.reason_class, '') AS reason_class,
                coalesce(r.source_pdf_sha256, '') AS source_pdf_sha256,
                coalesce(r.kind, '') AS kind,
                coalesce(r.rejected_at, '') AS rejected_at
        """, {})
    rejected: list[dict] = [dict(r) for r in rej_rows]

    # 0g) norms_cited_by index (for C4)
    cited_rows = await query_corpus(
        "MATCH (d:Deduction)-[:CITES]->(n:Norm) "
        "RETURN n.canonical_id AS n, d.canonical_id AS d", {})
    norms_cited_by: dict[str, list[str]] = defaultdict(list)
    for r in cited_rows:
        norms_cited_by[r["n"]].append(r["d"])

    snapshot = {
        "deductions": targets,
        "levers": levers,
        "lever_to_deduction": lever_to_ded,
        "forms": forms,
        "casillas": dict(casillas),
        "norms_meta": norms_meta,
        "pdfdocs": pdfdocs,
        "rejected": rejected,
        "norms_cited_by": dict(norms_cited_by),
        "loaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return {"snapshot": snapshot, "universe_targets": targets}


# ═════════════════════════════════════════════════════════════════════
# Phase 1 — Core V-checks (per-:Deduction Send fan-out)
# Reuses the existing V1-V14 from ontology_validators.py.
# ═════════════════════════════════════════════════════════════════════
def phase_1_dispatch_V(state: ComprehensiveState) -> list[Send]:
    use_vector = state.get("use_vector_citation_check", False)
    return [Send("phase_1_run_per_target",
                  {"target": t, "use_vector": use_vector})
            for t in state["universe_targets"]]


async def phase_1_run_per_target(payload: dict) -> dict:
    target = payload["target"]
    use_vector = payload.get("use_vector", False)
    findings: list[ValidationFinding] = []
    async with _TARGET_SEM:
        # Sync V-checks
        for check in SYNC_PER_TARGET_CHECKS:
            try:
                findings.extend(check(target))
            except Exception as e:
                findings.append(ValidationFinding(
                    check_id=check.__name__, check_dimension="schema",
                    target_kind="Deduction", target_id=target["canonical_id"],
                    severity="error", passed=False,
                    reason=f"check raised {type(e).__name__}: {str(e)[:200]}",
                    metric=None, evidence={}))
        # Async V-checks
        for check in ASYNC_PER_TARGET_CHECKS:
            try:
                findings.extend(await check(target))
            except Exception as e:
                findings.append(ValidationFinding(
                    check_id=check.__name__, check_dimension="citation",
                    target_kind="Deduction", target_id=target["canonical_id"],
                    severity="error", passed=False,
                    reason=f"check raised {type(e).__name__}: {str(e)[:200]}",
                    metric=None, evidence={}))
        if use_vector:
            for check in ASYNC_VECTOR_CHECKS:
                try:
                    findings.extend(await check(target))
                except Exception as e:
                    findings.append(ValidationFinding(
                        check_id=check.__name__, check_dimension="citation",
                        target_kind="Deduction", target_id=target["canonical_id"],
                        severity="error", passed=False,
                        reason=f"check raised {type(e).__name__}: {str(e)[:200]}",
                        metric=None, evidence={}))
    return {"findings": findings}


# ═════════════════════════════════════════════════════════════════════
# Phase 2 — Core U-checks (universe-level after V fan-in)
# ═════════════════════════════════════════════════════════════════════
async def phase_2_core_U(state: ComprehensiveState) -> dict:
    findings: list[ValidationFinding] = []
    targets = state["universe_targets"]
    for check in UNIVERSE_CHECKS:
        try:
            findings.extend(await check(targets))
        except Exception as e:
            findings.append(ValidationFinding(
                check_id=check.__name__, check_dimension="coverage",
                target_kind="universe", target_id="universe",
                severity="error", passed=False,
                reason=f"check raised {type(e).__name__}: {str(e)[:200]}",
                metric=None, evidence={}))
    return {"findings": findings}


# ═════════════════════════════════════════════════════════════════════
# Phase 3 + 4 — Lever checks (sync then async)
# ═════════════════════════════════════════════════════════════════════
async def phase_3_lever_L_sync(state: ComprehensiveState) -> dict:
    findings: list[ValidationFinding] = []
    snapshot = state["snapshot"]
    for lever in snapshot.get("levers", []):
        for check in LEVER_CHECKS_SYNC:
            try:
                findings.extend(check(lever, snapshot))
            except Exception as e:
                findings.append(_safe_finding(check.__name__, "lever", "Lever",
                                                lever.get("canonical_id", "?"), e))
    return {"findings": findings}


async def phase_4_lever_L_async(state: ComprehensiveState) -> dict:
    findings: list[ValidationFinding] = []
    snapshot = state["snapshot"]
    # Bounded parallel evaluation
    sem = asyncio.Semaphore(int(os.environ.get("VALIDATION_LEVER_CONCURRENCY", "8")))

    async def _eval_one(lever: dict, check) -> list[ValidationFinding]:
        async with sem:
            try:
                return await check(lever, snapshot)
            except Exception as e:
                return [_safe_finding(check.__name__, "lever", "Lever",
                                       lever.get("canonical_id", "?"), e)]

    tasks: list = []
    for lever in snapshot.get("levers", []):
        for check in LEVER_CHECKS_ASYNC:
            tasks.append(_eval_one(lever, check))
    results = await asyncio.gather(*tasks) if tasks else []
    for r in results:
        findings.extend(r)
    return {"findings": findings}


# ═════════════════════════════════════════════════════════════════════
# Phase 5 — Form/Casilla
# ═════════════════════════════════════════════════════════════════════
async def phase_5_form_F(state: ComprehensiveState) -> dict:
    findings: list[ValidationFinding] = []
    snapshot = state["snapshot"]
    for form in snapshot.get("forms", []):
        for check in FORM_CHECKS:
            try:
                findings.extend(check(form, snapshot))
            except Exception as e:
                findings.append(_safe_finding(check.__name__, "form", "Form",
                                                form.get("code", "?"), e))
    return {"findings": findings}


# ═════════════════════════════════════════════════════════════════════
# Phase 6 — Provenance
# ═════════════════════════════════════════════════════════════════════
async def phase_6_provenance_P(state: ComprehensiveState) -> dict:
    findings: list[ValidationFinding] = []
    snapshot = state["snapshot"]
    for d in snapshot.get("deductions", []):
        for check in PROVENANCE_CHECKS:
            try:
                findings.extend(check(d, snapshot))
            except Exception as e:
                findings.append(_safe_finding(check.__name__, "provenance",
                                                "Deduction",
                                                d.get("canonical_id", "?"), e))
    return {"findings": findings}


# ═════════════════════════════════════════════════════════════════════
# Phases 7-10 — Universe-level extended checks
# ═════════════════════════════════════════════════════════════════════
async def phase_7_rejection_R(state: ComprehensiveState) -> dict:
    return await _run_universe_checks(state, REJECTION_CHECKS, "rejection")


async def phase_8_citation_C(state: ComprehensiveState) -> dict:
    return await _run_universe_checks(state, CITATION_NETWORK_CHECKS, "citation_network")


async def phase_9_discovery_D(state: ComprehensiveState) -> dict:
    return await _run_universe_checks(state, DISCOVERY_QUALITY_CHECKS, "discovery_quality")


async def phase_10_semantic_S(state: ComprehensiveState) -> dict:
    return await _run_universe_checks(state, SEMANTIC_CHECKS, "semantic_near_dup")


async def _run_universe_checks(state: ComprehensiveState, checks: list,
                                dimension: str) -> dict:
    findings: list[ValidationFinding] = []
    snapshot = state["snapshot"]
    for check in checks:
        try:
            res = check(snapshot)
            if asyncio.iscoroutine(res):
                res = await res
            findings.extend(res)
        except Exception as e:
            findings.append(_safe_finding(check.__name__, dimension, "universe",
                                            "universe", e))
    return {"findings": findings}


# ═════════════════════════════════════════════════════════════════════
# Phase 11 — Triage queue (uses prior findings)
# ═════════════════════════════════════════════════════════════════════
async def phase_11_triage_J(state: ComprehensiveState) -> dict:
    findings: list[ValidationFinding] = []
    snapshot = state["snapshot"]
    prior = state.get("findings") or []
    # J1: low_confidence_sample(snapshot, sample_size=20)
    from spain_tax.services.ontology_validators_extended import (
        j1_low_confidence_sample, j2_high_warning_specs, j3_orphan_review_candidates,
    )
    try:
        findings.extend(j1_low_confidence_sample(snapshot, sample_size=20))
    except Exception as e:
        findings.append(_safe_finding("j1_low_confidence_sample", "triage",
                                        "universe", "universe", e))
    try:
        findings.extend(j2_high_warning_specs(snapshot, prior, threshold=2))
    except Exception as e:
        findings.append(_safe_finding("j2_high_warning_specs", "triage",
                                        "universe", "universe", e))
    try:
        findings.extend(j3_orphan_review_candidates(snapshot, sample_size=15))
    except Exception as e:
        findings.append(_safe_finding("j3_orphan_review_candidates", "triage",
                                        "universe", "universe", e))
    return {"findings": findings}


# ═════════════════════════════════════════════════════════════════════
# Phase 12 — Aggregate score + delta vs prior run
# ═════════════════════════════════════════════════════════════════════
async def phase_12_aggregate(state: ComprehensiveState) -> dict:
    findings = state.get("findings") or []
    score, grade = score_findings(findings)

    by_severity: Counter = Counter(f.get("severity", "ok") for f in findings)
    by_check: Counter = Counter(f.get("check_id", "?") for f in findings)
    by_dimension: Counter = Counter(f.get("check_dimension", "?") for f in findings)

    # nodes fully passing vs critical
    per_target: dict[str, dict[str, int]] = defaultdict(lambda: Counter())
    for f in findings:
        if f.get("target_kind") == "Deduction":
            per_target[f["target_id"]][f.get("severity", "ok")] += 1
    nodes_passing = sum(1 for t in per_target.values()
                        if t["error"] == 0 and t["critical"] == 0)
    nodes_critical = sum(1 for t in per_target.values() if t["critical"] > 0)
    blockers = sorted({f["check_id"] for f in findings
                       if f.get("severity") == "critical"})

    # Delta vs prior run
    prior_score: Optional[float] = None
    delta: Optional[float] = None
    rerun_of = state.get("rerun_of")
    target_run = rerun_of
    if not target_run:
        prior = await query_corpus(
            "MATCH (r:ValidationRun) WHERE r.overall_score IS NOT NULL "
            "RETURN r.run_id AS id, r.overall_score AS s, r.completed_at AS t "
            "ORDER BY r.completed_at DESC LIMIT 2", {})
        # The most recent IS this run if it's already persisted; pick the
        # second one. If only one, none.
        if len(prior) >= 1 and prior[0]["id"] != state["run_id"]:
            prior_score = float(prior[0]["s"])
        elif len(prior) >= 2:
            prior_score = float(prior[1]["s"])
    else:
        rows = await query_corpus(
            "MATCH (r:ValidationRun {run_id: $rid}) RETURN r.overall_score AS s",
            {"rid": rerun_of})
        if rows:
            prior_score = float(rows[0]["s"])
    if prior_score is not None:
        delta = score - prior_score

    verdict = ValidationVerdict(
        run_id=state["run_id"],
        started_at=state["started_at"].isoformat(),
        completed_at=datetime.now(timezone.utc).isoformat(),
        total_targets=len(state.get("universe_targets") or []),
        findings_by_severity=dict(by_severity),
        findings_by_check=dict(by_check),
        findings_by_dimension=dict(by_dimension),
        overall_score=score,
        overall_grade=grade,
        nodes_fully_passing=nodes_passing,
        nodes_with_critical=nodes_critical,
        blockers=blockers,
        report_md_path="",
        findings_persisted=0,
    )
    return {"verdict": verdict, "prior_score": prior_score, "delta_score": delta}


# ═════════════════════════════════════════════════════════════════════
# Phase 13 — Persist :ValidationRun + :ValidationFinding
# Reuses the existing schema; extended dimensions land in the same
# `findings_by_dimension` JSON.
# ═════════════════════════════════════════════════════════════════════
async def phase_13_persist(state: ComprehensiveState) -> dict:
    if not state.get("persist_findings_to_graph", True):
        return {}
    v = state["verdict"]
    if not v:
        return {}
    findings = state.get("findings") or []
    rid = state["run_id"]

    # 13a) :ValidationRun
    await query_corpus(
        """
        MERGE (r:ValidationRun {run_id: $rid})
        SET r.started_at        = $started,
            r.completed_at      = $completed,
            r.total_targets     = $total,
            r.overall_score     = $score,
            r.overall_grade     = $grade,
            r.nodes_fully_passing = $passing,
            r.nodes_with_critical = $critical,
            r.blockers          = $blockers,
            r.findings_count    = $fcount,
            r.by_severity_json  = $sev,
            r.by_check_json     = $bcheck,
            r.by_dimension_json = $bdim,
            r.kind              = 'comprehensive',
            r.prior_score       = $prior,
            r.delta_score       = $delta
        """,
        {
            "rid": rid,
            "started":   v["started_at"],
            "completed": v["completed_at"],
            "total":     v["total_targets"],
            "score":     v["overall_score"],
            "grade":     v["overall_grade"],
            "passing":   v["nodes_fully_passing"],
            "critical":  v["nodes_with_critical"],
            "blockers":  v["blockers"],
            "fcount":    len(findings),
            "sev":       json.dumps(v["findings_by_severity"], ensure_ascii=False),
            "bcheck":    json.dumps(v["findings_by_check"], ensure_ascii=False),
            "bdim":      json.dumps(v["findings_by_dimension"], ensure_ascii=False),
            "prior":     state.get("prior_score"),
            "delta":     state.get("delta_score"),
        },
    )

    # 13b) :ValidationFinding (batch in chunks)
    persisted = 0
    BATCH = 200
    for i in range(0, len(findings), BATCH):
        chunk = findings[i:i + BATCH]
        rows = []
        for f in chunk:
            fid = f"{rid}:{f.get('check_id','?')}:{f.get('target_id','?')}:{i+len(rows)}"
            rows.append({
                "finding_id":  fid,
                "rid":         rid,
                "check_id":    f.get("check_id", "?"),
                "dimension":   f.get("check_dimension", "?"),
                "target_kind": f.get("target_kind", "?"),
                "target_id":   f.get("target_id", "?"),
                "severity":    f.get("severity", "ok"),
                "passed":      bool(f.get("passed", True)),
                "reason":      (f.get("reason") or "")[:1500],
                "metric":      f.get("metric"),
                "evidence_json": json.dumps(f.get("evidence") or {},
                                              ensure_ascii=False, default=str)[:6000],
            })
        await query_corpus(
            """
            UNWIND $rows AS r
            MERGE (vf:ValidationFinding {finding_id: r.finding_id})
            SET vf.run_id = r.rid,
                vf.check_id = r.check_id,
                vf.dimension = r.dimension,
                vf.target_kind = r.target_kind,
                vf.target_id = r.target_id,
                vf.severity = r.severity,
                vf.passed = r.passed,
                vf.reason = r.reason,
                vf.metric = r.metric,
                vf.evidence_json = r.evidence_json
            WITH vf, r
            MATCH (run:ValidationRun {run_id: r.rid})
            MERGE (run)-[:PRODUCED]->(vf)
            """,
            {"rows": rows},
        )
        persisted += len(rows)

    # Attach EVALUATED edges where target is a known :Deduction or :Lever
    await query_corpus(
        """
        MATCH (vf:ValidationFinding {run_id: $rid})
        WHERE vf.target_kind = 'Deduction'
        MATCH (d:Deduction {canonical_id: vf.target_id})
        MERGE (vf)-[:EVALUATED]->(d)
        """, {"rid": rid})
    await query_corpus(
        """
        MATCH (vf:ValidationFinding {run_id: $rid})
        WHERE vf.target_kind = 'Lever'
        MATCH (l:Lever {canonical_id: vf.target_id})
        MERGE (vf)-[:EVALUATED]->(l)
        """, {"rid": rid})

    v["findings_persisted"] = persisted
    return {"verdict": v}


# ═════════════════════════════════════════════════════════════════════
# Phase 14 — Render Markdown report
# ═════════════════════════════════════════════════════════════════════
async def phase_14_report(state: ComprehensiveState) -> dict:
    v = state["verdict"]
    if not v:
        return {}
    findings = state.get("findings") or []
    snapshot = state.get("snapshot") or {}
    rid = state["run_id"]
    delta = state.get("delta_score")
    prior = state.get("prior_score")

    lines: list[str] = []
    lines.append(f"# Comprehensive Ontology Validation — `{rid}`")
    lines.append("")
    lines.append(f"- **Grade:** **{v['overall_grade']}**   "
                  f"**Score:** **{v['overall_score']:.1f} / 100**")
    if delta is not None:
        sign = "+" if delta >= 0 else ""
        lines.append(f"- **Δ vs prior:** {sign}{delta:.1f}  (prior was {prior:.1f})")
    lines.append(f"- **Targets graded:** {v['total_targets']:,} :Deduction nodes")
    lines.append(f"- **Levers checked:** {len(snapshot.get('levers', []))}")
    lines.append(f"- **Forms checked:** {len(snapshot.get('forms', []))}")
    lines.append(f"- **RejectedSpecs analysed:** {len(snapshot.get('rejected', []))}")
    lines.append(f"- **Completed:** {v['completed_at']}")
    lines.append(f"- **Findings persisted:** {v['findings_persisted']:,} as `:ValidationFinding`")
    lines.append("")

    if v["blockers"]:
        lines.append("## 🚨 Blockers (≥1 critical finding)")
        for b in v["blockers"]:
            n = sum(1 for f in findings
                     if f.get("check_id") == b and f.get("severity") == "critical")
            lines.append(f"- `{b}` — {n} critical")
        lines.append("")

    # Severity breakdown
    lines.append("## Severity distribution")
    sev = v["findings_by_severity"]
    for k in ("ok", "info", "warning", "error", "critical"):
        lines.append(f"- {k:>8}: {sev.get(k, 0):,}")
    lines.append("")

    # Per-dimension drill-down
    lines.append("## Findings by dimension")
    dim = v["findings_by_dimension"]
    for d in sorted(dim.keys()):
        lines.append(f"- **{d}** — {dim[d]:,} findings")
    lines.append("")

    # Failing-check histogram (errors + criticals only)
    bad = Counter(f["check_id"] for f in findings
                   if f.get("severity") in ("error", "critical"))
    if bad:
        lines.append("## Failing checks (errors + criticals)")
        for cid, n in bad.most_common(30):
            lines.append(f"- `{cid}` — {n}")
        lines.append("")

    # Warning histogram
    warns = Counter(f["check_id"] for f in findings if f.get("severity") == "warning")
    if warns:
        lines.append("## Warning checks")
        for cid, n in warns.most_common(30):
            lines.append(f"- `{cid}` — {n}")
        lines.append("")

    # Triage queue
    lines.append("## Triage queue (for Claude/human judge)")
    for f in findings:
        if f.get("check_dimension") == "triage" and f.get("severity") == "info":
            lines.append(f"### {f['check_id']}")
            lines.append(f"- {f.get('reason', '')}")
            ev = f.get("evidence") or {}
            sample = ev.get("sample") or ev.get("suspects") or []
            if isinstance(sample, list):
                for item in sample[:10]:
                    lines.append(f"  - `{item}`")
            lines.append("")

    # Universe-level findings
    univ = [f for f in findings if f.get("target_kind") == "universe"
            and f.get("check_dimension") != "triage"]
    if univ:
        lines.append("## Universe-level findings")
        for f in univ:
            mark = {"ok": "✓", "info": "ℹ", "warning": "⚠", "error": "✗",
                    "critical": "🔴"}.get(f.get("severity", "ok"), "·")
            lines.append(f"- {mark} `{f['check_id']}` — {f.get('reason', '')}")
        lines.append("")

    # Tail: snapshot summary
    lines.append("## Snapshot summary")
    lines.append(f"- Deductions: {len(snapshot.get('deductions', []))}")
    lines.append(f"- Levers: {len(snapshot.get('levers', []))}")
    lines.append(f"- Forms: {len(snapshot.get('forms', []))}")
    lines.append(f"- Casillas total: "
                  f"{sum(len(v) for v in snapshot.get('casillas', {}).values())}")
    lines.append(f"- Norms in corpus: {len(snapshot.get('norms_meta', {}))}")
    lines.append(f"- PdfDocs: {len(snapshot.get('pdfdocs', {}))}")
    lines.append(f"- RejectedSpecs: {len(snapshot.get('rejected', []))}")
    lines.append("")
    lines.append(f"_Generated at {snapshot.get('loaded_at', '')}._")

    md = "\n".join(lines)
    path = f"/tmp/ontology_validation_comprehensive_{rid}.md"
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(md)
    except Exception:
        path = ""
    v["report_md_path"] = path
    return {"report_md": md, "report_md_path": path, "verdict": v}


# ═════════════════════════════════════════════════════════════════════
# Phase 15 — Record to HiveMind (best-effort)
# ═════════════════════════════════════════════════════════════════════
async def phase_15_hivemind(state: ComprehensiveState) -> dict:
    try:
        import sys
        sys.path.insert(0, "/home/darthship/workbench/hivemind")
        from hivemind import record_decision  # type: ignore
    except Exception:
        return {}
    v = state["verdict"]
    if not v:
        return {}
    delta = state.get("delta_score")
    rationale = (f"Comprehensive ontology validation: {v['total_targets']} "
                  f":Deduction graded across 15 dimensions. "
                  f"Findings: {len(state.get('findings') or [])}.")
    if delta is not None:
        sign = "+" if delta >= 0 else ""
        rationale += f" Δ vs prior run = {sign}{delta:.1f}."
    try:
        record_decision(
            workspace="spain-tax",
            summary=f"Ontology validation v2 — grade {v['overall_grade']} "
                    f"({v['overall_score']:.1f}/100), {v['total_targets']} deductions",
            rationale=rationale,
            tags=["ontology", "validation", "v2", "comprehensive"],
            thoughts=f"run_id={v['run_id']}, blockers={v['blockers']}, "
                    f"severity_dist={v['findings_by_severity']}",
            thoughts_summary=(f"Comprehensive validation lands grade "
                              f"{v['overall_grade']}; report at {v.get('report_md_path')}"),
        )
    except Exception:
        # Best-effort; HiveMind failure must not break a validation run
        pass
    return {}


# ═════════════════════════════════════════════════════════════════════
# Helpers
# ═════════════════════════════════════════════════════════════════════
def _safe_finding(check_id: str, dimension: str, target_kind: str,
                   target_id: str, exc: Exception) -> ValidationFinding:
    return ValidationFinding(
        check_id=check_id, check_dimension=dimension,
        target_kind=target_kind, target_id=target_id,
        severity="error", passed=False,
        reason=f"check raised {type(exc).__name__}: {str(exc)[:200]}",
        metric=None, evidence={"exception": type(exc).__name__},
    )


# ═════════════════════════════════════════════════════════════════════
# Graph build + run
# ═════════════════════════════════════════════════════════════════════
def build_comprehensive_validation_graph():
    g = StateGraph(ComprehensiveState)
    g.add_node("phase_0_load_snapshot",   phase_0_load_snapshot)
    g.add_node("phase_1_run_per_target",  phase_1_run_per_target)
    g.add_node("phase_2_core_U",          phase_2_core_U)
    g.add_node("phase_3_lever_L_sync",    phase_3_lever_L_sync)
    g.add_node("phase_4_lever_L_async",   phase_4_lever_L_async)
    g.add_node("phase_5_form_F",          phase_5_form_F)
    g.add_node("phase_6_provenance_P",    phase_6_provenance_P)
    g.add_node("phase_7_rejection_R",     phase_7_rejection_R)
    g.add_node("phase_8_citation_C",      phase_8_citation_C)
    g.add_node("phase_9_discovery_D",     phase_9_discovery_D)
    g.add_node("phase_10_semantic_S",     phase_10_semantic_S)
    g.add_node("phase_11_triage_J",       phase_11_triage_J)
    g.add_node("phase_12_aggregate",      phase_12_aggregate)
    g.add_node("phase_13_persist",        phase_13_persist)
    g.add_node("phase_14_report",         phase_14_report)
    g.add_node("phase_15_hivemind",       phase_15_hivemind)

    g.set_entry_point("phase_0_load_snapshot")
    # Phase 0 fans out V via Send, then continues to U + extended dims
    g.add_conditional_edges("phase_0_load_snapshot", phase_1_dispatch_V,
                              ["phase_1_run_per_target"])
    # V fan-in -> U
    g.add_edge("phase_1_run_per_target", "phase_2_core_U")
    # Then sequential phase ladder
    g.add_edge("phase_2_core_U",      "phase_3_lever_L_sync")
    g.add_edge("phase_3_lever_L_sync","phase_4_lever_L_async")
    g.add_edge("phase_4_lever_L_async","phase_5_form_F")
    g.add_edge("phase_5_form_F",      "phase_6_provenance_P")
    g.add_edge("phase_6_provenance_P","phase_7_rejection_R")
    g.add_edge("phase_7_rejection_R", "phase_8_citation_C")
    g.add_edge("phase_8_citation_C",  "phase_9_discovery_D")
    g.add_edge("phase_9_discovery_D", "phase_10_semantic_S")
    g.add_edge("phase_10_semantic_S", "phase_11_triage_J")
    g.add_edge("phase_11_triage_J",   "phase_12_aggregate")
    g.add_edge("phase_12_aggregate",  "phase_13_persist")
    g.add_edge("phase_13_persist",    "phase_14_report")
    g.add_edge("phase_14_report",     "phase_15_hivemind")
    g.add_edge("phase_15_hivemind",   END)
    return g


async def run_comprehensive_validation(
    use_vector_citation_check: bool = False,
    persist_findings_to_graph: bool = True,
    sample_size: int = 0,
    rerun_of: Optional[str] = None,
) -> dict:
    """Compile + invoke the graph. Returns a dict with run_id, verdict, report_md."""
    run_id = f"validate-comp-{uuid.uuid4().hex[:10]}"
    state: ComprehensiveState = {
        "run_id": run_id,
        "started_at": datetime.now(timezone.utc),
        "use_vector_citation_check": use_vector_citation_check,
        "persist_findings_to_graph": persist_findings_to_graph,
        "sample_size": sample_size,
        "rerun_of": rerun_of,
        "findings": [],
    }
    graph = build_comprehensive_validation_graph().compile()
    final = await graph.ainvoke(state)
    return {
        "run_id": run_id,
        "verdict": final.get("verdict"),
        "report_md": final.get("report_md"),
        "report_md_path": final.get("report_md_path"),
        "prior_score": final.get("prior_score"),
        "delta_score": final.get("delta_score"),
        "total_findings": len(final.get("findings") or []),
    }
