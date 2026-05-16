"""Generic dispatcher that interprets a :Lever's formula_template_json
at evaluate-time, so we don't need per-deduction Python modules.

Called from optimise_graph.evaluate_lever via the `evaluator_fn` pointer
on auto-generated levers (`GENERIC_EVALUATOR_FN`). Hand-written levers
in lever_evaluators.py keep their own entry points; this exists for the
~50 seed deductions + the long tail the LLM discovers.

Contract — every dispatcher must return:
  {
    "delta_base_eur":  float,        # base reduction (positive=savings)
    "delta_quota_eur": float,        # quota reduction (positive=savings)
    "risk":            "bajo|medio|alto",
    "citations":       [...],         # passed through unchanged
    "deadline_iso":    Optional[str], # if formula has a date
    "explanation_es":  str,           # one-line WHY this magnitude
  }

A return of all-zeros means "lever is applicable in principle but the
taxpayer's facts don't trigger savings this period" — the optimise_graph
filters those out before ranking.
"""

from __future__ import annotations
import json
from typing import Any, Optional


def _alias(template: dict, canonical: str, default: Any = None) -> Any:
    """Mirror of lever_autogen._resolve_alias — kept local to avoid a
    cyclic import. Single source of truth for alternative slot names."""
    from spain_tax.services.lever_autogen import _FIELD_ALIASES
    for k in _FIELD_ALIASES.get(canonical, [canonical]):
        v = template.get(k)
        if v is not None:
            return v
    return default


def _get(facts: dict, key: str, default: Any = None) -> Any:
    """Safe accessor — facts may be a dict or a flat list of dicts
    from the runtime; we tolerate both shapes."""
    if isinstance(facts, dict):
        return facts.get(key, default)
    if isinstance(facts, list):
        for f in facts:
            if isinstance(f, dict) and key in f:
                return f[key]
    return default


def _zero(reason: str, lever_cid: str, citations: list) -> dict:
    return {
        "delta_base_eur":  0.0,
        "delta_quota_eur": 0.0,
        "risk":            "bajo",
        "citations":       citations,
        "deadline_iso":    None,
        "explanation_es":  f"No aplicable: {reason}",
    }


def _eval_flat(template: dict, facts: dict, lever_cid: str, citations: list) -> dict:
    """flat:  Δquota = flat_amount × multiplier_facts.
    The seed lists `per_unit` (e.g. 'descendiente_con_discapacidad'); we
    look up the matching attribute count in facts to multiply."""
    flat = float(_alias(template, "flat_amount") or 0.0)
    per_unit = template.get("per_unit")
    multiplier = 1.0
    if per_unit:
        # Common per_unit → fact lookup
        unit_to_fact = {
            "descendiente_con_discapacidad": "descendants_with_disability_count",
            "ascendiente_con_discapacidad":  "ascendants_with_disability_count",
        }
        fact_key = unit_to_fact.get(per_unit, per_unit)
        multiplier = float(_get(facts, fact_key) or 0.0)
        if multiplier <= 0:
            return _zero(f"{fact_key} = 0", lever_cid, citations)

    delta = flat * multiplier
    return {
        "delta_base_eur":  0.0,
        "delta_quota_eur": delta,
        "risk":            "bajo",
        "citations":       citations,
        "deadline_iso":    None,
        "explanation_es":  f"Deducción fija de €{flat:.0f} × {multiplier:g} = €{delta:.0f}",
    }


def _eval_percent(template: dict, facts: dict, lever_cid: str, citations: list) -> dict:
    """percent: Δ = base_eur × percent. base_eur sourced from the
    `base_fact` mapping in the template, OR from a heuristic on the
    template's `rule` text."""
    pct = float(_alias(template, "percent") or 0.0)
    base_fact = template.get("base_fact")
    base_eur = float(_get(facts, base_fact) or 0.0) if base_fact else 0.0
    if base_eur <= 0:
        return _zero("base = 0 (sin facts que activen la deducción)", lever_cid, citations)
    delta = base_eur * pct / 100.0
    return {
        "delta_base_eur":  0.0,
        "delta_quota_eur": delta,
        "risk":            "bajo",
        "citations":       citations,
        "deadline_iso":    None,
        "explanation_es":  f"{pct}% × €{base_eur:.0f} = €{delta:.0f}",
    }


def _eval_cap(template: dict, facts: dict, lever_cid: str, citations: list) -> dict:
    """cap: percent × base, capped. base_eur sourced from base_fact."""
    pct = float(_alias(template, "percent") or 0.0)
    cap = float(_alias(template, "cap_eur") or 0.0)
    base_fact = template.get("base_fact")
    base_eur = float(_get(facts, base_fact) or 0.0) if base_fact else 0.0

    # If no base_fact is wired, fall back to flat_amount semantics
    if not base_fact and _alias(template, "flat_amount") is not None:
        flat = float(_alias(template, "flat_amount"))
        delta = min(flat, cap) if cap > 0 else flat
        return {
            "delta_base_eur":  0.0,
            "delta_quota_eur": delta,
            "risk":            "bajo",
            "citations":       citations,
            "deadline_iso":    None,
            "explanation_es":  f"Cantidad fija €{flat:.0f} (tope €{cap:.0f}) = €{delta:.0f}",
        }
    if base_eur <= 0:
        return _zero(f"base ({base_fact}) = 0", lever_cid, citations)
    raw = base_eur * pct / 100.0
    delta = min(raw, cap) if cap > 0 else raw
    return {
        "delta_base_eur":  0.0,
        "delta_quota_eur": delta,
        "risk":            "bajo",
        "citations":       citations,
        "deadline_iso":    None,
        "explanation_es":  f"{pct}% × €{base_eur:.0f} = €{raw:.0f} (tope €{cap:.0f}) → €{delta:.0f}",
    }


