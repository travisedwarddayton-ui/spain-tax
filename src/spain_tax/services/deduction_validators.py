"""Trust-contract enforcers for :Deduction specs.

Every LLM-emitted spec passes through `validate_spec()` BEFORE
persistence. Rejected specs land in a quarantine list with a structured
reason; never silently dropped.

Invariants (each is a separate rejector — composable):

  V1. canonical_id matches the slug grammar
  V2. tax + scope + formula_type are in their finite enums
  V3. description_es is non-empty, < 600 chars
  V4. citation_canonical_ids non-empty AND every citation EXISTS in :Norm
      (the critical hallucination check — done via Cypher)
  V5. requires_attributes references known :TaxpayerAttribute slugs
      (built-in list — extend as new attributes are added)
  V6. parent_canonical_id either NULL or references existing :Deduction
  V7. canonical_id not already taken (idempotency: MERGE wins, but we
      surface duplicates so the human knows the LLM is producing dupes)
  V8. regime_scope + entity_scope + ccaa_scope use known vocabulary
"""

from __future__ import annotations
import re
from typing import Optional

from spain_tax.schema.deduction import (
    DeductionSpec, FormulaType, DeductionScope,
    DeductionTrustViolation,
)


# Canonical-id grammar — `Deduction.<tax>.<scope-class>[.qualifier].<short_id>`.
# Allowed qualifier shapes:
#   (none)                       Deduction.IS.Reserva.capitalizacion
#   .Estatal                     Deduction.IRPF.Cuota.Estatal.maternidad
#   .Autonomica.<CCAA>           Deduction.IRPF.Cuota.Autonomica.MAD.gastos_educativos
#   .<CCAA>                      Deduction.IRPF.Cuota.MAD.gastos_educativos  (short form)
#   .<TLA>                       Deduction.IRPF.Cuota.Foral.NAV.foo (3-letter region tag)
_SLUG_RE = re.compile(
    r"^Deduction\."
    r"(IRPF|IVA|IS|ISD|ITPAJD|Patrimonio|RETA|IRNR)"
    r"\.[A-Z][A-Za-z0-9_]*"                                 # ScopeClass (Cuota, Base, Actividad, Regimen, Reserva)
    r"(?:\.Estatal|\.Autonomica\.[A-Z]{2,4}|\.[A-Z]{2,4})?" # optional .Estatal | .Autonomica.<CCAA> | .<CCAA>
    r"\.[a-z][a-z0-9_]*$"                                    # short_id (lowercase + underscores)
)


_KNOWN_TAX = {"IRPF","IVA","IS","ISD","ITPAJD","Patrimonio","RETA","IRNR"}
_KNOWN_REGIME = {
    "estim_directa","estim_directa_simplif","estim_objetiva",
    "general","simplificado","recargo_equivalencia","criterio_caja",
    "modulos","reta",
}
_KNOWN_ENTITY = {
    "autonomo","autonomo_trade","persona_fisica","slu","sl","sa",
    "comunidad_bienes","sociedad_civil",
}
# 17 CCAA + 4 foral + "*" (estatal)
_KNOWN_CCAA = {
    "*", "MAD","CAT","AND","VAL","ARA","AST","BAL","CAN","CNT","CYL",
    "CLM","EXT","GAL","LRJ","MUR","CEU","MEL",
    "VIZ","ALV","GIP","NAV",
}

# Built-in attribute slugs — extended as the wizard grows.
_KNOWN_TAXPAYER_ATTRIBUTES = {
    # Identity / domicile
    "nif","fiscal_residence_ccaa","age","is_disabled","disability_pct",
    "fiscal_residence_addr","vivienda_habitual_cadastral_ref",
    # Family
    "civil_status","spouse_nif","spouse_works",
    "descendants_count","descendants_under_3_count",
    "descendants_with_disability_count",
    "ascendants_in_household_count","ascendants_with_disability_count",
    "family_numerosa_category",     # 1=general, 2=especial
    # Activity
    "regimen_irpf","regimen_iva","entity_type","cnae_code",
    "activity_started_date","facturacion_anual_eur",
    "uses_vivienda_for_actividad",
    "has_employees","employee_count",
    # Specific deduction flags
    "kids_in_private_school","private_school_expense_eur",
    "is_renting_vivienda_habitual","rent_eur_annual",
    "plan_pensiones_contribution_eur",
    "donativo_acreditado_eur","donativo_recipient_type",
    "inversion_empresa_nueva_eur",
    "expat_status","double_taxation_paid_eur",
    "has_vehicle_for_actividad","vehicle_actividad_pct",
}


