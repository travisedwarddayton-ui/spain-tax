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


# ────────────────────────────────────────────────────────────────────
# Named-law alias map: practitioner shorthand → official ley canonical_id.
# The LLM was trained on Spanish tax literature where named aliases
# ("LIS", "LIRPF", "LIVA", "TRLIS") are far more common than the official
# "Ley 27/2014" form. Year suffix (LIS.2015, LIS.2023) just denotes
# "the current LIS as of that year" — same underlying law.
# ────────────────────────────────────────────────────────────────────
_LAW_NAME_ALIAS = {
    "LIS":    "LEY.27.2014",
    "LIRPF":  "LEY.35.2006",
    "LIVA":   "LEY.37.1992",
    "LISD":   "LEY.29.1987",
    "LIP":    "LEY.19.1991",
    "LGT":    "LEY.58.2003",
    "TRLIS":  "RDLEG.4.2004",
    "TRLIRPF":"RDLEG.3.2004",
    "TRLIRNR":"RDLEG.5.2004",
    "TRLITPAJD":"RDLEG.1.1993",
}


def _normalize_canonical_id(cid: str) -> list[str]:
    """Generate equivalent canonical_id variants for tolerant matching.

    LLM citation drift falls along four axes:
        - case:        ES.Ley.35.2006     vs   ES.LEY.35.2006
        - separator:   ES.LEY.49-2002     vs   ES.LEY.49.2002
                       ES.LEY.27/2014     vs   ES.LEY.27.2014
        - kind alias:  ES.RDLey.4-2024    vs   ES.RD-LEY.4.2024
        - named law:   ES.LIS.2014.art.20 vs   ES.LEY.27.2014.art.20
                       ES.LIRPF.2006.art.57 vs ES.LEY.35.2006.art.57

    Returns all reasonable variants so V4 can do tolerant lookup without
    compromising the hallucination guard — every cite must still resolve
    to SOME variant of an existing :Norm.

    Patch history:
      2026-05-17 v1: case + separator + RD-LEY kind aliases
      2026-05-17 v2: + named-law year-variant aliases (LIS.* → LEY.27.2014)
    """
    import re as _re
    out = {cid}
    # Variant 1: uppercase the index-1 token only (ES.<KIND>.<rest...>)
    parts = cid.split(".")
    if len(parts) >= 2:
        upper = parts.copy()
        upper[1] = upper[1].upper()
        out.add(".".join(upper))
    # Variant 2: fully uppercase letter chars
    out.add("".join(c.upper() if c.isalpha() else c for c in cid))
    # Variant 3: collapse hyphenated year (49-2002 → 49.2002)
    out.add(_re.sub(r"(\d)-(\d)", r"\1.\2", cid))
    # Variant 4: slash-to-dot (27/2014 → 27.2014)
    out.add(cid.replace("/", "."))
    # Variant 5: combine 2+3+4 (most common drift)
    upper_all = "".join(c.upper() if c.isalpha() else c for c in cid)
    out.add(_re.sub(r"(\d)-(\d)", r"\1.\2", upper_all).replace("/", "."))
    # Variant 6: RDLey/RDLEY/RD-Ley/RD-ley → RD-LEY (kind canonicalisation)
    for v in list(out):
        if any(k in v for k in ("RDLey","RD-Ley","RD-ley","RDLEY","RDley")):
            out.add(_re.sub(r"RD-?[Ll]ey", "RD-LEY", v))
            out.add(_re.sub(r"RD-?LEY", "RD-LEY", v))
    # Variant 7: named-law alias substitution. Matches `.<ALIAS>.` or
    # `.<ALIAS>.<year>.` and rewrites to the canonical law id, dropping
    # the bogus year token if present.
    # e.g. ES.LIS.2015.art.20.1 → ES.LEY.27.2014.art.20.1
    for v in list(out):
        for alias, real in _LAW_NAME_ALIAS.items():
            patt = _re.compile(rf"(^|\.){alias}(\.\d{{4}})?(\.|$)", _re.IGNORECASE)
            new = patt.sub(rf"\1{real}\3", v)
            if new != v:
                out.add(new)
                out.add("".join(c.upper() if c.isalpha() else c for c in new))
    return [c for c in out if c]


