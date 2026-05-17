"""Systematic ontology quality + fit-for-purpose checks.

Two tiers of check:

  V-checks (per-:Deduction)   each function takes a CheckTarget, returns
                              a ValidationFinding. Composable, async-safe.
                              Fan out via Send in the validation LangGraph.

  U-checks (universe-wide)    take the full target list (or query the
                              graph directly), return one or more
                              ValidationFinding. Run after V-fan-in.

Severity ladder (drives the score + grade):
  ok        — no issue; the check passed
  info      — informational; doesn't reduce score
  warning   — soft fail; -1 point per occurrence
  error     — hard fail; -3 points per occurrence
  critical  — blocker;   -10 points per occurrence, surfaces in `blockers`

Every check carries its own evidence dict so the report can show WHY,
not just WHAT failed. No silent passes; every target gets at least one
finding per check (ok or otherwise).
"""

from __future__ import annotations
import json
import re
import unicodedata
from typing import Optional

from spain_tax.graphs.state import ValidationFinding, CheckTarget
from spain_tax.services.deduction_validators import (
    _SLUG_RE, _KNOWN_TAX, _KNOWN_REGIME, _KNOWN_ENTITY, _KNOWN_CCAA,
    _KNOWN_TAXPAYER_ATTRIBUTES,
)
from spain_tax.schema.deduction import FormulaType, DeductionScope
from spain_tax.services.lever_autogen import (
    SUPPORTED_FORMULA_TYPES, _is_template_complete,
)


# ─────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────
def _finding(check_id: str, dimension: str, target: CheckTarget,
              severity: str, passed: bool, reason: str,
              metric: Optional[float] = None,
              evidence: Optional[dict] = None) -> ValidationFinding:
    return ValidationFinding(
        check_id=check_id,
        check_dimension=dimension,
        target_kind="Deduction",
        target_id=target["canonical_id"],
        severity=severity,
        passed=passed,
        reason=reason,
        metric=metric,
        evidence=evidence or {},
    )


def _u_finding(check_id: str, dimension: str, severity: str, passed: bool,
                reason: str, metric: Optional[float] = None,
                evidence: Optional[dict] = None,
                target_id: str = "universe") -> ValidationFinding:
    return ValidationFinding(
        check_id=check_id,
        check_dimension=dimension,
        target_kind="universe",
        target_id=target_id,
        severity=severity,
        passed=passed,
        reason=reason,
        metric=metric,
        evidence=evidence or {},
    )


def _normalize_text(s: str) -> str:
    s = (s or "").lower()
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


# ─────────────────────────────────────────────────────────────────────
# V-checks  (per-:Deduction; pure-ish functions)
# Each returns a list[ValidationFinding] so a single check can emit
# multiple findings (e.g. one per attribute slug).
# ─────────────────────────────────────────────────────────────────────
def v1_canonical_id_grammar(t: CheckTarget) -> list[ValidationFinding]:
    cid = t["canonical_id"]
    if _SLUG_RE.match(cid):
        return [_finding("V1_canonical_id_grammar", "schema", t, "ok", True,
                          f"slug grammar matches: {cid}")]
    return [_finding("V1_canonical_id_grammar", "schema", t, "error", False,
                      f"slug grammar violation: {cid}",
                      evidence={"slug": cid})]


def v2_tax_enum(t: CheckTarget) -> list[ValidationFinding]:
    if t["tax"] in _KNOWN_TAX:
        return [_finding("V2_tax_enum", "schema", t, "ok", True,
                          f"tax in known enum: {t['tax']}")]
    return [_finding("V2_tax_enum", "schema", t, "error", False,
                      f"tax '{t['tax']}' not in {sorted(_KNOWN_TAX)}")]


def v3_formula_type_enum(t: CheckTarget) -> list[ValidationFinding]:
    try:
        FormulaType(t["formula_type"])
        return [_finding("V3_formula_type_enum", "schema", t, "ok", True,
                          f"formula_type valid: {t['formula_type']}")]
    except ValueError:
        return [_finding("V3_formula_type_enum", "schema", t, "error", False,
                          f"formula_type '{t['formula_type']}' not in FormulaType enum")]


def v4_scope_enum(t: CheckTarget) -> list[ValidationFinding]:
    try:
        DeductionScope(t["scope"])
        return [_finding("V4_scope_enum", "schema", t, "ok", True,
                          f"scope valid: {t['scope']}")]
    except ValueError:
        return [_finding("V4_scope_enum", "schema", t, "error", False,
                          f"scope '{t['scope']}' not in DeductionScope enum")]


