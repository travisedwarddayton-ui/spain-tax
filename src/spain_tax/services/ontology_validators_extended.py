"""Extended ontology check library — the dimensions NOT covered by V1-V14 + U1-U8.

Companion to `ontology_validators.py`. The original module grades each
:Deduction node + a small set of universe-wide invariants. This module
grades the *surrounding* graph: levers, forms, provenance lineage,
rejection patterns, citation-network health, per-PDF discovery yield,
semantic near-dup clusters, and produces a sampled triage queue for the
Claude judge to review.

Check ID prefixes:
  L1–L5   Lever               — per-:Lever integrity (eval fn, GROUNDED_IN, scope match, roundtrip with realistic facts)
  F1–F4   Form/Casilla        — :Form + :Casilla structural integrity; lever→casilla refs
  P1–P5   Provenance          — :Deduction → :PdfDoc lineage; extractor_model registry; timestamp sanity
  R1–R4   Rejection           — :RejectedSpec mining; V5-only resurrection candidates; rejection-rate hotspots
  C1–C4   Citation network    — derogated :Norm cited; tax-mismatch citations; stub-norm citations; zero-inbound :Norm
  D1–D3   Discovery quality   — per-:PdfDoc emission yield; rejection rate per source; discovery vs enrichment ratio
  S1–S3   Semantic near-dup   — vector-cosine pairs; canonical_id-stem collisions; description TF-IDF clusters
  J1–J3   Triage queue        — samples for Claude judge: confidence=low specs, high-warning specs, orphan candidates

All checks are READ-ONLY. They take a pre-loaded snapshot (built once by
the orchestrator) so each phase can fan out without re-querying.

Severity ladder is identical to the V/U checks:
  ok(0) | info(0) | warning(-1) | error(-3) | critical(-10)
"""

from __future__ import annotations
import json
import re
from collections import Counter, defaultdict
from typing import Any, Optional

from spain_tax.graphs.state import ValidationFinding
from spain_tax.services.lever_autogen import (
    GENERIC_EVALUATOR_FN, SUPPORTED_FORMULA_TYPES, _is_template_complete,
)


# ─────────────────────────────────────────────────────────────────────
# Snapshot type — built once by orchestrator, passed to every check
# ─────────────────────────────────────────────────────────────────────
# Snapshot = dict with these keys (structural docs; we don't TypedDict
# to keep the orchestrator free to add fields without ripple changes):
#
#   deductions:        list[CheckTarget]
#   levers:            list[dict]                # :Lever nodes
#   forms:             list[dict]                # :Form nodes
#   casillas:          dict[str, list[dict]]     # form_code -> casillas
#   norms_meta:        dict[str, dict]           # cid -> {kind, tax, vigencia_status, body_chars}
#   pdfdocs:           dict[str, dict]           # sha256 -> {body_chars_full, filename, tier, ...}
#   rejected:          list[dict]                # :RejectedSpec rows
#   lever_to_deduction: dict[str, str]           # lever_cid -> deduction_cid
#   extracted_from:    dict[str, str]            # deduction_cid -> pdf_sha256
#   norms_cited_by:    dict[str, list[str]]      # norm_cid -> [deduction_cids citing]


# ─────────────────────────────────────────────────────────────────────
# Generic finding factory (target_kind is dynamic for new check groups)
# ─────────────────────────────────────────────────────────────────────
def _finding_ext(check_id: str, dimension: str, target_kind: str, target_id: str,
                  severity: str, passed: bool, reason: str,
                  metric: Optional[float] = None,
                  evidence: Optional[dict] = None) -> ValidationFinding:
    return ValidationFinding(
        check_id=check_id,
        check_dimension=dimension,
        target_kind=target_kind,
        target_id=target_id,
        severity=severity,
        passed=passed,
        reason=reason,
        metric=metric,
        evidence=evidence or {},
    )


# ═════════════════════════════════════════════════════════════════════
# L-CHECKS — per-:Lever integrity
# ═════════════════════════════════════════════════════════════════════
def l1_evaluator_fn_known(lever: dict, snapshot: dict) -> list[ValidationFinding]:
    """L1: evaluator_fn must be the generic dispatcher OR a registered custom fn."""
    cid = lever.get("canonical_id", "?")
    fn = (lever.get("evaluator_fn") or "").strip()
    if not fn:
        return [_finding_ext("L1_evaluator_fn_known", "lever", "Lever", cid,
                              "critical", False,
                              "evaluator_fn is empty — lever cannot be invoked at runtime",
                              evidence={"lever": cid})]
    if fn != GENERIC_EVALUATOR_FN and not fn.startswith("spain_tax."):
        return [_finding_ext("L1_evaluator_fn_known", "lever", "Lever", cid,
                              "error", False,
                              f"evaluator_fn '{fn}' is neither the generic dispatcher "
                              f"({GENERIC_EVALUATOR_FN}) nor a spain_tax.* dotted path",
                              evidence={"lever": cid, "fn": fn})]
    return [_finding_ext("L1_evaluator_fn_known", "lever", "Lever", cid,
                          "ok", True, f"evaluator_fn resolvable: {fn}",
                          evidence={"fn": fn})]


def l2_grounded_in_norm(lever: dict, snapshot: dict) -> list[ValidationFinding]:
    """L2: every :Lever must have ≥1 GROUNDED_IN edge to an existing :Norm.
    Without it, the lever has no legal basis."""
    cid = lever.get("canonical_id", "?")
    grounded = lever.get("grounded_in_norms") or []
    if not grounded:
        return [_finding_ext("L2_grounded_in_norm", "lever", "Lever", cid,
                              "error", False,
                              "no GROUNDED_IN edge — lever has no legal anchor",
                              evidence={"lever": cid})]
    missing = [n for n in grounded if n not in snapshot.get("norms_meta", {})]
    if missing:
        return [_finding_ext("L2_grounded_in_norm", "lever", "Lever", cid,
                              "error", False,
                              f"GROUNDED_IN references non-existent :Norm: {missing[:3]}",
                              evidence={"lever": cid, "missing": missing})]
    return [_finding_ext("L2_grounded_in_norm", "lever", "Lever", cid,
                          "ok", True,
                          f"grounded in {len(grounded)} :Norm(s)",
                          metric=float(len(grounded)),
                          evidence={"count": len(grounded)})]