def _eval_tiered(template: dict, facts: dict, lever_cid: str, citations: list) -> dict:
    """tiered: choose the matching tier based on a categorising fact
    (e.g. family_numerosa_category, descendants_count)."""
    tiers = template.get("tiers") or []
    if not tiers:
        return _zero("template tiene tiers vacíos", lever_cid, citations)
    # Detect categorisation key from the first tier's discriminator field
    discriminator = None
    for k in ("category", "categoria", "tipo", "meses"):
        if k in tiers[0]:
            discriminator = k
            break
    if not discriminator:
        # No discriminator → sum all flat_amounts (worst-case interpretation,
        # surfaces incomplete templates rather than silently dropping)
        total = sum(float(t.get("flat_amount") or 0.0) for t in tiers)
        return {
            "delta_base_eur":  0.0,
            "delta_quota_eur": total,
            "risk":            "medio",
            "citations":       citations,
            "deadline_iso":    None,
            "explanation_es":  f"Tiers sin discriminador — suma plana €{total:.0f}",
        }

    fact_for_discriminator = {
        "category":  "family_numerosa_category",
        "categoria": "family_numerosa_category",
        "tipo":      "tipo",
        "meses":     "_meses_alta_reta",
    }.get(discriminator, discriminator)
    fact_value = _get(facts, fact_for_discriminator)
    matched = next(
        (t for t in tiers if str(t.get(discriminator)) == str(fact_value)),
        None,
    )
    if not matched:
        return _zero(f"sin tier coincidente para {fact_for_discriminator}={fact_value}",
                       lever_cid, citations)
    flat = float(matched.get("flat_amount") or matched.get("cuota_eur_mes") or 0.0)
    return {
        "delta_base_eur":  0.0,
        "delta_quota_eur": flat,
        "risk":            "bajo",
        "citations":       citations,
        "deadline_iso":    None,
        "explanation_es":  f"Tier {discriminator}={fact_value} → €{flat:.0f}",
    }


def _eval_percent_of_bi(template: dict, facts: dict, lever_cid: str, citations: list) -> dict:
    """percent_of_bi: most are descriptive (pensión compensatoria),
    actual quantification needs full BI context. Emit a non-zero placeholder
    only when the template carries a concrete percentage; otherwise
    surface as 'requires manual evaluation'."""
    pct = template.get("percent")
    if pct is None:
        return {
            "delta_base_eur":  0.0,
            "delta_quota_eur": 0.0,
            "risk":            "medio",
            "citations":       citations,
            "deadline_iso":    None,
            "explanation_es":  "Reducción de base por importe declarado — requiere monto desde facts",
        }
    bi = float(_get(facts, "base_imponible_general") or 0.0)
    delta_base = bi * float(pct) / 100.0
    return {
        "delta_base_eur":  delta_base,
        "delta_quota_eur": 0.0,
        "risk":            "medio",
        "citations":       citations,
        "deadline_iso":    None,
        "explanation_es":  f"{pct}% de BI €{bi:.0f} = €{delta_base:.0f} reducción de base",
    }


def _eval_deferral(template: dict, facts: dict, lever_cid: str, citations: list) -> dict:
    """deferral changes WHEN, not HOW MUCH. The savings are
    cash-flow-only and need a separate WACC / interest model the
    optimise_graph doesn't run. Default: 0 € quota Δ, surface
    qualitatively in explanation."""
    return {
        "delta_base_eur":  0.0,
        "delta_quota_eur": 0.0,
        "risk":            "bajo",
        "citations":       citations,
        "deadline_iso":    None,
        "explanation_es":  "Régimen de diferimiento — sin Δ€ directo; beneficio en liquidez",
    }


def _eval_regime_choice(template: dict, facts: dict, lever_cid: str, citations: list) -> dict:
    """regime_choice is similar — the savings depend on the simulation of
    the alternative regime. Default to 0 € with explanatory note."""
    return {
        "delta_base_eur":  0.0,
        "delta_quota_eur": 0.0,
        "risk":            "medio",
        "citations":       citations,
        "deadline_iso":    None,
        "explanation_es":  "Opción de régimen — requiere comparar simulaciones para Δ€",
    }


_DISPATCHERS = {
    "flat":          _eval_flat,
    "percent":       _eval_percent,
    "cap":           _eval_cap,
    "tiered":        _eval_tiered,
    "percent_of_bi": _eval_percent_of_bi,
    "deferral":      _eval_deferral,
    "regime_choice": _eval_regime_choice,
}


async def evaluate_from_template(
    *,
    lever_canonical_id: str,
    formula_template_json: str,
    formula_type: str,
    citations: list,
    taxpayer_facts: dict | list,
    **_kwargs,
) -> dict:
    """The entry point. Compatible with the optimise_graph's
    `_hydrate_inputs` shape (lever_canonical_id + facts)."""
    try:
        template = json.loads(formula_template_json) if formula_template_json else {}
    except Exception:
        template = {}
    dispatcher = _DISPATCHERS.get(formula_type or "")
    if dispatcher is None:
        return _zero(f"sin dispatcher para formula_type='{formula_type}'",
                       lever_canonical_id, citations)
    try:
        return dispatcher(template, taxpayer_facts, lever_canonical_id, citations)
    except Exception as e:
        return _zero(f"dispatcher raised {type(e).__name__}: {e}",
                       lever_canonical_id, citations)