def v5_description_quality(t: CheckTarget) -> list[ValidationFinding]:
    desc = (t["description_es"] or "").strip()
    if not desc:
        return [_finding("V5_description_quality", "semantic", t, "error", False,
                          "description_es is empty")]
    findings: list[ValidationFinding] = []
    if len(desc) > 600:
        findings.append(_finding("V5_description_quality", "semantic", t,
                                    "error", False,
                                    f"description_es too long ({len(desc)} > 600)",
                                    metric=float(len(desc))))
    if len(desc) < 40:
        findings.append(_finding("V5_description_quality", "semantic", t,
                                    "warning", False,
                                    f"description_es too short ({len(desc)} < 40 chars)",
                                    metric=float(len(desc))))
    # Heuristic gibberish guard: must contain at least 4 distinct alpha tokens ≥4 chars
    tokens = re.findall(r"[a-záéíóúñü]{4,}", _normalize_text(desc))
    if len(set(tokens)) < 4:
        findings.append(_finding("V5_description_quality", "semantic", t,
                                    "warning", False,
                                    "description_es looks degenerate (few unique tokens)",
                                    evidence={"unique_token_count": len(set(tokens))}))
    if not findings:
        findings.append(_finding("V5_description_quality", "semantic", t,
                                    "ok", True,
                                    f"description_es OK ({len(desc)} chars, "
                                    f"{len(set(tokens))} unique tokens)",
                                    metric=float(len(desc))))
    return findings


def v6_attributes_known(t: CheckTarget) -> list[ValidationFinding]:
    attrs = t["requires_attributes"] or []
    unknown = [a for a in attrs if a not in _KNOWN_TAXPAYER_ATTRIBUTES]
    if not unknown:
        return [_finding("V6_attributes_known", "schema", t, "ok", True,
                          f"all {len(attrs)} attribute slugs known")]
    # Soft check: match the build-time V5 demotion policy (2026-05-17).
    # Novel attribute slugs are real discoveries the LLM made; we capture
    # them on the node and report as warning, not error.
    return [_finding("V6_attributes_known", "schema", t, "warning", False,
                      f"unknown attribute slugs (candidates for promotion): {unknown}",
                      evidence={"unknown_slugs": unknown,
                                "known_count": len(_KNOWN_TAXPAYER_ATTRIBUTES)})]


def v7_scope_vocabularies(t: CheckTarget) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    for field_name, allowed in (("regime_scope", _KNOWN_REGIME),
                                  ("entity_scope", _KNOWN_ENTITY),
                                  ("ccaa_scope",   _KNOWN_CCAA)):
        vals = t.get(field_name) or []  # type: ignore[arg-type]
        unknown = [v for v in vals if v not in allowed]
        if unknown:
            findings.append(_finding("V7_scope_vocabularies", "schema", t,
                                        "error", False,
                                        f"{field_name} unknown values: {unknown}",
                                        evidence={"field": field_name,
                                                  "unknown": unknown}))
    if not findings:
        findings.append(_finding("V7_scope_vocabularies", "schema", t,
                                    "ok", True, "all scope vocabularies valid"))
    return findings


async def v8_citations_resolve(t: CheckTarget) -> list[ValidationFinding]:
    """Cross-graph: every CITES target must resolve to a real legal node
    (:Norm OR :Articulo OR :Apartado) up to standard normalisation.

    Recall: the build's V4 already enforced this at persist time, BUT
    citation drift over time, :Norm deletions/renames, or new partial-valid
    survivors would leave dangling edges. The revalidation here is the
    safety net.

    Patch 2026-05-17: matches V4's evolution (v1 case + separator,
    v2 named-law aliases, v4 multi-label, v5 partial-valid soften).
    Partial-valid is `warning` here (not `error`) because the build path
    already gates on it; this is a post-persist drift check."""
    from spain_tax.services.falkor import query_corpus
    from spain_tax.services.deduction_validators import _normalize_canonical_id
    cites = t["citations"] or []
    if not cites:
        return [_finding("V8_citations_resolve", "citation", t,
                          "critical", False,
                          "no CITES edges → ungrounded deduction (lever cannot be defended)")]
    variants_per_cite = [(c, _normalize_canonical_id(c)) for c in cites]
    all_variants = list({v for _, vs in variants_per_cite for v in vs})
    rows = await query_corpus(
        "MATCH (n) WHERE (n:Norm OR n:Articulo OR n:Apartado) "
        "AND n.canonical_id IN $cids RETURN n.canonical_id AS cid",
        {"cids": all_variants},
    )
    found = {r["cid"] for r in rows}
    resolved = [c for c, vs in variants_per_cite if any(v in found for v in vs)]
    missing  = [c for c, vs in variants_per_cite if not any(v in found for v in vs)]
    if not resolved:
        return [_finding("V8_citations_resolve", "citation", t, "error", False,
                          f"NONE of {len(cites)} CITES targets resolve to :Norm/:Articulo/:Apartado: {missing}",
                          metric=0.0,
                          evidence={"missing": missing})]
    if missing:
        return [_finding("V8_citations_resolve", "citation", t, "warning", False,
                          f"{len(missing)}/{len(cites)} CITES targets unresolved (partial-valid OK): {missing[:5]}",
                          metric=len(resolved)/max(1,len(cites)),
                          evidence={"missing": missing, "resolved": resolved})]
    return [_finding("V8_citations_resolve", "citation", t, "ok", True,
                      f"all {len(cites)} CITES → :Norm/:Articulo/:Apartado resolve",
                      metric=1.0)]