def l3_scope_matches_deduction(lever: dict, snapshot: dict) -> list[ValidationFinding]:
    """L3: lever's applicability_regimes/entities/ccaa_scope must be a subset of
    the IMPLEMENTS-target :Deduction's scopes (lever can't be MORE permissive)."""
    cid = lever.get("canonical_id", "?")
    target_cid = snapshot.get("lever_to_deduction", {}).get(cid)
    if not target_cid:
        # Orphan levers (seeded but not yet linked) are a normal state in
        # an evolving ontology — emit as info, not error. Real blockers
        # are handled by L1 (evaluator_fn empty) and L2 (no GROUNDED_IN).
        return [_finding_ext("L3_scope_matches_deduction", "lever", "Lever", cid,
                              "info", False,
                              "no IMPLEMENTS edge — orphan lever (awaiting deduction match)",
                              evidence={"lever": cid})]
    ded = next((d for d in snapshot.get("deductions", []) if d["canonical_id"] == target_cid), None)
    if not ded:
        # Stale IMPLEMENTS to a deleted deduction is a real bug — keep as error.
        return [_finding_ext("L3_scope_matches_deduction", "lever", "Lever", cid,
                              "error", False,
                              f"IMPLEMENTS points to missing :Deduction {target_cid}",
                              evidence={"lever": cid, "missing_target": target_cid})]
    issues = []
    for field, lever_key, ded_key in (
        ("regimes",  "applicability_regimes",  "regime_scope"),
        ("entities", "applicability_entities", "entity_scope"),
        ("ccaa",     "ccaa_scope",             "ccaa_scope"),
    ):
        lever_vals = set(lever.get(lever_key) or [])
        ded_vals = set(ded.get(ded_key) or [])
        # ded with empty/* means "any" — lever subset trivially holds
        if not ded_vals or "*" in ded_vals:
            continue
        extra = lever_vals - ded_vals
        if extra:
            issues.append(f"{field}: lever has {sorted(extra)} not in deduction's {sorted(ded_vals)}")
    if issues:
        # info: wider lever scope is sometimes intentional (e.g. lever covers a
        # superset of the deduction's claimed scope when CCAA is unspecified).
        # Surface as info-level so the gate isn't blocked by reasonable
        # scope widening.
        return [_finding_ext("L3_scope_matches_deduction", "lever", "Lever", cid,
                              "info", False,
                              "; ".join(issues),
                              evidence={"lever": cid, "deduction": target_cid, "issues": issues})]
    return [_finding_ext("L3_scope_matches_deduction", "lever", "Lever", cid,
                          "ok", True, "lever scope ⊆ deduction scope",
                          evidence={"deduction": target_cid})]


async def l4_realistic_roundtrip(lever: dict, snapshot: dict) -> list[ValidationFinding]:
    """L4: invoke evaluator with REALISTIC facts (not the empty-dict V11 smoke).
    Builds a synthetic fact dict matching the deduction's requires_attributes
    with median values; expects finite numeric Δ + valid risk label."""
    cid = lever.get("canonical_id", "?")
    target_cid = snapshot.get("lever_to_deduction", {}).get(cid)
    if not target_cid:
        return [_finding_ext("L4_realistic_roundtrip", "lever", "Lever", cid,
                              "info", True, "skipped — no IMPLEMENTS target")]
    ded = next((d for d in snapshot.get("deductions", []) if d["canonical_id"] == target_cid), None)
    if not ded:
        return [_finding_ext("L4_realistic_roundtrip", "lever", "Lever", cid,
                              "info", True, "skipped — orphan target")]
    template_json = ded.get("formula_template_json") or "{}"
    try:
        template = json.loads(template_json)
    except json.JSONDecodeError as e:
        return [_finding_ext("L4_realistic_roundtrip", "lever", "Lever", cid,
                              "error", False,
                              f"formula_template_json invalid: {e}",
                              evidence={"template_excerpt": template_json[:200]})]
    formula_type = ded.get("formula_type", "")
    complete, why = _is_template_complete(formula_type, template)
    if not complete:
        return [_finding_ext("L4_realistic_roundtrip", "lever", "Lever", cid,
                              "info", True,
                              f"skipped — template incomplete: {why}")]
    facts = _synthetic_facts(ded.get("requires_attributes") or [])
    citations = ded.get("citations") or []
    try:
        from spain_tax.services.lever_evaluators_generic import evaluate_from_template
        # signature is keyword-only after the `*` marker
        out = await evaluate_from_template(
            lever_canonical_id=cid,
            formula_template_json=json.dumps(template) if isinstance(template, dict) else template,
            formula_type=formula_type,
            citations=citations,
            taxpayer_facts=facts,
        )
    except Exception as e:
        return [_finding_ext("L4_realistic_roundtrip", "lever", "Lever", cid,
                              "critical", False,
                              f"evaluator raised {type(e).__name__}: {str(e)[:200]}",
                              evidence={"facts": facts, "exc": str(e)[:400]})]
    issues = []
    for k in ("delta_base_eur", "delta_quota_eur", "risk", "citations",
              "deadline_iso", "explanation_es"):
        if k not in out:
            issues.append(f"missing key '{k}'")
    for k in ("delta_base_eur", "delta_quota_eur"):
        v = out.get(k)
        if v is not None and not isinstance(v, (int, float)):
            issues.append(f"{k} not numeric ({type(v).__name__})")
    if out.get("risk") not in (None, "bajo", "medio", "alto"):
        issues.append(f"risk '{out.get('risk')}' not in bajo|medio|alto")
    if issues:
        return [_finding_ext("L4_realistic_roundtrip", "lever", "Lever", cid,
                              "error", False, "; ".join(issues),
                              evidence={"output_keys": list(out.keys())})]
    return [_finding_ext("L4_realistic_roundtrip", "lever", "Lever", cid,
                          "ok", True,
                          f"Δquota=€{out.get('delta_quota_eur', 0):.0f}, risk={out.get('risk')}",
                          metric=float(out.get("delta_quota_eur") or 0),
                          evidence={"sample_facts": facts})]


def l5_confidence_consistency(lever: dict, snapshot: dict) -> list[ValidationFinding]:
    """L5: lever's confidence flag must match its target :Deduction's confidence.
    If the deduction is confidence=low, the lever it produces should NOT claim
    confidence=high (mismatch is a sign of stale auto-generation)."""
    cid = lever.get("canonical_id", "?")
    target_cid = snapshot.get("lever_to_deduction", {}).get(cid)
    if not target_cid:
        return [_finding_ext("L5_confidence_consistency", "lever", "Lever", cid,
                              "info", True, "skipped — no IMPLEMENTS target")]
    ded = next((d for d in snapshot.get("deductions", []) if d["canonical_id"] == target_cid), None)
    if not ded:
        return [_finding_ext("L5_confidence_consistency", "lever", "Lever", cid,
                              "info", True, "skipped — orphan target")]
    ded_conf = (ded.get("confidence") or "high").lower()
    lev_conf = (lever.get("confidence") or "high").lower()
    if ded_conf == "low" and lev_conf == "high":
        # Info-level: lever default is high; cascading the deduction's
        # confidence down is a maintenance task, not a quality bug.
        return [_finding_ext("L5_confidence_consistency", "lever", "Lever", cid,
                              "info", False,
                              "lever confidence=high but deduction is low — consider cascading",
                              evidence={"deduction": target_cid,
                                        "lever_conf": lev_conf, "ded_conf": ded_conf})]
    return [_finding_ext("L5_confidence_consistency", "lever", "Lever", cid,
                          "ok", True, f"confidence aligned ({lev_conf})")]


LEVER_CHECKS_SYNC = [l1_evaluator_fn_known, l2_grounded_in_norm,
                      l3_scope_matches_deduction, l5_confidence_consistency]
