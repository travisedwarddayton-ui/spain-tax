"""Auto-generate :Lever evaluator stubs from :Deduction formula_templates.

The goal of the build_ontology graph: not just CATALOG deductions but
OPERATIONALISE them so the optimise_graph can score every applicable
deduction against a TaxpayerFact set. A :Deduction with no :Lever is
inert; it shows up in the catalog but can't appear in recommendations.

Strategy: for each fully-specified :Deduction (formula_type ∈ known
shapes + all numeric slots filled), emit a :Lever node with:
  - canonical_id = LEVER.<deduction_canonical_id_short>
  - evaluator_fn = pointer to a generic dispatcher that interprets
    formula_template_json at runtime
  - IMPLEMENTS edge → :Deduction
  - GROUNDED_IN edges → same :Norm anchors as the :Deduction

Why a generic dispatcher (vs codegen): writing per-deduction Python
modules is brittle and would need re-codegen every time the LLM
updates an amount. A single `evaluate_from_template(template, facts)`
function dispatches by formula_type — adding a new formula_type means
extending the dispatcher once, not editing 150 stubs.
"""

from __future__ import annotations
import json
from typing import Optional


# Generic evaluator entry point — the dispatcher lives in lever_evaluators
GENERIC_EVALUATOR_FN = "spain_tax.services.lever_evaluators_generic:evaluate_from_template"


# Formula types we know how to dispatch on. If a :Deduction's formula_type
# isn't here, we skip auto-Lever generation and surface as "skipped".
SUPPORTED_FORMULA_TYPES = {
    "flat", "percent", "cap", "tiered", "percent_of_bi",
    "deferral", "regime_choice",
}


# Aliases — alternative field names the seed YAML and Qwen output
# may use that mean the same thing as the dispatcher's canonical slot.
# `_resolve_alias(template, canonical)` returns the first present value.
_FIELD_ALIASES: dict[str, list[str]] = {
    "cap_eur":     ["cap_eur", "cap_eur_anual", "cap_eur_total",
                     "cap_acumulado_eur", "cap_total_with_empresarial_eur",
                     "cap_eur_dia_nacional",        # gastos_manutencion → use daily cap as proxy
                     "effective_cap_deducible_eur"],
    "percent":     ["percent", "cap_pct_bi", "cap_pct_rendimientos_neto",
                     "tipo_reducido_pct", "recargo_tipo_general"],
    "flat_amount": ["flat_amount", "flat_amount_general"],
}


def _resolve_alias(template: dict, canonical: str):
    """Return the first non-None value among the canonical name + its
    aliases. Lets a single dispatcher handle the variant field names
    that show up across the seed catalog without requiring YAML edits."""
    for k in _FIELD_ALIASES.get(canonical, [canonical]):
        v = template.get(k)
        if v is not None:
            return v
    return None


def _is_template_complete(formula_type: str, template: dict) -> tuple[bool, str]:
    """Returns (complete, reason). A template is complete when the
    minimum numeric slots required by the dispatcher are present —
    accepting aliases (see _FIELD_ALIASES) for fields that mean the
    same thing under different YAML names.

    Without this gate we'd emit :Lever nodes that evaluate to 0 because
    the LLM hasn't filled in the cap_eur or percent yet."""
    if not template:
        return False, "empty formula_template"

    if formula_type == "flat":
        if _resolve_alias(template, "flat_amount") is None:
            return False, "flat: missing flat_amount (or alias)"
    elif formula_type == "percent":
        if _resolve_alias(template, "percent") is None and not template.get("rule"):
            return False, "percent: missing percent and rule"
    elif formula_type == "cap":
        if (_resolve_alias(template, "percent") is None
                and _resolve_alias(template, "flat_amount") is None):
            return False, "cap: missing percent or flat_amount (or alias)"
        if _resolve_alias(template, "cap_eur") is None:
            return False, "cap: missing cap_eur (or alias)"
    elif formula_type == "tiered":
        if not template.get("tiers"):
            return False, "tiered: missing tiers[]"
    elif formula_type == "percent_of_bi":
        if not template.get("rule") and _resolve_alias(template, "percent") is None:
            return False, "percent_of_bi: missing rule and percent"
    elif formula_type == "deferral":
        if not template.get("rule"):
            return False, "deferral: missing rule"
    elif formula_type == "regime_choice":
        pass
    else:
        return False, f"unsupported formula_type '{formula_type}'"
    return True, ""