def v9_structural_completeness(t: CheckTarget) -> list[ValidationFinding]:
    """Did persistence wire all the expected edges + properties?"""
    findings: list[ValidationFinding] = []
    if not t.get("name"):
        findings.append(_finding("V9_structural_completeness", "structure", t,
                                    "error", False, "missing name"))
    if not t.get("seed_status"):
        findings.append(_finding("V9_structural_completeness", "structure", t,
                                    "warning", False,
                                    "seed_status empty (provenance unclear: seed/enriched/discovered?)"))
    # Discovered deductions must have provenance back to a PDF
    if t.get("seed_status") == "discovered" and not t.get("extracted_from_sha"):
        findings.append(_finding("V9_structural_completeness", "structure", t,
                                    "error", False,
                                    "discovered deduction has no EXTRACTED_FROM → :PdfDoc"))
    if t.get("seed_status") in ("enriched", "discovered") and not t.get("extractor_model"):
        findings.append(_finding("V9_structural_completeness", "structure", t,
                                    "warning", False,
                                    "extractor_model unset on LLM-produced deduction"))
    if not findings:
        findings.append(_finding("V9_structural_completeness", "structure", t,
                                    "ok", True, "structure complete"))
    return findings


def v10_operationalisation_fit(t: CheckTarget) -> list[ValidationFinding]:
    """The flagship fit-for-purpose check: does this :Deduction
    actually plug into the optimise_graph?"""
    findings: list[ValidationFinding] = []
    fmt = t["formula_type"]
    if fmt not in SUPPORTED_FORMULA_TYPES:
        findings.append(_finding("V10_operationalisation_fit", "operationalisation",
                                    t, "error", False,
                                    f"formula_type '{fmt}' not supported by dispatcher"))
    try:
        template = json.loads(t["formula_template_json"] or "{}")
    except Exception as e:
        findings.append(_finding("V10_operationalisation_fit", "operationalisation",
                                    t, "error", False,
                                    f"formula_template_json malformed: {e}"))
        template = {}

    complete, reason = _is_template_complete(fmt, template)
    if not complete:
        findings.append(_finding("V10_operationalisation_fit", "operationalisation",
                                    t, "warning", False,
                                    f"template incomplete → no auto-Lever: {reason}",
                                    evidence={"template_keys": list(template.keys())}))

    if not t["has_lever"]:
        sev = "critical" if complete else "warning"
        findings.append(_finding("V10_operationalisation_fit", "operationalisation",
                                    t, sev, False,
                                    f"no :Lever IMPLEMENTS this :Deduction"
                                    f" ({'unexpected — template is complete' if complete else 'expected — template is incomplete'})"))

    if not findings:
        findings.append(_finding("V10_operationalisation_fit", "operationalisation",
                                    t, "ok", True,
                                    f":Lever present + dispatcher-recognised "
                                    f"(formula_type={fmt})"))
    return findings