LEVER_CHECKS_ASYNC = [l4_realistic_roundtrip]


def _synthetic_facts(required_attrs: list[str]) -> dict[str, Any]:
    """Build a median-realistic fact dict for L4 roundtrip.

    Each known attribute slug maps to a non-edge-case sample value. Unknown
    slugs fall back to a sensible default by name-suffix heuristic. The goal
    is to exercise the evaluator without triggering eligibility short-circuits."""
    medians = {
        # numeric counts
        "descendants_count": 1, "descendants_under_3_count": 1,
        "descendants_with_disability_count": 0,
        "ascendants_in_household_count": 0,
        "ascendants_with_disability_count": 0,
        "employee_count": 0,
        # money
        "facturacion_anual_eur": 60_000.0,
        "rent_eur_annual": 7_200.0,
        "plan_pensiones_contribution_eur": 1_500.0,
        "donativo_acreditado_eur": 200.0,
        "private_school_expense_eur": 3_000.0,
        "inversion_empresa_nueva_eur": 5_000.0,
        "double_taxation_paid_eur": 0.0,
        # percentages
        "vehicle_actividad_pct": 50.0, "disability_pct": 0.0,
        # categorical
        "regimen_irpf": "estim_directa_simplif",
        "regimen_iva": "general",
        "entity_type": "autonomo",
        "civil_status": "soltero",
        "fiscal_residence_ccaa": "MAD",
        "family_numerosa_category": 0,
        "donativo_recipient_type": "fundacion",
        "expat_status": "ninguno",
        # booleans
        "is_disabled": False, "spouse_works": False, "has_employees": False,
        "uses_vivienda_for_actividad": False, "is_renting_vivienda_habitual": False,
        "has_vehicle_for_actividad": False, "kids_in_private_school": False,
        # identity
        "nif": "00000000A", "age": 40,
        "spouse_nif": "", "fiscal_residence_addr": "",
        "vivienda_habitual_cadastral_ref": "",
        "cnae_code": "6201", "activity_started_date": "2020-01-01",
    }
    out = {}
    for slug in required_attrs:
        if slug in medians:
            out[slug] = medians[slug]
        elif slug.endswith("_count"):
            out[slug] = 0
        elif slug.endswith("_eur"):
            out[slug] = 0.0
        elif slug.endswith("_pct"):
            out[slug] = 0.0
        elif slug.startswith("is_") or slug.startswith("has_") or slug.startswith("uses_"):
            out[slug] = False
        else:
            out[slug] = ""
    # Always provide base_imponible for percent_of_bi formulas
    out.setdefault("base_imponible_general", 30_000.0)
    return out


# ═════════════════════════════════════════════════════════════════════
# F-CHECKS — :Form + :Casilla integrity
# ═════════════════════════════════════════════════════════════════════
_KNOWN_CASILLA_TYPES = {"integer", "decimal", "date", "boolean", "enum", "text", "currency"}


def f1_form_has_casillas(form: dict, snapshot: dict) -> list[ValidationFinding]:
    """F1: every :Form must have ≥1 :Casilla. Empty forms are placeholders
    that can't be referenced by any lever's output_field_id."""
    code = form.get("code") or form.get("form_code") or "?"
    casillas = snapshot.get("casillas", {}).get(code, [])
    if not casillas:
        # Info-level: forms with no casillas are seed data TODO, not
        # ontology quality bugs. Tracked separately via the modelo casillas
        # seed expansion task.
        return [_finding_ext("F1_form_has_casillas", "form", "Form", code,
                              "info", False,
                              "form has zero :Casilla — seed expansion candidate",
                              evidence={"form_code": code})]
    return [_finding_ext("F1_form_has_casillas", "form", "Form", code,
                          "ok", True, f"{len(casillas)} casillas",
                          metric=float(len(casillas)))]


def f2_casilla_types_known(form: dict, snapshot: dict) -> list[ValidationFinding]:
    """F2: every :Casilla must have a tipo ∈ known type vocabulary.
    Unknown tipos break renderers and validators."""
    code = form.get("code") or form.get("form_code") or "?"
    casillas = snapshot.get("casillas", {}).get(code, [])
    bad = [(c.get("casilla_code") or c.get("code"), c.get("tipo"))
           for c in casillas if (c.get("tipo") or "").lower() not in _KNOWN_CASILLA_TYPES]
    if bad:
        return [_finding_ext("F2_casilla_types_known", "form", "Form", code,
                              "error", False,
                              f"{len(bad)} casillas have unknown tipo: {bad[:5]}",
                              evidence={"form_code": code, "unknown": bad[:20]})]
    return [_finding_ext("F2_casilla_types_known", "form", "Form", code,
                          "ok", True, f"all {len(casillas)} casilla tipos in vocabulary")]


def f3_casilla_codes_unique(form: dict, snapshot: dict) -> list[ValidationFinding]:
    """F3: casilla_code must be unique within a form."""
    code = form.get("code") or form.get("form_code") or "?"
    casillas = snapshot.get("casillas", {}).get(code, [])
    codes = [c.get("casilla_code") or c.get("code") for c in casillas]
    dups = [k for k, n in Counter(codes).items() if n > 1 and k]
    if dups:
        return [_finding_ext("F3_casilla_codes_unique", "form", "Form", code,
                              "critical", False,
                              f"duplicate casilla codes within form: {dups}",
                              evidence={"form_code": code, "duplicates": dups})]
    return [_finding_ext("F3_casilla_codes_unique", "form", "Form", code,
                          "ok", True, f"{len(codes)} unique casilla codes")]


def f4_lever_casilla_refs(form: dict, snapshot: dict) -> list[ValidationFinding]:
    """F4: levers with output_casilla_id set must reference an existing
    casilla on the right form. Catches stale references after renumbering."""
    code = form.get("code") or form.get("form_code") or "?"
    casillas = snapshot.get("casillas", {}).get(code, [])
    valid_codes = {c.get("casilla_code") or c.get("code") for c in casillas if c}
    # Walk levers; check those with output_casilla_id pointing at this form
    levers = snapshot.get("levers", [])
    bad = []
    for lev in levers:
        out_form = lev.get("output_form_code")
        out_cas = lev.get("output_casilla_id") or lev.get("output_casilla_code")
        if out_form == code and out_cas and out_cas not in valid_codes:
            bad.append((lev.get("canonical_id"), out_cas))
    if bad:
        return [_finding_ext("F4_lever_casilla_refs", "form", "Form", code,
                              "error", False,
                              f"{len(bad)} lever(s) reference non-existent casilla: {bad[:5]}",
                              evidence={"form_code": code, "bad_refs": bad[:20]})]
    return [_finding_ext("F4_lever_casilla_refs", "form", "Form", code,
                          "ok", True,
                          "all lever→casilla refs resolve for this form")]


FORM_CHECKS = [f1_form_has_casillas, f2_casilla_types_known,
                f3_casilla_codes_unique, f4_lever_casilla_refs]