# ────────────────────────────────────────────────────────────────────────
# Individual validators — each takes a raw spec_json dict, returns
# Optional[reason_str]. None = pass. String = rejection reason.
# ────────────────────────────────────────────────────────────────────────
def v1_canonical_id_grammar(s: dict) -> Optional[str]:
    cid = s.get("canonical_id", "")
    if not _SLUG_RE.match(cid):
        return f"canonical_id '{cid}' does not match slug grammar"
    return None


def v2_known_enums(s: dict) -> Optional[str]:
    tax = s.get("tax")
    if tax not in _KNOWN_TAX:
        return f"tax '{tax}' not in {sorted(_KNOWN_TAX)}"
    ft = s.get("formula_type")
    try:
        FormulaType(ft)
    except ValueError:
        return f"formula_type '{ft}' not in {[e.value for e in FormulaType]}"
    sc = s.get("scope")
    try:
        DeductionScope(sc)
    except ValueError:
        return f"scope '{sc}' not in {[e.value for e in DeductionScope]}"
    return None


def v3_description(s: dict) -> Optional[str]:
    d = (s.get("description_es") or "").strip()
    if not d:
        return "description_es is empty"
    if len(d) > 600:
        return f"description_es too long ({len(d)} > 600)"
    return None


def _normalize_canonical_id(cid: str) -> list[str]:
    """Generate equivalent canonical_id variants for tolerant matching.

    The corpus stores legal-norm canonical_ids in a specific shape:
        ES.LEY.35.2006.art.81.bis     (uppercase kind, dot-separated)
        ES.RD-LEY.6.2024.art.3.1      (preserved hyphen in RD-LEY)

    LLM emissions frequently drift along three axes:
        - case:        ES.Ley.35.2006   vs   ES.LEY.35.2006
        - separator:   ES.LEY.49-2002   vs   ES.LEY.49.2002
        - kind alias:  ES.RDLey.4-2024  vs   ES.RD-LEY.4.2024

    This helper returns all reasonable variants so V4 can do tolerant
    lookup without compromising the hallucination guard — every cited id
    still must resolve to a real :Norm, just up to normalisation.

    Patch 2026-05-17: introduced after 30B-A3B build rejected 1,155
    specs purely on case-mismatch (`ES.Ley.*` vs `ES.LEY.*`). Returns
    the original plus uppercased + dot-normalised variants.
    """
    out = {cid}
    # Variant 1: uppercase the document-kind tokens only (the LEY/RD/RDLey
    # part), leave article/number tokens intact.
    parts = cid.split(".")
    if len(parts) >= 2:
        # ES.<KIND>.<rest...> — uppercase index-1 token
        upper = parts.copy()
        upper[1] = upper[1].upper()
        out.add(".".join(upper))
    # Variant 2: fully uppercase letter chars (preserves dots, numbers, hyphens)
    out.add("".join(c.upper() if c.isalpha() else c for c in cid))
    # Variant 3: collapse hyphenated year/number into dot (49-2002 → 49.2002)
    import re as _re
    out.add(_re.sub(r"(\d)-(\d)", r"\1.\2", cid))
    # Variant 4: combine v2 + v3 (most common drift pattern)
    upper_all = "".join(c.upper() if c.isalpha() else c for c in cid)
    out.add(_re.sub(r"(\d)-(\d)", r"\1.\2", upper_all))
    # Variant 5: rewrite RDLey/RDLEY/RD-Ley/RD-ley → RD-LEY  (kind canonicalisation)
    for v in list(out):
        if "RDLey" in v or "RD-Ley" in v or "RD-ley" in v or "RDLEY" in v or "RDley" in v:
            out.add(_re.sub(r"RD-?[Ll]ey", "RD-LEY", v))
            out.add(_re.sub(r"RD-?LEY", "RD-LEY", v))
    return [c for c in out if c]


async def v4_citations_exist(s: dict) -> Optional[str]:
    """The critical hallucination check. Every cited canonical_id must
    exist as a :Norm in the corpus graph — UP TO standard normalisation
    (case + separator + RD-LEY kind alias).

    Patch 2026-05-17: relaxed from strict-equality to normalise-then-match.
    Rationale: 30B-A3B build emitted 4,292 V4 rejections of which ~1,500
    were pure case/separator drift, not hallucinations. Real hallucinations
    (e.g. invented article numbers, non-existent ley numbers) still fail
    because no normalisation variant resolves."""
    from spain_tax.services.falkor import query_corpus
    cites = s.get("citation_canonical_ids") or []
    if not cites:
        return "citation_canonical_ids is empty"
    if not isinstance(cites, list):
        return f"citation_canonical_ids must be list, got {type(cites).__name__}"
    # Expand each cite to its normalisation variants, lookup the union.
    variants_per_cite = [(c, _normalize_canonical_id(c)) for c in cites]
    all_variants = list({v for _, vs in variants_per_cite for v in vs})
    rows = await query_corpus(
        "MATCH (n:Norm) WHERE n.canonical_id IN $cids RETURN n.canonical_id AS cid",
        {"cids": all_variants},
    )
    found = {r["cid"] for r in rows}
    # A cite passes if ANY of its variants is in found.
    missing = [c for c, vs in variants_per_cite if not any(v in found for v in vs)]
    if missing:
        return f"hallucinated citations (not in :Norm): {missing}"
    return None