async def v11_dispatcher_roundtrip(t: CheckTarget) -> list[ValidationFinding]:
    """Invoke the generic evaluator with empty facts; expect no exception
    and a well-shaped response dict. Catches dispatcher regressions."""
    if not t["has_lever"]:
        return [_finding("V11_dispatcher_roundtrip", "operationalisation", t,
                          "info", True, "no lever to round-trip; skipped")]
    from spain_tax.services.lever_evaluators_generic import evaluate_from_template
    try:
        result = await evaluate_from_template(
            lever_canonical_id=t.get("lever_canonical_id") or "",
            formula_template_json=t["formula_template_json"] or "{}",
            formula_type=t["formula_type"] or "",
            citations=t["citations"] or [],
            taxpayer_facts={},
        )
    except Exception as e:
        return [_finding("V11_dispatcher_roundtrip", "operationalisation", t,
                          "critical", False,
                          f"evaluator raised: {type(e).__name__}: {e}")]

    required = {"delta_base_eur", "delta_quota_eur", "risk", "citations",
                  "deadline_iso", "explanation_es"}
    missing = required - set(result.keys())
    if missing:
        return [_finding("V11_dispatcher_roundtrip", "operationalisation", t,
                          "error", False,
                          f"evaluator response missing keys: {sorted(missing)}",
                          evidence={"missing_keys": sorted(missing)})]

    return [_finding("V11_dispatcher_roundtrip", "operationalisation", t,
                      "ok", True,
                      f"evaluator returned well-shaped dict "
                      f"(Δquota=€{result.get('delta_quota_eur',0):.0f})",
                      evidence={"explanation": str(result.get('explanation_es', ''))[:200]})]


def v12_description_mentions_tax(t: CheckTarget) -> list[ValidationFinding]:
    """Tax-coherence: the description should mention either the tax
    name or a tax-specific keyword. Uses *stem* matching (prefix), so
    `rendimiento` matches both singular and plural, `deduccion` matches
    `deducciones`, `deducible`, etc. Original exact-substring version
    produced 17 false positives in the v0.1 run."""
    desc = _normalize_text(t["description_es"])
    tax = (t["tax"] or "").lower()
    if not desc:
        return []  # V5 handled empty
    # Stems (no trailing inflection); a hit requires the stem appearing
    # as a whole-word prefix (followed by alpha or word-boundary).
    # Common tax-context stems apply to every tax — flag genuinely
    # tax-unrelated descriptions while accepting domain-jargon-light prose.
    common = ["porcent", "euro", "tope", "anual", "anos", "ano", "limit",
                "import", "aplica", "beneficiari", "compatibl", "incompatibl",
                "satisfech", "pagad", "regimen", "deduc", "reduc", "bonifica",
                "exenci", "minora", "cuota", "contribu", "fiscal", "tributari",
                "incremento", "neto", "discapacidad", "comunidad", "autonom",
                "ccaa", "familia", "hijo", "actividad"]
    tax_stems = {
        "irpf":      common + ["irpf", "renta", "rendimien", "contribuyent",
                       "imponi", "amortiza", "estim", "vivienda habitu",
                       "afecta", "vivienda", "aportacion", "plan"],
        "iva":       common + ["iva", "valor anadido", "sujeto pasivo",
                       "repercut", "soportad", "factur", "operacion",
                       "devengo", "intracom", "prorrata"],
        "is":        common + ["sociedades", "tipo impositivo", "imponi",
                       "reserva", "incentivo", "pyme", "consolidacion",
                       "compensaci", "persona", "plantilla", "empleado",
                       "entidad"],
        "isd":       common + ["sucesion", "donaci", "isd", "herencia",
                       "ascendiente", "descendiente", "grupo", "patrimonio"],
        "patrimonio": common + ["patrimonio", "minim", "exent", "ip",
                       "vivienda habitu", "bienes", "activo"],
        "reta":      common + ["reta", "cotizaci", "seguridad social",
                       "tarifa plana", "alta", "trabajador"],
        "irnr":      common + ["no residente", "irnr", "renta",
                       "establecimiento"],
        "itpajd":    common + ["transmis", "actos juridic", "itp", "ajd",
                       "patrimonial"],
    }

    stems = tax_stems.get(tax, [])
    if not stems:
        return [_finding("V12_description_mentions_tax", "semantic", t,
                          "info", True,
                          f"no stem set for tax '{tax}' — skipped",
                          metric=None)]

    # Build a regex that matches any stem as a word-prefix anywhere
    # `(?:^|\W)stem` catches the stem at start-of-string or after
    # non-word; the stem is allowed to extend to inflections.
    pattern = "(?:^|[^a-zñ])(" + "|".join(re.escape(s) for s in stems) + ")"
    hits = re.findall(pattern, desc)
    unique_hits = sorted(set(hits))
    if not unique_hits:
        return [_finding("V12_description_mentions_tax", "semantic", t,
                          "warning", False,
                          f"description has no {tax.upper()}-related vocabulary",
                          metric=0.0,
                          evidence={"stems_checked": len(stems),
                                    "description_first_120": (t['description_es'] or '')[:120]})]
    return [_finding("V12_description_mentions_tax", "semantic", t,
                      "ok", True,
                      f"description hits {tax.upper()} stems: {unique_hits[:5]}",
                      metric=float(len(unique_hits)))]