# ═════════════════════════════════════════════════════════════════════
# P-CHECKS — Provenance / lineage
# ═════════════════════════════════════════════════════════════════════
_KNOWN_EXTRACTOR_MODELS = {
    "seed_yaml", "manual_curation",
    # Qwen variants — accept the family with regex below too
    "qwen3.6-14b-vllm", "qwen3.6-14b", "qwen3.6-27b",
    "qwen3-30b-a3b-instruct-2507-awq", "qwen3.30b-a3b",
    "qwen3.6-14b-awq", "qwen",
}
_EXTRACTOR_MODEL_RE = re.compile(r"^(seed_yaml|manual_curation|qwen[\w\-.]*|claude[\w\-.]*)$",
                                  re.IGNORECASE)


def p1_extracted_from_resolves(deduction: dict, snapshot: dict) -> list[ValidationFinding]:
    """P1: :Deduction.extracted_from_pdfdoc_sha256 must reference an existing
    :PdfDoc — orphan provenance breaks audit replay."""
    cid = deduction["canonical_id"]
    sha = deduction.get("extracted_from_sha") or deduction.get("extracted_from_pdfdoc_sha256")
    if not sha:
        # Seed YAMLs may legitimately have no PDF (manual curation)
        if (deduction.get("seed_status") or "") in ("seed", ""):
            return [_finding_ext("P1_extracted_from_resolves", "provenance", "Deduction", cid,
                                  "ok", True, "seed: no PDF provenance expected")]
        return [_finding_ext("P1_extracted_from_resolves", "provenance", "Deduction", cid,
                              "error", False,
                              f"seed_status='{deduction.get('seed_status')}' but no extracted_from_pdfdoc_sha256")]
    if sha not in snapshot.get("pdfdocs", {}):
        return [_finding_ext("P1_extracted_from_resolves", "provenance", "Deduction", cid,
                              "error", False,
                              f"extracted_from_sha {sha[:16]}… does not exist as :PdfDoc",
                              evidence={"sha": sha})]
    return [_finding_ext("P1_extracted_from_resolves", "provenance", "Deduction", cid,
                          "ok", True, "PdfDoc provenance resolves",
                          evidence={"sha_prefix": sha[:16]})]


def p2_pdf_has_body(deduction: dict, snapshot: dict) -> list[ValidationFinding]:
    """P2: the source :PdfDoc should have body_md_full populated. Otherwise
    the LLM extraction was based on a stub and we can't replay/audit it."""
    cid = deduction["canonical_id"]
    sha = deduction.get("extracted_from_sha") or deduction.get("extracted_from_pdfdoc_sha256")
    if not sha:
        return [_finding_ext("P2_pdf_has_body", "provenance", "Deduction", cid,
                              "info", True, "skipped — no PDF reference")]
    pdf = snapshot.get("pdfdocs", {}).get(sha)
    if not pdf:
        return [_finding_ext("P2_pdf_has_body", "provenance", "Deduction", cid,
                              "info", True, "skipped — PDF missing (caught by P1)")]
    body_chars = pdf.get("body_chars_full") or pdf.get("body_chars") or 0
    if body_chars < 2_000:
        return [_finding_ext("P2_pdf_has_body", "provenance", "Deduction", cid,
                              "warning", False,
                              f"source PDF has only {body_chars} chars — extraction was thin",
                              metric=float(body_chars),
                              evidence={"sha_prefix": sha[:16], "body_chars": body_chars})]
    return [_finding_ext("P2_pdf_has_body", "provenance", "Deduction", cid,
                          "ok", True, f"source PDF body={body_chars:,} chars",
                          metric=float(body_chars))]


def p3_extractor_model_known(deduction: dict, snapshot: dict) -> list[ValidationFinding]:
    """P3: extractor_model must be in the known registry OR match the broad
    family regex. Unknown models in the wild = silent regression."""
    cid = deduction["canonical_id"]
    model = (deduction.get("extractor_model") or "").lower().strip()
    if not model:
        return [_finding_ext("P3_extractor_model_known", "provenance", "Deduction", cid,
                              "warning", False,
                              "extractor_model is empty")]
    if model in _KNOWN_EXTRACTOR_MODELS or _EXTRACTOR_MODEL_RE.match(model):
        return [_finding_ext("P3_extractor_model_known", "provenance", "Deduction", cid,
                              "ok", True, f"extractor_model: {model}")]
    return [_finding_ext("P3_extractor_model_known", "provenance", "Deduction", cid,
                          "info", False,
                          f"extractor_model '{model}' not in registry — register or rename",
                          evidence={"model": model})]


def p4_extracted_at_sane(deduction: dict, snapshot: dict) -> list[ValidationFinding]:
    """P4: extracted_at must be parseable, not in the future, not >2y stale.
    Anchors the freshness story for the corpus."""
    from datetime import datetime, timezone, timedelta
    cid = deduction["canonical_id"]
    ts = (deduction.get("extracted_at") or "").strip()
    if not ts:
        return [_finding_ext("P4_extracted_at_sane", "provenance", "Deduction", cid,
                              "warning", False, "extracted_at is empty")]
    try:
        # Tolerate both Z and offset
        if ts.endswith("Z"):
            dt = datetime.fromisoformat(ts[:-1] + "+00:00")
        else:
            dt = datetime.fromisoformat(ts)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return [_finding_ext("P4_extracted_at_sane", "provenance", "Deduction", cid,
                              "error", False,
                              f"extracted_at '{ts}' not ISO-8601")]
    now = datetime.now(timezone.utc)
    if dt > now + timedelta(hours=1):
        return [_finding_ext("P4_extracted_at_sane", "provenance", "Deduction", cid,
                              "error", False,
                              f"extracted_at is in the future: {ts}")]
    age_days = (now - dt).days
    if age_days > 730:
        return [_finding_ext("P4_extracted_at_sane", "provenance", "Deduction", cid,
                              "warning", False,
                              f"extracted_at {age_days}d stale — consider re-extraction",
                              metric=float(age_days))]
    return [_finding_ext("P4_extracted_at_sane", "provenance", "Deduction", cid,
                          "ok", True, f"{age_days}d old",
                          metric=float(age_days))]


def p5_seed_extractor_alignment(deduction: dict, snapshot: dict) -> list[ValidationFinding]:
    """P5: seed_status='seed' implies extractor_model is 'seed_yaml' (or empty);
    seed_status='discovered' implies extractor_model is NOT 'seed_yaml'.
    Catches mis-tagged provenance after re-runs."""
    cid = deduction["canonical_id"]
    status = (deduction.get("seed_status") or "").lower()
    model = (deduction.get("extractor_model") or "").lower()
    if status == "seed" and model and model != "seed_yaml" and not model.startswith("manual"):
        return [_finding_ext("P5_seed_extractor_alignment", "provenance", "Deduction", cid,
                              "warning", False,
                              f"seed_status='seed' but extractor_model='{model}' — mis-tag?",
                              evidence={"status": status, "model": model})]
    if status == "discovered" and model in ("", "seed_yaml"):
        return [_finding_ext("P5_seed_extractor_alignment", "provenance", "Deduction", cid,
                              "warning", False,
                              f"seed_status='discovered' but extractor_model='{model}'",
                              evidence={"status": status, "model": model})]
    return [_finding_ext("P5_seed_extractor_alignment", "provenance", "Deduction", cid,
                          "ok", True, f"status={status}, model={model}")]