def _lever_canonical_id(deduction_cid: str) -> str:
    """Map Deduction.X.Y.Z → LEVER.X.Y.Z (without the 'Deduction.' prefix)."""
    if deduction_cid.startswith("Deduction."):
        tail = deduction_cid[len("Deduction."):]
    else:
        tail = deduction_cid
    return f"LEVER.{tail}"


def _scope_to_effect(scope: str) -> str:
    """Map :Deduction.scope to :Lever.effect (the optimise_graph
    enumerator filters by lever.effect)."""
    return {
        "base_imponible":  "reduce_base",
        "base_liquidable": "reduce_base",
        "cuota_integra":   "reduce_quota",
        "cuota_liquida":   "reduce_quota",
        "pagos_cuenta":    "reduce_pagos",
        "regime":          "shift_regime",
        "timing":          "defer",
    }.get(scope, "reduce_quota")


async def autogen_lever_for_deduction(deduction: dict) -> Optional[dict]:
    """One :Deduction → one :Lever (or None if skipped).

    Returns either:
      {'emitted': True, 'lever_canonical_id': ..., 'skip_reason': None}
      {'emitted': False, 'lever_canonical_id': None, 'skip_reason': '...'}
    """
    from spain_tax.services.falkor import query_corpus

    cid = deduction["canonical_id"]
    fmt = deduction.get("formula_type") or ""
    template_json = deduction.get("formula_template_json") or "{}"
    try:
        template = json.loads(template_json)
    except Exception:
        template = {}

    if fmt not in SUPPORTED_FORMULA_TYPES:
        return {"emitted": False, "lever_canonical_id": None,
                  "skip_reason": f"unsupported_formula_type:{fmt}",
                  "deduction_canonical_id": cid}

    complete, reason = _is_template_complete(fmt, template)
    if not complete:
        return {"emitted": False, "lever_canonical_id": None,
                  "skip_reason": f"incomplete_template:{reason}",
                  "deduction_canonical_id": cid}

    lever_cid = _lever_canonical_id(cid)
    effect = _scope_to_effect(deduction.get("scope") or "")

    props = {
        "canonical_id":           lever_cid,
        "name":                   f"Auto-Lever — {deduction.get('name', cid)}",
        "description_md":         deduction.get("description_template", "")[:600],
        "effect":                 effect,
        "magnitude":              "auto",         # surfaced as TBD until first run
        "risk":                   "bajo",         # default; revisit per-tax
        "taxes_touched":          [deduction.get("tax", "")],
        "applicability_regimes":  deduction.get("regime_scope") or [],
        "applicability_entities": deduction.get("entity_scope") or [],
        "requires_election":      bool(template.get("requires_election")),
        "evaluator_fn":           GENERIC_EVALUATOR_FN,
        "auto_generated":         True,
        "auto_generated_from":    cid,
        "formula_template_json":  template_json,
        "ccaa_scope":             deduction.get("ccaa_scope") or ["*"],
    }

    # 1) MERGE the :Lever node
    try:
        await query_corpus(
            """
            MERGE (l:Lever {canonical_id: $cid})
            SET l += $props
            RETURN l.canonical_id AS id
            """,
            {"cid": lever_cid, "props": props},
        )
    except Exception as e:
        return {"emitted": False, "lever_canonical_id": None,
                  "skip_reason": f"falkor_lever_merge:{type(e).__name__}",
                  "deduction_canonical_id": cid}

    # 2) IMPLEMENTS edge — the optimise_graph traverses this to find
    # the deduction context for each lever
    try:
        await query_corpus(
            """
            MATCH (l:Lever       {canonical_id: $lcid})
            MATCH (d:Deduction   {canonical_id: $dcid})
            MERGE (l)-[r:IMPLEMENTS]->(d)
            SET r.auto = true
            """,
            {"lcid": lever_cid, "dcid": cid},
        )
    except Exception:
        pass

    # 3) GROUNDED_IN edges — copy from the deduction's CITES anchors so
    # the lever has defensive citations directly attached (needed by
    # rank_with_defense in optimise_graph)
    try:
        await query_corpus(
            """
            MATCH (d:Deduction {canonical_id: $dcid})-[:CITES]->(n:Norm)
            MATCH (l:Lever     {canonical_id: $lcid})
            MERGE (l)-[r:GROUNDED_IN]->(n)
            SET r.role = 'creates', r.auto = true
            """,
            {"dcid": cid, "lcid": lever_cid},
        )
    except Exception:
        pass

    return {"emitted": True, "lever_canonical_id": lever_cid,
              "skip_reason": None, "deduction_canonical_id": cid}