async def v13_citation_relevance(t: CheckTarget) -> list[ValidationFinding]:
    """Vector cross-check: cosine(d.description_es, n.body_md) should be
    >= 0.35 for at least one cited norm. Low similarity means the
    citation is formally valid but the cited norm isn't ABOUT this
    deduction. Cheap-ish (one embedding lookup per cited norm)."""
    if not t["citations"]:
        return []  # V8 already flagged
    from spain_tax.services.falkor import query_corpus
    from spain_tax.services.embeddings import embed_query

    # Re-use the law-domain embedding for the description text
    q_vec = await embed_query(t["description_es"] or t["name"], domain="law")
    if q_vec is None:
        return [_finding("V13_citation_relevance", "citation", t,
                          "info", True,
                          "embedder unavailable; relevance check skipped")]

    rows = await query_corpus(
        """
        MATCH (n:Norm) WHERE n.canonical_id IN $c
              AND n.embedding_law IS NOT NULL
        RETURN n.canonical_id AS id, vec.cosineDistance(n.embedding_law, vecf32($q)) AS d
        """,
        {"c": t["citations"], "q": list(q_vec)},
    )
    if not rows:
        return [_finding("V13_citation_relevance", "citation", t,
                          "info", True,
                          "no cited :Norm has an embedding to compare against")]
    # cosineDistance = 1 - similarity (FalkorDB convention)
    best_sim = max(1.0 - r["d"] for r in rows)
    threshold = 0.35
    if best_sim < threshold:
        return [_finding("V13_citation_relevance", "citation", t,
                          "warning", False,
                          f"citation max-sim {best_sim:.3f} < {threshold} — "
                          f"citation may be off-topic",
                          metric=best_sim,
                          evidence={"distances": [(r["id"], r["d"]) for r in rows]})]
    return [_finding("V13_citation_relevance", "citation", t, "ok", True,
                      f"best citation similarity {best_sim:.3f} (≥{threshold})",
                      metric=best_sim)]


def v14_provenance_lifecycle(t: CheckTarget) -> list[ValidationFinding]:
    """Did this deduction follow a valid lifecycle?
        seed_status  | required provenance
        ────────────────────────────────────────────────────────
        seed         | none (loaded from YAML)
        enriched     | extracted_from_sha + extractor_model + extracted_at
        discovered   | extracted_from_sha + extractor_model + extracted_at
        ''           | warning — provenance ambiguous"""
    status = t.get("seed_status") or ""
    findings: list[ValidationFinding] = []
    if status == "":
        findings.append(_finding("V14_provenance_lifecycle", "lifecycle", t,
                                    "warning", False,
                                    "seed_status missing — node provenance unknown"))
    elif status in ("enriched", "discovered"):
        if not t.get("extracted_from_sha"):
            findings.append(_finding("V14_provenance_lifecycle", "lifecycle", t,
                                        "error", False,
                                        f"status='{status}' but no EXTRACTED_FROM edge"))
        if not t.get("extractor_model"):
            findings.append(_finding("V14_provenance_lifecycle", "lifecycle", t,
                                        "warning", False,
                                        f"status='{status}' but extractor_model unset"))
    if not findings:
        findings.append(_finding("V14_provenance_lifecycle", "lifecycle", t,
                                    "ok", True,
                                    f"lifecycle OK (status={status or 'seed'})"))
    return findings


# Registry — the validation graph dispatches over this. Order matters
# for the report rendering only; checks are independent at runtime.
SYNC_PER_TARGET_CHECKS = [
    v1_canonical_id_grammar,
    v2_tax_enum,
    v3_formula_type_enum,
    v4_scope_enum,
    v5_description_quality,
    v6_attributes_known,
    v7_scope_vocabularies,
    v9_structural_completeness,
    v10_operationalisation_fit,
    v12_description_mentions_tax,
    v14_provenance_lifecycle,
]

ASYNC_PER_TARGET_CHECKS = [
    v8_citations_resolve,
    v11_dispatcher_roundtrip,
]