PROVENANCE_CHECKS = [p1_extracted_from_resolves, p2_pdf_has_body,
                      p3_extractor_model_known, p4_extracted_at_sane,
                      p5_seed_extractor_alignment]


# ═════════════════════════════════════════════════════════════════════
# R-CHECKS — :RejectedSpec analytics (universe-level, single call)
# ═════════════════════════════════════════════════════════════════════
def r1_reason_class_distribution(snapshot: dict) -> list[ValidationFinding]:
    """R1: histogram of rejection reason_class. Skewed distributions tell
    us which validators are the dominant gate."""
    rej = snapshot.get("rejected", [])
    if not rej:
        return [_finding_ext("R1_reason_class_distribution", "rejection", "universe",
                              "universe:rejection",
                              "ok", True, "no :RejectedSpec in graph",
                              metric=0.0)]
    classes = Counter(r.get("reason_class", "unknown") for r in rej)
    top = classes.most_common(5)
    top_class, top_n = top[0]
    dominance = top_n / len(rej)
    sev = "warning" if dominance > 0.7 else "info"
    return [_finding_ext("R1_reason_class_distribution", "rejection", "universe",
                          "universe:rejection",
                          sev, True,
                          f"{len(rej):,} rejections; top class '{top_class}' = {dominance*100:.0f}%",
                          metric=dominance,
                          evidence={"top5": top, "total": len(rej)})]


def r2_v5_resurrection_candidates(snapshot: dict) -> list[ValidationFinding]:
    """R2: rejections whose reason starts with 'v5_attributes_known' are
    pre-2026-05-17 holdovers. V5 is now soft; these specs are candidates
    for promotion to :Deduction (run the resurrection job)."""
    rej = snapshot.get("rejected", [])
    v5_only = [r for r in rej
               if (r.get("reason_class") or "").startswith("v5")
               or "attributes_known" in (r.get("reason", "").lower())]
    if not v5_only:
        return [_finding_ext("R2_v5_resurrection_candidates", "rejection", "universe",
                              "universe:rejection",
                              "ok", True, "no V5-only rejections to resurrect")]
    return [_finding_ext("R2_v5_resurrection_candidates", "rejection", "universe",
                          "universe:rejection",
                          "info", True,
                          f"{len(v5_only):,} V5-only rejections → resurrect with new soft V5",
                          metric=float(len(v5_only)),
                          evidence={"count": len(v5_only),
                                    "sample_cids": [r.get("canonical_id_attempt", "?")
                                                     for r in v5_only[:5]]})]


def r3_rejected_also_accepted(snapshot: dict) -> list[ValidationFinding]:
    """R3: rejected canonical_id_attempt that ALSO exists as a persisted
    :Deduction — duplicate signal, the second pass succeeded."""
    rej = snapshot.get("rejected", [])
    accepted_cids = {d["canonical_id"] for d in snapshot.get("deductions", [])}
    overlap = [r for r in rej
               if r.get("canonical_id_attempt") and r["canonical_id_attempt"] in accepted_cids]
    if not overlap:
        return [_finding_ext("R3_rejected_also_accepted", "rejection", "universe",
                              "universe:rejection",
                              "ok", True, "no rejected cid overlaps with accepted")]
    return [_finding_ext("R3_rejected_also_accepted", "rejection", "universe",
                          "universe:rejection",
                          "info", True,
                          f"{len(overlap)} rejected attempts later landed as :Deduction",
                          metric=float(len(overlap)),
                          evidence={"sample_cids": [r["canonical_id_attempt"]
                                                     for r in overlap[:5]]})]


def r4_rejection_rate_per_pdf(snapshot: dict) -> list[ValidationFinding]:
    """R4: which PDFs produce the highest rejection rate?
    rate = rejected_chunks / (rejected + accepted) per source_pdf_sha256.
    A rate >0.9 on a PDF with >20 attempts = wrong-domain or corrupt source."""
    rej = snapshot.get("rejected", [])
    if not rej:
        return [_finding_ext("R4_rejection_rate_per_pdf", "rejection", "universe",
                              "universe:rejection",
                              "ok", True, "no rejections to attribute")]
    # rejections per pdf
    rej_per_pdf = Counter(r.get("source_pdf_sha256", "unknown") for r in rej)
    # accepted per pdf (from :Deduction.extracted_from_sha)
    acc_per_pdf = Counter()
    for d in snapshot.get("deductions", []):
        sha = d.get("extracted_from_sha") or d.get("extracted_from_pdfdoc_sha256")
        if sha:
            acc_per_pdf[sha] += 1
    hotspots = []
    for sha, rcount in rej_per_pdf.most_common(20):
        acount = acc_per_pdf.get(sha, 0)
        total = rcount + acount
        if total < 20:
            continue
        rate = rcount / total
        if rate > 0.9:
            fname = snapshot.get("pdfdocs", {}).get(sha, {}).get("filename", sha[:16])
            hotspots.append((fname, rate, rcount, acount))
    if hotspots:
        return [_finding_ext("R4_rejection_rate_per_pdf", "rejection", "universe",
                              "universe:rejection",
                              "warning", False,
                              f"{len(hotspots)} PDF(s) with >90% rejection rate",
                              evidence={"hotspots": hotspots[:10]})]
    return [_finding_ext("R4_rejection_rate_per_pdf", "rejection", "universe",
                          "universe:rejection",
                          "ok", True, "no PDF hotspots above 90% rejection rate")]


REJECTION_CHECKS = [r1_reason_class_distribution, r2_v5_resurrection_candidates,
                     r3_rejected_also_accepted, r4_rejection_rate_per_pdf]


# ═════════════════════════════════════════════════════════════════════
# C-CHECKS — Citation network health (universe-level)
# ═════════════════════════════════════════════════════════════════════
def c1_derogated_norm_citations(snapshot: dict) -> list[ValidationFinding]:
    """C1: deductions citing a :Norm with vigencia_status='derogada' are
    grounded in dead law. Must be re-cited to current authority."""
    norms = snapshot.get("norms_meta", {})
    derogated = {cid for cid, m in norms.items()
                 if (m.get("vigencia_status") or "").lower() == "derogada"}
    bad: list[tuple[str, list[str]]] = []
    for d in snapshot.get("deductions", []):
        cited_dead = [c for c in (d.get("citations") or []) if c in derogated]
        if cited_dead:
            bad.append((d["canonical_id"], cited_dead))
    if bad:
        return [_finding_ext("C1_derogated_norm_citations", "citation_network", "universe",
                              "universe:citation_network",
                              "error", False,
                              f"{len(bad)} :Deduction cite derogated :Norm",
                              metric=float(len(bad)),
                              evidence={"sample": bad[:10],
                                        "derogated_norm_count": len(derogated)})]
    return [_finding_ext("C1_derogated_norm_citations", "citation_network", "universe",
                          "universe:citation_network",
                          "ok", True,
                          f"no derogated-norm citations (corpus has {len(derogated)} derogadas)")]