async def v4_citations_exist(s: dict) -> Optional[str]:
    """Hallucination guard: at least ONE cited canonical_id must resolve
    to a real legal node (`:Norm`, `:Articulo`, or `:Apartado`) — UP TO
    standard normalisation (case + separator + named-law alias).

    If ALL citations are missing → reject (genuine hallucination).
    If some-but-not-all resolve  → pass, but stash the missing list on
                                    the spec so persist marks the deduction
                                    as confidence='low' with a record of
                                    which citations still need backfill.

    Patch history:
      2026-05-17 v1: introduced
      2026-05-17 v2: case + separator + RD-LEY kind normalisation
      2026-05-17 v3: + named-law year-variant aliases (LIS→LEY.27.2014)
      2026-05-17 v4: + multi-label (Norm|Articulo|Apartado) lookup
      2026-05-17 v5: ≥1-valid-cite softening; spec passes with
                     `_partial_valid_citations` marker if some cites resolve
                     and others don't. Confidence=low. Rationale: 85.4% of
                     V4-rejected specs in the 30B-A3B build had ≥1 valid
                     cite + ≥1 cite to a recent law (RD-Ley 6/2024 DANA,
                     Ley 24/2023, etc.) we hadn't ingested. Rejecting them
                     killed real discoveries.
    """
    from spain_tax.services.falkor import query_corpus
    cites = s.get("citation_canonical_ids") or []
    if not cites:
        return "citation_canonical_ids is empty"
    if not isinstance(cites, list):
        return f"citation_canonical_ids must be list, got {type(cites).__name__}"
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
        # all hallucinated — reject
        return f"hallucinated citations (no cite resolves to :Norm/:Articulo/:Apartado): {missing}"
    if missing:
        # partial valid — pass, stash the missing list for persist to flag confidence=low
        s["_partial_valid_citations"] = missing
        s["_resolved_citations"] = resolved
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


# ─────────────────────────────────────────────────────────────────────
# v15_self_consistency — catches the LLM's two known confusion modes:
#   (a) canonical_id tax/scope/ccaa doesn't match the corresponding fields
#   (b) description self-contradicts ("Deduction labelled but description
#       says 'no es deducción, sino exención'") or claims a different
#       jurisdiction than the canonical_id
# Added 2026-05-17 after Wave 5 judging revealed 2 of 5 random discoveries
# failed exactly these two patterns. Pre-persist guard, not retroactive.
# ─────────────────────────────────────────────────────────────────────
# Words that, appearing in description_es, contradict the spec being a
# real deduction. Each phrase is a marker for "this isn't a deduction".
_NON_DEDUCTION_DENIALS = [
    "no es una deducción",
    "no es deducción",
    "no es una deduccion",
    "no es deduccion",
    "no es una deducción sino",
    "no es deducción sino",
    "no se trata de una deducción",
    "no constituye deducción",
]

# CCAA Spanish names → canonical TLA. Used to detect description claiming
# one jurisdiction while canonical_id says another.
_CCAA_NAME_TO_TLA = {
    "madrid":         "MAD", "comunidad de madrid": "MAD",
    "catalunya":      "CAT", "cataluña": "CAT", "cataluna": "CAT",
    "andalucía":      "AND", "andalucia": "AND",
    "valencia":       "VAL", "comunidad valenciana": "VAL",
    "valenciana":     "VAL", "comunitat valenciana": "VAL",
    "aragón":         "ARA", "aragon": "ARA",
    "asturias":       "AST", "principado de asturias": "AST",
    "baleares":       "BAL", "illes balears": "BAL", "balears": "BAL",
    "canarias":       "CAN", "islas canarias": "CAN",
    "cantabria":      "CNT",
    "castilla y león":"CYL", "castilla y leon": "CYL",
    "castilla-la mancha":"CLM", "castilla la mancha": "CLM",
    "extremadura":    "EXT",
    "galicia":        "GAL",
    "rioja":          "LRJ", "la rioja": "LRJ",
    "murcia":         "MUR", "región de murcia": "MUR",
    "ceuta":          "CEU",
    "melilla":        "MEL",
    "bizkaia":        "VIZ", "vizcaya": "VIZ",
    "álava":          "ALV", "alava": "ALV", "araba": "ALV",
    "gipuzkoa":       "GIP", "guipúzcoa": "GIP", "guipuzcoa": "GIP",
    "navarra":        "NAV", "nafarroa": "NAV",
}


# ─────────────────────────────────────────────────────────────────────
# v16_runtime_evaluability — pre-persist guard for two patterns I
# diagnosed during Wave 5 judging that the validator-deterministic
# layers can't catch:
#
#   (a) Empty requires_attributes on a formula_type that NEEDS facts.
#       A `cap`/`percent`/`percent_of_bi`/`tiered` lever with zero
#       required attributes cannot be evaluated at runtime — the lever
#       fires with no inputs and emits Δ=0. Counted as "weak" in 3 of
#       20 judged samples (gastos_manutencion, vehiculo_electrico,
#       mutualidad_alternativa_reta, punto_recarga).
#
#   (b) notes_es contains model-self-talk phrases that aren't real
#       Spanish tax language. The build's LLM occasionally bleeds its
#       reasoning ("No aplica. La deducción por X no se menciona en
#       este contexto...") into the spec output. Real notes_es should
#       describe deduction mechanics, not the model's introspection.
# ─────────────────────────────────────────────────────────────────────
_FORMULA_TYPES_NEEDING_ATTRS = {"cap", "percent", "percent_of_bi", "tiered", "brackets"}