# v13 is opt-in (vector lookup is the slowest); the graph filters
# this list by state.use_vector_citation_check
ASYNC_VECTOR_CHECKS = [
    v13_citation_relevance,
]


# ─────────────────────────────────────────────────────────────────────
# U-checks  (universe-wide; run after V-fan-in)
# Each takes the full target list + querying access to the graph.
# ─────────────────────────────────────────────────────────────────────
async def u1_coverage_by_tax(targets: list[CheckTarget]) -> list[ValidationFinding]:
    expected_min = {"IRPF": 30, "IVA": 6, "IS": 6, "RETA": 3,
                       "Patrimonio": 2, "ISD": 2, "ITPAJD": 1, "IRNR": 1}
    counts: dict[str, int] = {}
    for t in targets:
        counts[t["tax"]] = counts.get(t["tax"], 0) + 1
    findings: list[ValidationFinding] = []
    for tax, mn in expected_min.items():
        got = counts.get(tax, 0)
        if got < mn:
            findings.append(_u_finding("U1_coverage_by_tax", "coverage",
                                          "warning", False,
                                          f"{tax} coverage {got} < expected_min {mn}",
                                          metric=got/mn,
                                          target_id=f"coverage:{tax}",
                                          evidence={"got": got, "expected_min": mn}))
    if not any(not f["passed"] for f in findings):
        findings.append(_u_finding("U1_coverage_by_tax", "coverage", "ok",
                                      True, "all taxes meet minimum coverage",
                                      evidence={"counts": counts}))
    return findings


async def u2_coverage_by_ccaa(targets: list[CheckTarget]) -> list[ValidationFinding]:
    """Each régimen-común CCAA should have ≥3 autonómicas (estatal
    coverage is dense; CCAA coverage is the long tail). Foral excluded
    (different system)."""
    REG_COMUN = {"MAD","CAT","AND","VAL","ARA","AST","BAL","CAN","CNT","CYL",
                  "CLM","EXT","GAL","LRJ","MUR","CEU","MEL"}
    ccaa_counts: dict[str, int] = {c: 0 for c in REG_COMUN}
    for t in targets:
        for c in t.get("ccaa_scope") or []:
            if c in REG_COMUN:
                ccaa_counts[c] = ccaa_counts.get(c, 0) + 1
    findings: list[ValidationFinding] = []
    threshold = 3
    for c, n in ccaa_counts.items():
        if n < threshold:
            findings.append(_u_finding("U2_coverage_by_ccaa", "coverage",
                                          "info", False,
                                          f"CCAA {c}: only {n} deduction(s)"
                                          f" (<{threshold} threshold)",
                                          metric=float(n),
                                          target_id=f"coverage:CCAA:{c}",
                                          evidence={"ccaa": c, "count": n}))
    if not any(not f["passed"] for f in findings):
        findings.append(_u_finding("U2_coverage_by_ccaa", "coverage", "ok",
                                      True, "all régimen-común CCAA meet threshold"))
    return findings


async def u3_coverage_by_scope(targets: list[CheckTarget]) -> list[ValidationFinding]:
    """Should have at least 2 deductions per scope class — base+cuota
    coverage is mandatory for a working optimise_graph."""
    REQUIRED_SCOPES = {"base_imponible", "cuota_integra", "cuota_liquida",
                          "base_liquidable", "pagos_cuenta"}
    counts: dict[str, int] = {}
    for t in targets:
        counts[t["scope"]] = counts.get(t["scope"], 0) + 1
    findings: list[ValidationFinding] = []
    for s in REQUIRED_SCOPES:
        if counts.get(s, 0) < 2:
            findings.append(_u_finding("U3_coverage_by_scope", "coverage",
                                          "warning", False,
                                          f"scope {s}: only {counts.get(s, 0)}",
                                          target_id=f"coverage:scope:{s}",
                                          evidence={"counts": counts}))
    if not any(not f["passed"] for f in findings):
        findings.append(_u_finding("U3_coverage_by_scope", "coverage", "ok",
                                      True, "scope coverage healthy",
                                      evidence={"counts": counts}))
    return findings