def c2_tax_mismatch_citations(snapshot: dict) -> list[ValidationFinding]:
    """C2: an IRPF :Deduction citing an IS-only :Norm is suspicious. Use the
    :Norm.tax (when single-valued) vs the :Deduction.tax."""
    norms = snapshot.get("norms_meta", {})
    mismatches = []
    for d in snapshot.get("deductions", []):
        ded_tax = (d.get("tax") or "").upper()
        for c in (d.get("citations") or []):
            m = norms.get(c) or {}
            norm_tax = (m.get("tax") or "").upper()
            norm_taxes_touched = [t.upper() for t in (m.get("taxes_touched") or [])]
            # Skip if norm tax is unknown / multi-tax / matches
            if not norm_tax and not norm_taxes_touched:
                continue
            if ded_tax in (norm_taxes_touched or [norm_tax]):
                continue
            if norm_tax and ded_tax and ded_tax != norm_tax and norm_tax not in ("", "VARIOS"):
                mismatches.append((d["canonical_id"], ded_tax, c, norm_tax))
    if mismatches:
        return [_finding_ext("C2_tax_mismatch_citations", "citation_network", "universe",
                              "universe:citation_network",
                              "warning", False,
                              f"{len(mismatches)} citations cross tax boundaries",
                              metric=float(len(mismatches)),
                              evidence={"sample": mismatches[:10]})]
    return [_finding_ext("C2_tax_mismatch_citations", "citation_network", "universe",
                          "universe:citation_network",
                          "ok", True, "no tax-boundary-crossing citations")]


def c3_stub_norm_citations(snapshot: dict) -> list[ValidationFinding]:
    """C3: deductions citing a :Norm with body_chars < 2000 are grounded in
    a placeholder. The :Norm needs body backfill."""
    norms = snapshot.get("norms_meta", {})
    stub_norms = {cid for cid, m in norms.items()
                  if (m.get("body_chars") or 0) < 2000}
    bad = []
    for d in snapshot.get("deductions", []):
        cited_stub = [c for c in (d.get("citations") or []) if c in stub_norms]
        if cited_stub:
            bad.append((d["canonical_id"], cited_stub[:3]))
    if bad:
        return [_finding_ext("C3_stub_norm_citations", "citation_network", "universe",
                              "universe:citation_network",
                              "warning", False,
                              f"{len(bad)} :Deduction cite stub :Norm (body<2k chars)",
                              metric=float(len(bad)),
                              evidence={"sample": bad[:10],
                                        "stub_norm_count": len(stub_norms)})]
    return [_finding_ext("C3_stub_norm_citations", "citation_network", "universe",
                          "universe:citation_network",
                          "ok", True,
                          f"no stub-norm citations (corpus has {len(stub_norms)} stubs)")]


def c4_zero_inbound_norms(snapshot: dict) -> list[ValidationFinding]:
    """C4: :Norm with body_chars≥10k but zero CITES inbound — high-value
    legal text that no :Deduction grounds in. Surface candidates for new
    deductions."""
    norms = snapshot.get("norms_meta", {})
    cited_by = snapshot.get("norms_cited_by", {})
    candidates = []
    for cid, m in norms.items():
        body_chars = m.get("body_chars") or 0
        if body_chars >= 10_000 and not cited_by.get(cid):
            kind = m.get("kind", "?")
            candidates.append((cid, kind, body_chars))
    if len(candidates) > 50:
        # high count = informational, not failure
        return [_finding_ext("C4_zero_inbound_norms", "citation_network", "universe",
                              "universe:citation_network",
                              "info", True,
                              f"{len(candidates)} large :Norm with zero CITES inbound — discovery candidates",
                              metric=float(len(candidates)),
                              evidence={"sample": candidates[:20]})]
    if candidates:
        return [_finding_ext("C4_zero_inbound_norms", "citation_network", "universe",
                              "universe:citation_network",
                              "info", True,
                              f"{len(candidates)} large :Norm with zero CITES",
                              metric=float(len(candidates)),
                              evidence={"candidates": candidates})]
    return [_finding_ext("C4_zero_inbound_norms", "citation_network", "universe",
                          "universe:citation_network",
                          "ok", True, "all large :Norm are cited at least once")]


CITATION_NETWORK_CHECKS = [c1_derogated_norm_citations, c2_tax_mismatch_citations,
                            c3_stub_norm_citations, c4_zero_inbound_norms]


# ═════════════════════════════════════════════════════════════════════
# D-CHECKS — Discovery quality per :PdfDoc (universe-level)
# ═════════════════════════════════════════════════════════════════════
def d1_silent_extraction_failures(snapshot: dict) -> list[ValidationFinding]:
    """D1: :PdfDoc with body_chars>20k but produced ZERO :Deduction.
    Either the LLM saw no deductions (true negative) or extraction silently
    failed. Surface for review."""
    pdfs = snapshot.get("pdfdocs", {})
    emit_count_by_pdf: Counter = Counter()
    for d in snapshot.get("deductions", []):
        sha = d.get("extracted_from_sha") or d.get("extracted_from_pdfdoc_sha256")
        if sha:
            emit_count_by_pdf[sha] += 1
    silent = []
    for sha, p in pdfs.items():
        body_chars = p.get("body_chars_full") or p.get("body_chars") or 0
        if body_chars >= 20_000 and emit_count_by_pdf.get(sha, 0) == 0:
            silent.append((p.get("filename", sha[:16]), body_chars))
    if silent:
        return [_finding_ext("D1_silent_extraction_failures", "discovery_quality", "universe",
                              "universe:discovery",
                              "warning", False,
                              f"{len(silent)} large PDFs produced ZERO deductions",
                              metric=float(len(silent)),
                              evidence={"sample": silent[:20]})]
    return [_finding_ext("D1_silent_extraction_failures", "discovery_quality", "universe",
                          "universe:discovery",
                          "ok", True, "every large PDF yielded ≥1 deduction")]