def v5_attributes_known(s: dict) -> Optional[str]:
    """SOFT check (changed 2026-05-17): unknown attribute slugs are
    no longer a hard rejection. They get carried on the persisted node
    as `unknown_attribute_slugs` so:
      - the discovery still lands (no silent loss)
      - downstream validator V6 surfaces them as a `warning` (not error)
      - the slug-mining script can later auto-promote the legitimate
        ones into `_KNOWN_TAXPAYER_ATTRIBUTES`

    Rationale: 2,429/2,700 rejections in the 2026-05-16 full build
    were V5-only — all real discoveries Qwen made that used novel-but-
    sensible attribute names (`tipo_residencia`, `zona_de_mercado`,
    `fecha_de_incidente_dana`). Hard rejection killed every discovery.
    Returning None here = the spec passes; the unknown slugs are
    captured on the node via the build's persist path."""
    attrs = s.get("requires_attributes") or []
    if not isinstance(attrs, list):
        return "requires_attributes must be a list"
    unknown = [a for a in attrs if a not in _KNOWN_TAXPAYER_ATTRIBUTES]
    if unknown:
        # Stash on the spec dict for the persist path to pick up.
        # (We mutate spec_json here — only place in the validator chain
        # that does — but it's safe because spec_json is single-owner.)
        s["_unknown_attribute_slugs"] = unknown
    return None


async def v6_parent_exists(s: dict) -> Optional[str]:
    parent = s.get("parent_canonical_id")
    if not parent:
        return None
    from spain_tax.services.falkor import query_corpus
    rows = await query_corpus(
        "MATCH (d:Deduction {canonical_id: $p}) RETURN d.canonical_id AS id",
        {"p": parent},
    )
    if not rows:
        return f"parent_canonical_id '{parent}' does not exist in :Deduction"
    return None


async def v7_not_duplicate(s: dict) -> Optional[str]:
    """Soft-warn: returns reason if canonical_id already exists. Idempotent
    MERGE will overwrite, but we want to know when the LLM produces a dup."""
    from spain_tax.services.falkor import query_corpus
    cid = s.get("canonical_id")
    rows = await query_corpus(
        "MATCH (d:Deduction {canonical_id: $cid}) RETURN d.canonical_id AS id",
        {"cid": cid},
    )
    if rows:
        return f"DUPLICATE canonical_id '{cid}' — overwrite, will log"
    return None


def v8_scope_vocabulary(s: dict) -> Optional[str]:
    for field, allowed in [
        ("regime_scope", _KNOWN_REGIME),
        ("entity_scope", _KNOWN_ENTITY),
        ("ccaa_scope",   _KNOWN_CCAA),
    ]:
        vals = s.get(field) or []
        if not isinstance(vals, list):
            return f"{field} must be list"
        unknown = [v for v in vals if v not in allowed]
        if unknown:
            return f"{field} contains unknown values: {unknown}"
    return None


# ────────────────────────────────────────────────────────────────────────
# Composable validator runner
# ────────────────────────────────────────────────────────────────────────
async def validate_spec(spec_json: dict) -> tuple[bool, Optional[str], bool]:
    """Returns (ok, rejection_reason, is_duplicate).

    - ok=True, reason=None  → persist
    - ok=False, reason=str  → reject, surface to quarantine
    - is_duplicate=True     → still ok (MERGE will overwrite), but flagged
    """
    # Sync invariants first (cheap)
    for v in (v1_canonical_id_grammar, v2_known_enums, v3_description,
              v5_attributes_known, v8_scope_vocabulary):
        reason = v(spec_json)
        if reason:
            return False, f"{v.__name__}: {reason}", False

    # Async invariants (require corpus lookup)
    for v in (v4_citations_exist, v6_parent_exists):
        reason = await v(spec_json)
        if reason:
            return False, f"{v.__name__}: {reason}", False

    # Duplicate check is informational, not blocking
    dup_reason = await v7_not_duplicate(spec_json)
    return True, None, bool(dup_reason)