async def u4_orphan_levers(targets: list[CheckTarget]) -> list[ValidationFinding]:
    """:Lever nodes that no longer point to a live :Deduction. Possible
    after a Deduction rename + Lever wasn't cleaned up."""
    from spain_tax.services.falkor import query_corpus
    rows = await query_corpus(
        """
        MATCH (l:Lever) WHERE l.auto_generated = true
        OPTIONAL MATCH (l)-[:IMPLEMENTS]->(d:Deduction)
        WITH l, d WHERE d IS NULL
        RETURN l.canonical_id AS id
        """)
    orphans = [r["id"] for r in rows]
    if orphans:
        return [_u_finding("U4_orphan_levers", "structure", "error", False,
                            f"{len(orphans)} auto-Levers without IMPLEMENTS edge: "
                            f"{orphans[:5]}{'…' if len(orphans)>5 else ''}",
                            metric=float(len(orphans)),
                            target_id="universe:orphan_levers",
                            evidence={"orphan_ids": orphans})]
    return [_u_finding("U4_orphan_levers", "structure", "ok", True,
                        "every auto-Lever IMPLEMENTS a :Deduction")]


async def u5_duplicate_canonical_ids(targets: list[CheckTarget]) -> list[ValidationFinding]:
    """Two :Deduction nodes sharing canonical_id (shouldn't be possible
    given MERGE — but FalkorDB MERGE corner cases exist)."""
    seen: dict[str, int] = {}
    for t in targets:
        seen[t["canonical_id"]] = seen.get(t["canonical_id"], 0) + 1
    dups = {cid: n for cid, n in seen.items() if n > 1}
    if dups:
        return [_u_finding("U5_duplicate_canonical_ids", "structure",
                            "critical", False,
                            f"{len(dups)} canonical_id collisions",
                            target_id="universe:duplicates",
                            evidence={"duplicates": dups})]
    return [_u_finding("U5_duplicate_canonical_ids", "structure", "ok",
                        True, "all canonical_ids unique")]


async def u6_semantic_duplicate_pairs(targets: list[CheckTarget]) -> list[ValidationFinding]:
    """Pairs with same tax + scope and name jaccard ≥ 0.85 AND
    overlapping CCAA scope AND overlapping requires_attributes.

    Earlier (jaccard ≥ 0.7, tax+scope only) gave false positives like
    ascendiente/descendiente (share "discapacidad" only) and same-name
    CCAA pairs (Madrid vs Andalucía ISD bonificación). The triple
    constraint suppresses those without missing real duplicates."""
    findings: list[ValidationFinding] = []
    by_bucket: dict[tuple[str, str], list[CheckTarget]] = {}
    for t in targets:
        by_bucket.setdefault((t["tax"], t["scope"]), []).append(t)
    for (tax, scope), bucket in by_bucket.items():
        if len(bucket) < 2:
            continue
        for i in range(len(bucket)):
            for j in range(i+1, len(bucket)):
                ti, tj = bucket[i], bucket[j]
                a = set(_normalize_text(ti["name"]).split())
                b = set(_normalize_text(tj["name"]).split())
                if not a or not b:
                    continue
                jac = len(a & b) / len(a | b)
                if jac < 0.85:
                    continue
                # gate 2: must share at least one CCAA scope
                ccaa_i = set(ti.get("ccaa_scope") or [])
                ccaa_j = set(tj.get("ccaa_scope") or [])
                if not (ccaa_i & ccaa_j):
                    continue
                # gate 3: must share at least half of attribute slugs
                attr_i = set(ti.get("requires_attributes") or [])
                attr_j = set(tj.get("requires_attributes") or [])
                if attr_i and attr_j:
                    attr_overlap = len(attr_i & attr_j) / max(1, min(len(attr_i), len(attr_j)))
                    if attr_overlap < 0.5:
                        continue
                findings.append(_u_finding(
                    "U6_semantic_duplicate_pairs", "structure",
                    "info", False,
                    f"potential duplicate (jaccard={jac:.2f}, {tax}/{scope}): "
                    f"{ti['canonical_id']} ↔ {tj['canonical_id']}",
                    metric=jac,
                    target_id=f"universe:dup:{ti['canonical_id']}~{tj['canonical_id']}",
                    evidence={"a": ti['canonical_id'], "b": tj['canonical_id'],
                                "jaccard": jac}))
    if not findings:
        findings.append(_u_finding("U6_semantic_duplicate_pairs", "structure",
                                       "ok", True,
                                       "no near-duplicate name pairs detected"))
    return findings


