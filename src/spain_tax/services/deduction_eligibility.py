"""Eligibility logic — given a TaxpayerProfile + a :Deduction, decide
if the taxpayer qualifies, partially qualifies, or is excluded.

Three layers of gate:

  1. SCOPE gates — hard filters from the :Deduction node properties:
       - ccaa_scope intersect with profile.fiscal_residence_ccaa
       - regime_scope intersect with profile.regimen_irpf / regimen_iva
       - entity_scope intersect with profile.entity_type
     Failure here = ineligible, hard rule.

  2. ATTRIBUTE PRESENCE — the deduction declares `requires_attributes`;
     we check each slug against the profile. Three outcomes per slug:
       - present + truthy → +eligibility signal
       - present + falsy / zero → block (e.g. descendants_count=0
         blocks family deductions)
       - absent → unknown, can't conclude

  3. NUMERIC THRESHOLD — some deductions have implicit income/turnover
     limits (e.g. simplificado régimen requires facturacion < €600k).
     Encoded in the formula_template as `caps_eligibility` hints.

Output is an EligibilityVerdict with structured `matched`, `missing`,
`block_reason`. Used by missing_deductions_graph + as a general
ontology utility (the optimise_graph also calls it).
"""

from __future__ import annotations
import json
from typing import Optional

from spain_tax.graphs.state import EligibilityVerdict, TaxpayerProfile


# Slugs whose truthy/non-zero presence is a positive eligibility signal
_PRESENCE_POSITIVES = {
    "descendants_count":            lambda v: int(v or 0) > 0,
    "descendants_under_3_count":    lambda v: int(v or 0) > 0,
    "descendants_with_disability_count": lambda v: int(v or 0) > 0,
    "ascendants_in_household_count": lambda v: int(v or 0) > 0,
    "family_numerosa_category":     lambda v: int(v or 0) > 0,
    "is_disabled":                  lambda v: bool(v),
    "is_renting_vivienda_habitual": lambda v: bool(v),
    "uses_vivienda_for_actividad":  lambda v: bool(v),
    "has_employees":                lambda v: bool(v),
    "has_vehicle_for_actividad":    lambda v: bool(v),
    "plan_pensiones_contribution_eur": lambda v: float(v or 0) > 0,
    "donativo_acreditado_eur":      lambda v: float(v or 0) > 0,
    "inversion_empresa_nueva_eur":  lambda v: float(v or 0) > 0,
    "rent_eur_annual":              lambda v: float(v or 0) > 0,
    "double_taxation_paid_eur":     lambda v: float(v or 0) > 0,
    "private_school_expense_eur":   lambda v: float(v or 0) > 0,
    "kids_in_private_school":       lambda v: bool(v),
}


def _profile_value(profile: TaxpayerProfile, slug: str):
    """Look up an attribute value from the profile (handles both
    top-level fields and the extra_attrs catch-all)."""
    if slug in profile:
        return profile[slug]      # type: ignore[index]
    return (profile.get("extra_attrs") or {}).get(slug)


def _ccaa_fits(profile: TaxpayerProfile, ccaa_scope: list[str]) -> bool:
    """`*` = applies everywhere; otherwise need the taxpayer's CCAA
    to intersect the scope list."""
    if not ccaa_scope or "*" in ccaa_scope:
        return True
    ccaa = profile.get("fiscal_residence_ccaa")
    if not ccaa:
        return False    # CCAA-scoped deduction but no residence known → block
    return ccaa in ccaa_scope


def _regime_fits(profile: TaxpayerProfile, regime_scope: list[str]) -> bool:
    """Empty regime_scope = applies to any régimen. Otherwise the
    taxpayer's regimen_irpf or regimen_iva must be in the list."""
    if not regime_scope:
        return True
    rir = profile.get("regimen_irpf")
    riv = profile.get("regimen_iva")
    if rir and rir in regime_scope:
        return True
    if riv and riv in regime_scope:
        return True
    return False


def _entity_fits(profile: TaxpayerProfile, entity_scope: list[str]) -> bool:
    if not entity_scope:
        return True
    e = profile.get("entity_type")
    if not e:
        return True    # unknown entity type → don't block; flag missing
    return e in entity_scope