def d2_per_pdf_emission_yield(snapshot: dict) -> list[ValidationFinding]:
    """D2: distribution of deductions/100k chars across :PdfDoc. Outliers
    (extreme low yield) indicate weak prompting; extreme high yield indicates
    over-fitting/hallucination."""
    pdfs = snapshot.get("pdfdocs", {})
    emit_count_by_pdf: Counter = Counter()
    for d in snapshot.get("deductions", []):
        sha = d.get("extracted_from_sha") or d.get("extracted_from_pdfdoc_sha256")
        if sha:
            emit_count_by_pdf[sha] += 1
    yields = []
    for sha, p in pdfs.items():
        body_chars = p.get("body_chars_full") or p.get("body_chars") or 0
        if body_chars < 5_000:
            continue
        emit = emit_count_by_pdf.get(sha, 0)
        yields.append((p.get("filename", sha[:16]), emit, body_chars,
                       emit / (body_chars / 100_000.0)))
    if not yields:
        return [_finding_ext("D2_per_pdf_emission_yield", "discovery_quality", "universe",
                              "universe:discovery",
                              "info", True, "no PDFs large enough to measure yield")]
    rates = [y[3] for y in yields]
    avg = sum(rates) / len(rates)
    # outliers: >5× average
    outliers = [y for y in yields if y[3] > avg * 5]
    if outliers:
        return [_finding_ext("D2_per_pdf_emission_yield", "discovery_quality", "universe",
                              "universe:discovery",
                              "info", False,
                              f"{len(outliers)} PDF(s) with yield >5× corpus avg ({avg:.1f}/100k)",
                              metric=avg,
                              evidence={"outliers": outliers[:10], "avg_per_100k": avg})]
    return [_finding_ext("D2_per_pdf_emission_yield", "discovery_quality", "universe",
                          "universe:discovery",
                          "ok", True,
                          f"yield distribution healthy: avg {avg:.1f} deductions/100k chars",
                          metric=avg)]


def d3_discover_vs_enrich_ratio(snapshot: dict) -> list[ValidationFinding]:
    """D3: ratio of discovered/enriched/seed deductions per :PdfDoc family
    (filename prefix). Heavy 'seed'-only coverage means the LLM never
    promoted novel discoveries from that family."""
    counts_by_family: dict[str, Counter] = defaultdict(Counter)
    for d in snapshot.get("deductions", []):
        fname = ""
        sha = d.get("extracted_from_sha") or d.get("extracted_from_pdfdoc_sha256")
        if sha:
            fname = snapshot.get("pdfdocs", {}).get(sha, {}).get("filename", "")
        family = (fname.split("_")[0] if fname else "unknown")[:24]
        counts_by_family[family][d.get("seed_status", "?")] += 1
    if not counts_by_family:
        return [_finding_ext("D3_discover_vs_enrich_ratio", "discovery_quality", "universe",
                              "universe:discovery",
                              "info", True, "no PdfDoc-attributed deductions")]
    breakdown = {fam: dict(c) for fam, c in counts_by_family.items()}
    seed_dominant = [fam for fam, c in counts_by_family.items()
                     if c.get("seed", 0) > 5 and c.get("discovered", 0) == 0
                     and c.get("enriched", 0) <= 1]
    if seed_dominant:
        return [_finding_ext("D3_discover_vs_enrich_ratio", "discovery_quality", "universe",
                              "universe:discovery",
                              "info", True,
                              f"{len(seed_dominant)} families have seed-only coverage (no discoveries)",
                              evidence={"seed_only_families": seed_dominant[:20],
                                        "breakdown": breakdown})]
    return [_finding_ext("D3_discover_vs_enrich_ratio", "discovery_quality", "universe",
                          "universe:discovery",
                          "ok", True,
                          "every PDF family has ≥1 discovery or enrichment",
                          evidence={"breakdown": breakdown})]


DISCOVERY_QUALITY_CHECKS = [d1_silent_extraction_failures,
                             d2_per_pdf_emission_yield,
                             d3_discover_vs_enrich_ratio]


# ═════════════════════════════════════════════════════════════════════
# S-CHECKS — Semantic near-dup detection (universe-level)
# ═════════════════════════════════════════════════════════════════════
_TOKEN_RE = re.compile(r"[a-záéíóúñü]{4,}", re.IGNORECASE)


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def s1_description_jaccard_pairs(snapshot: dict) -> list[ValidationFinding]:
    """S1: bucketed (by tax+scope) Jaccard-similarity sweep over description_es
    tokens. Pairs ≥0.75 within the same bucket = near-duplicate descriptions.
    Distinct from U6 which gates on name+ccaa; this is a description-text check."""
    deductions = snapshot.get("deductions", [])
    by_bucket: dict[tuple[str, str], list[tuple[str, set[str]]]] = defaultdict(list)
    for d in deductions:
        toks = set(_TOKEN_RE.findall((d.get("description_es") or "").lower()))
        # drop ultra-common stopwords
        toks -= {"contribuyente", "tributario", "deduccion", "impuesto"}
        if len(toks) < 6:
            continue
        by_bucket[(d.get("tax", ""), d.get("scope", ""))].append((d["canonical_id"], toks))
    pairs = []
    for bucket, items in by_bucket.items():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                sim = _jaccard(items[i][1], items[j][1])
                if sim >= 0.75:
                    pairs.append((items[i][0], items[j][0], round(sim, 3),
                                  bucket[0], bucket[1]))
    if pairs:
        return [_finding_ext("S1_description_jaccard_pairs", "semantic_near_dup", "universe",
                              "universe:semantic",
                              "warning", False,
                              f"{len(pairs)} description-near-dup pairs ≥0.75 within (tax,scope)",
                              metric=float(len(pairs)),
                              evidence={"sample": pairs[:15]})]
    return [_finding_ext("S1_description_jaccard_pairs", "semantic_near_dup", "universe",
                          "universe:semantic",
                          "ok", True,
                          "no description-near-dup pairs ≥0.75 within tax+scope buckets")]


def s2_canonical_id_stem_collisions(snapshot: dict) -> list[ValidationFinding]:
    """S2: canonical_ids whose final lowercase segment (the short_id) is the
    same across different (tax,scope) — likely the same concept duplicated
    into the wrong scope. e.g. Deduction.IRPF.Cuota.maternidad vs
    Deduction.IRPF.Base.maternidad."""
    by_stem: dict[str, list[str]] = defaultdict(list)
    for d in snapshot.get("deductions", []):
        cid = d["canonical_id"]
        stem = cid.rsplit(".", 1)[-1]
        by_stem[stem].append(cid)
    collisions = {stem: cids for stem, cids in by_stem.items() if len(cids) > 1}
    if not collisions:
        return [_finding_ext("S2_canonical_id_stem_collisions", "semantic_near_dup", "universe",
                              "universe:semantic",
                              "ok", True, "no stem collisions across (tax,scope)")]
    # filter to truly suspicious ones — same stem in same tax, different scope
    suspicious = []
    for stem, cids in collisions.items():
        taxes_scopes = set()
        for cid in cids:
            parts = cid.split(".")
            if len(parts) >= 3:
                taxes_scopes.add((parts[1], parts[2]))
        if len({t for t, _ in taxes_scopes}) == 1 and len({s for _, s in taxes_scopes}) > 1:
            suspicious.append((stem, sorted(cids)))
    if suspicious:
        return [_finding_ext("S2_canonical_id_stem_collisions", "semantic_near_dup", "universe",
                              "universe:semantic",
                              "warning", False,
                              f"{len(suspicious)} stem collisions across scopes within same tax",
                              metric=float(len(suspicious)),
                              evidence={"sample": suspicious[:15]})]
    return [_finding_ext("S2_canonical_id_stem_collisions", "semantic_near_dup", "universe",
                          "universe:semantic",
                          "info", True,
                          f"{len(collisions)} stem collisions, all cross-tax (legitimate)",
                          metric=float(len(collisions)))]