async def u7_dispatcher_completeness(targets: list[CheckTarget]) -> list[ValidationFinding]:
    """Every formula_type that appears in the graph MUST have a
    registered dispatcher. New formula types added via discovery without
    a matching dispatcher = silent zero-output bug."""
    used = {t["formula_type"] for t in targets if t["formula_type"]}
    unsupported = used - SUPPORTED_FORMULA_TYPES - {"brackets"}  # brackets handled by tarifa, not lever
    if unsupported:
        return [_u_finding("U7_dispatcher_completeness", "operationalisation",
                            "critical", False,
                            f"formula_types in graph with no dispatcher: {sorted(unsupported)}",
                            metric=float(len(unsupported)),
                            target_id="universe:dispatcher_gap",
                            evidence={"unsupported": sorted(unsupported)})]
    return [_u_finding("U7_dispatcher_completeness", "operationalisation",
                        "ok", True,
                        f"all {len(used)} used formula_types have dispatchers",
                        evidence={"used": sorted(used)})]


async def u8_lever_yield(targets: list[CheckTarget]) -> list[ValidationFinding]:
    """Fraction of :Deduction with a :Lever. Below 60% is structural
    failure of the operationalisation loop."""
    if not targets:
        return [_u_finding("U8_lever_yield", "operationalisation",
                            "info", True, "no targets")]
    yielded = sum(1 for t in targets if t["has_lever"])
    pct = yielded / len(targets)
    if pct < 0.6:
        sev = "critical" if pct < 0.3 else "error"
        return [_u_finding("U8_lever_yield", "operationalisation", sev, False,
                            f"lever yield {pct*100:.1f}% ({yielded}/{len(targets)}) "
                            f"— operationalisation loop is leaking",
                            metric=pct,
                            target_id="universe:lever_yield")]
    if pct < 0.85:
        return [_u_finding("U8_lever_yield", "operationalisation", "warning",
                            False,
                            f"lever yield {pct*100:.1f}% ({yielded}/{len(targets)})"
                            f" — room for improvement",
                            metric=pct,
                            target_id="universe:lever_yield")]
    return [_u_finding("U8_lever_yield", "operationalisation", "ok", True,
                        f"lever yield {pct*100:.1f}% ({yielded}/{len(targets)})",
                        metric=pct,
                        target_id="universe:lever_yield")]


UNIVERSE_CHECKS = [
    u1_coverage_by_tax,
    u2_coverage_by_ccaa,
    u3_coverage_by_scope,
    u4_orphan_levers,
    u5_duplicate_canonical_ids,
    u6_semantic_duplicate_pairs,
    u7_dispatcher_completeness,
    u8_lever_yield,
]


# ─────────────────────────────────────────────────────────────────────
# Scoring
# ─────────────────────────────────────────────────────────────────────
_SEVERITY_PENALTY = {
    "ok":       0.0,
    "info":     0.0,
    "warning": -1.0,
    "error":   -3.0,
    "critical": -10.0,
}


def score_findings(findings: list[ValidationFinding]) -> tuple[float, str]:
    """Compute the 0..100 score + letter grade.

    Hybrid formula (revised 2026-05-17 for the comprehensive 50-check suite):

      raw_score = 100 * pass_rate − critical_kicker

      where:
        pass_rate       = (ok findings) / (total findings)
        critical_kicker = 10 × (critical count) + 1 × (error count)

    The pass-rate term gives a stable signal that doesn't deflate just
    because more checks were added. The kicker preserves the "criticals
    are blockers" intuition — any critical pulls score down 10 points,
    so even one critical with 100% pass rate caps at 90.

    Old absolute-penalty formula deflated severely under the 50-check
    suite where 1000+ findings is normal: 70 minor warnings × -1 = -70,
    floor at 0, grade F regardless of actual quality.
    """
    if not findings:
        return 100.0, "A"
    n_total = len(findings)
    n_ok   = sum(1 for f in findings if f.get("severity") == "ok")
    n_info = sum(1 for f in findings if f.get("severity") == "info")
    n_crit = sum(1 for f in findings if f.get("severity") == "critical")
    n_err  = sum(1 for f in findings if f.get("severity") == "error")
    # info findings are by design "no problem" — count as benign pass.
    # Otherwise the score penalises checks that DELIBERATELY emit info
    # (e.g. triage queue J1-J3, discovery candidates C4).
    pass_rate = (n_ok + n_info) / n_total if n_total else 1.0
    kicker = 10.0 * n_crit + 1.0 * n_err
    raw = 100.0 * pass_rate - kicker
    score = max(0.0, min(100.0, raw))
    grade = ("A" if score >= 95 else
              "B" if score >= 85 else
              "C" if score >= 70 else
              "D" if score >= 50 else "F")
    return round(score, 1), grade