# Phrases that are model self-talk, not Spanish tax language. If notes_es
# contains any of these the spec was contaminated by extraction reasoning.
_NOTES_ES_MODEL_LEAKS = [
    "no aplica. la deducción",
    "no aplica. la deduccion",
    "no se menciona en este contexto",
    "no se especifica en este contexto",
    "en este contexto. la reducción",
    "no es relevante para esta",
    "no corresponde a esta deducción",
    "irrelevante para esta",
    "fuera del alcance de este",
    # Wave 9b additions — comparisons to OTHER deductions (model
    # wandering off-topic; surfaced by Wave 8 round 5 judging).
    "no es la misma que la reducción",
    "no es la misma que la deducción",
    "esta última es una reducción",
    "esta última es una deducción",
    "no debe confundirse con",
    "no se debe confundir con",
    "diferente de la deducción",
]


def v16_runtime_evaluability(s: dict) -> Optional[str]:
    """Two-part runtime-evaluability check.

    Part A: numeric-formula types must have at least one entry in
            requires_attributes; otherwise the runtime evaluator has
            nothing to drive the calculation off.
    Part B: notes_es must not contain model-self-talk phrases that
            indicate the extractor was reasoning OUT-LOUD into the
            spec output.

    Returns rejection reason if either fires; None otherwise."""
    ftype = (s.get("formula_type") or "").lower()
    attrs = s.get("requires_attributes") or []

    # Part A — formula needs attrs but has none
    if ftype in _FORMULA_TYPES_NEEDING_ATTRS:
        if not isinstance(attrs, list) or len(attrs) == 0:
            return (f"formula_type='{ftype}' requires ≥1 requires_attributes "
                    f"for runtime evaluability (got empty list)")

    # Part B — notes_es contamination
    tpl = s.get("formula_template") or {}
    notes = tpl.get("notes_es") if isinstance(tpl, dict) else None
    if isinstance(notes, list):
        joined = " ".join(str(n) for n in notes).lower()
    elif isinstance(notes, str):
        joined = notes.lower()
    else:
        joined = ""
    if joined:
        for leak in _NOTES_ES_MODEL_LEAKS:
            if leak in joined:
                return (f"notes_es contains model-self-talk phrase "
                        f"'{leak}' — extraction reasoning leaked into spec")
    return None


def v15_self_consistency(s: dict) -> Optional[str]:
    """Catch self-contradicting specs at persist time. Two checks:

      (a) The tax token in canonical_id must equal s['tax'].
          (E.g. canonical_id Deduction.IRPF.* must have tax='IRPF'.)

      (b) If canonical_id encodes a CCAA (.Autonomica.<CCAA> or .<CCAA>),
          the description_es must NOT claim a DIFFERENT Spanish CCAA.
          (Catches the Madrid-vs-Canarias pattern from Wave 5 judging.)

      (c) The description must not self-deny ("no es una deducción").

    Returns rejection reason string if any check fails; None otherwise.
    """
    cid = s.get("canonical_id", "")
    parts = cid.split(".")
    if len(parts) < 3:
        return None  # slug grammar (v1) will catch this first
    # (a) tax token agreement
    cid_tax = parts[1]
    spec_tax = s.get("tax", "")
    if cid_tax and spec_tax and cid_tax != spec_tax:
        return f"canonical_id tax token '{cid_tax}' != tax field '{spec_tax}'"
    # (b) CCAA agreement (description vs canonical_id)
    cid_ccaa: Optional[str] = None
    for tok in parts:
        if tok in _KNOWN_CCAA and tok != "*":
            cid_ccaa = tok
            break
    if cid_ccaa:
        desc_low = (s.get("description_es") or "").lower()
        for name, tla in _CCAA_NAME_TO_TLA.items():
            if name in desc_low and tla != cid_ccaa:
                # description names a CCAA but it's a different one
                return (f"description claims CCAA '{name}' (→{tla}) but "
                        f"canonical_id encodes '{cid_ccaa}'")
    # (c) self-denial check
    desc_low = (s.get("description_es") or "").lower()
    for denial in _NON_DEDUCTION_DENIALS:
        if denial in desc_low:
            return (f"description self-denies being a deduction "
                    f"('{denial}'); should be persisted as a different node type")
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
    # Sync invariants first (cheap). v15 + v16 are the self-consistency
    # and runtime-evaluability guards added after Waves 5+8 judging caught
    # patterns the structural validators didn't: jurisdiction drift in
    # description, self-denying descriptions, empty requires_attributes
    # on cap/percent formulas, and notes_es contamination by model
    # self-talk.
    for v in (v1_canonical_id_grammar, v2_known_enums, v3_description,
              v5_attributes_known, v8_scope_vocabulary,
              v15_self_consistency, v16_runtime_evaluability):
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