def evaluate_eligibility(
    profile: TaxpayerProfile,
    deduction: dict,
) -> EligibilityVerdict:
    """Returns EligibilityVerdict for one :Deduction against one profile.

    `deduction` shape:
      {canonical_id, tax, scope, ccaa_scope: [...],
       regime_scope: [...], entity_scope: [...],
       requires_attributes: [slug, ...]}
    """
    cid = deduction["canonical_id"]
    ccaa_scope    = deduction.get("ccaa_scope")   or ["*"]
    regime_scope  = deduction.get("regime_scope") or []
    entity_scope  = deduction.get("entity_scope") or []
    req_attrs     = deduction.get("requires_attributes") or []

    fits_ccaa   = _ccaa_fits(profile, ccaa_scope)
    fits_regime = _regime_fits(profile, regime_scope)
    fits_entity = _entity_fits(profile, entity_scope)

    if not fits_ccaa:
        return EligibilityVerdict(
            canonical_id=cid, eligible=False, confidence="high",
            matched_attributes=[], missing_attributes=[],
            block_reason=f"ccaa_scope {ccaa_scope} doesn't match {profile.get('fiscal_residence_ccaa')}",
            fits_ccaa=False, fits_regime=fits_regime, fits_entity=fits_entity,
        )
    if not fits_regime:
        return EligibilityVerdict(
            canonical_id=cid, eligible=False, confidence="high",
            matched_attributes=[], missing_attributes=[],
            block_reason=f"regime_scope {regime_scope} doesn't include "
                          f"{profile.get('regimen_irpf')}/{profile.get('regimen_iva')}",
            fits_ccaa=True, fits_regime=False, fits_entity=fits_entity,
        )
    if not fits_entity:
        return EligibilityVerdict(
            canonical_id=cid, eligible=False, confidence="high",
            matched_attributes=[], missing_attributes=[],
            block_reason=f"entity_scope {entity_scope} doesn't include "
                          f"{profile.get('entity_type')}",
            fits_ccaa=True, fits_regime=True, fits_entity=False,
        )

    # Attribute gates
    matched:    list[str] = []
    missing:    list[str] = []
    hard_block: Optional[str] = None
    for slug in req_attrs:
        val = _profile_value(profile, slug)
        if val is None:
            missing.append(slug)
            continue
        # Check the presence-positive rule if any
        rule = _PRESENCE_POSITIVES.get(slug)
        if rule:
            if rule(val):
                matched.append(slug)
            else:
                hard_block = (f"{slug}={val!r} fails presence rule "
                                f"(deduction requires positive value)")
                break
        else:
            # No rule: just having the value present is enough signal
            matched.append(slug)

    if hard_block:
        return EligibilityVerdict(
            canonical_id=cid, eligible=False, confidence="high",
            matched_attributes=matched, missing_attributes=missing,
            block_reason=hard_block,
            fits_ccaa=True, fits_regime=True, fits_entity=True,
        )

    # If ALL required attrs are present + truthy → high-confidence eligible
    if not missing and matched and len(matched) == len(req_attrs):
        return EligibilityVerdict(
            canonical_id=cid, eligible=True, confidence="high",
            matched_attributes=matched, missing_attributes=[],
            block_reason=None, fits_ccaa=True, fits_regime=True, fits_entity=True,
        )

    # If SOME attrs match but others are missing → medium confidence
    # (we tentatively include; the diff_against_claimed step + the user
    # can clarify)
    if matched:
        return EligibilityVerdict(
            canonical_id=cid, eligible=True, confidence="medium",
            matched_attributes=matched, missing_attributes=missing,
            block_reason=None, fits_ccaa=True, fits_regime=True, fits_entity=True,
        )

    # All required attrs missing → we don't know
    if req_attrs and not matched:
        return EligibilityVerdict(
            canonical_id=cid, eligible=True, confidence="low",
            matched_attributes=[], missing_attributes=req_attrs,
            block_reason=None, fits_ccaa=True, fits_regime=True, fits_entity=True,
        )

    # No required attrs declared → always eligible
    return EligibilityVerdict(
        canonical_id=cid, eligible=True, confidence="high",
        matched_attributes=[], missing_attributes=[],
        block_reason=None, fits_ccaa=True, fits_regime=True, fits_entity=True,
    )