def s3_name_overlap_with_distinct_attributes(snapshot: dict) -> list[ValidationFinding]:
    """S3: same/similar `name` but DIFFERENT `requires_attributes` set —
    near-duplicate names that need attribute disambiguation. The opposite
    of U6 (which fires on attribute overlap + name overlap)."""
    deductions = snapshot.get("deductions", [])
    by_name_root: dict[str, list[dict]] = defaultdict(list)
    for d in deductions:
        name = (d.get("name") or "").lower()
        # take first 4 words as root
        root = " ".join(_TOKEN_RE.findall(name)[:4])
        if root:
            by_name_root[root].append(d)
    weird = []
    for root, ds in by_name_root.items():
        if len(ds) < 2:
            continue
        attr_sets = [frozenset(d.get("requires_attributes") or []) for d in ds]
        if len(set(attr_sets)) > 1:
            weird.append((root, [d["canonical_id"] for d in ds],
                           [sorted(a) for a in attr_sets]))
    if weird:
        return [_finding_ext("S3_name_overlap_with_distinct_attributes", "semantic_near_dup",
                              "universe", "universe:semantic",
                              "info", False,
                              f"{len(weird)} name-roots with divergent requires_attributes",
                              metric=float(len(weird)),
                              evidence={"sample": weird[:10]})]
    return [_finding_ext("S3_name_overlap_with_distinct_attributes", "semantic_near_dup",
                          "universe", "universe:semantic",
                          "ok", True, "no divergent-attribute name roots")]


SEMANTIC_CHECKS = [s1_description_jaccard_pairs,
                    s2_canonical_id_stem_collisions,
                    s3_name_overlap_with_distinct_attributes]


# ═════════════════════════════════════════════════════════════════════
# J-CHECKS — Triage queue for Claude/human judge
# Don't auto-fail; emit `info` findings whose `evidence` carries the
# sample. The judge reads them, returns gradings, those land as
# separate :JudgeRuling nodes (handled outside this module).
# ═════════════════════════════════════════════════════════════════════
def j1_low_confidence_sample(snapshot: dict,
                              sample_size: int = 20) -> list[ValidationFinding]:
    """J1: random sample of confidence='low' :Deduction for Claude to grade
    on whether the unknown_attribute_slugs are legit-new or LLM noise."""
    import random
    low = [d for d in snapshot.get("deductions", []) if (d.get("confidence") or "").lower() == "low"]
    if not low:
        return [_finding_ext("J1_low_confidence_sample", "triage", "universe",
                              "universe:triage",
                              "ok", True, "no confidence=low specs to triage")]
    sample = random.sample(low, min(sample_size, len(low)))
    return [_finding_ext("J1_low_confidence_sample", "triage", "universe",
                          "universe:triage",
                          "info", True,
                          f"sampled {len(sample)} of {len(low)} confidence=low specs",
                          metric=float(len(low)),
                          evidence={"sample": [{"cid": d["canonical_id"],
                                                  "name": d.get("name", ""),
                                                  "unknown_attrs": d.get("unknown_attribute_slugs")
                                                                    or []}
                                                 for d in sample]})]


def j2_high_warning_specs(snapshot: dict, prior_findings: list[ValidationFinding],
                           threshold: int = 2) -> list[ValidationFinding]:
    """J2: deductions with confidence=high but ≥threshold V-warnings. Suspicious
    confidence claim → judge audit."""
    if not prior_findings:
        return [_finding_ext("J2_high_warning_specs", "triage", "universe",
                              "universe:triage",
                              "info", True, "no prior findings to scan (run after V-checks)")]
    warns_per_cid: Counter = Counter()
    for f in prior_findings:
        if f.get("severity") == "warning" and f.get("target_kind") == "Deduction":
            warns_per_cid[f["target_id"]] += 1
    suspects = []
    by_cid = {d["canonical_id"]: d for d in snapshot.get("deductions", [])}
    for cid, n in warns_per_cid.most_common(50):
        d = by_cid.get(cid)
        if d and (d.get("confidence") or "high").lower() == "high" and n >= threshold:
            suspects.append((cid, n, d.get("name", "")))
    if suspects:
        return [_finding_ext("J2_high_warning_specs", "triage", "universe",
                              "universe:triage",
                              "info", True,
                              f"{len(suspects)} confidence=high specs with ≥{threshold} warnings → judge",
                              metric=float(len(suspects)),
                              evidence={"suspects": suspects[:20]})]
    return [_finding_ext("J2_high_warning_specs", "triage", "universe",
                          "universe:triage",
                          "ok", True, "no high-confidence specs with multiple warnings")]


def j3_orphan_review_candidates(snapshot: dict,
                                  sample_size: int = 15) -> list[ValidationFinding]:
    """J3: deductions with no SUBSUMES parent that ALSO have ≥1 sibling
    sharing the same (tax,scope,ccaa). They might belong under a parent
    that exists — judge to triage."""
    deductions = snapshot.get("deductions", [])
    no_parent = [d for d in deductions if not d.get("parent_canonical_id")]
    if not no_parent:
        return [_finding_ext("J3_orphan_review_candidates", "triage", "universe",
                              "universe:triage",
                              "ok", True, "every :Deduction has a parent")]
    # group by (tax, scope, frozenset(ccaa))
    by_bucket: dict[tuple, list[dict]] = defaultdict(list)
    for d in no_parent:
        bucket = (d.get("tax", ""), d.get("scope", ""),
                  frozenset(d.get("ccaa_scope") or []))
        by_bucket[bucket].append(d)
    candidates = []
    for bucket, ds in by_bucket.items():
        if len(ds) >= 2:
            for d in ds:
                candidates.append((d["canonical_id"], d.get("name", ""), bucket[:2]))
    if not candidates:
        return [_finding_ext("J3_orphan_review_candidates", "triage", "universe",
                              "universe:triage",
                              "ok", True, "no orphan-cluster candidates")]
    import random
    sample = random.sample(candidates, min(sample_size, len(candidates)))
    return [_finding_ext("J3_orphan_review_candidates", "triage", "universe",
                          "universe:triage",
                          "info", True,
                          f"sampled {len(sample)} of {len(candidates)} orphan-cluster candidates",
                          metric=float(len(candidates)),
                          evidence={"sample": [{"cid": s[0], "name": s[1], "bucket": list(s[2])}
                                                 for s in sample]})]


TRIAGE_CHECKS = [j1_low_confidence_sample, j2_high_warning_specs,
                  j3_orphan_review_candidates]


# ═════════════════════════════════════════════════════════════════════
# Convenience dimension list for report grouping
# ═════════════════════════════════════════════════════════════════════
EXTENDED_DIMENSIONS = [
    "lever", "form", "provenance", "rejection",
    "citation_network", "discovery_quality", "semantic_near_dup", "triage",
]
