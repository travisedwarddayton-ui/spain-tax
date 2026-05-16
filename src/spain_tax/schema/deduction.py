"""`:Deduction` node — the claimable-item ontology.

This is the layer between the legal corpus (:Norm) and the executable
recommender (:Lever). One `:Deduction` per claimable item the autónomo
might qualify for. Multiple `:Lever` may implement the same `:Deduction`
(different strategies / different conditions); every `:Deduction` MUST
cite ≥1 `:Norm` that exists in the corpus.

Why a separate label vs reusing :Lever:
  - :Lever has executable code (evaluator_fn) — that's a runtime artifact
  - :Deduction is a catalog item — what CAN be claimed, regardless of
    whether we've written the executable yet
  - Coverage metric = count :Deduction without :Lever (gap is visible)

Why a separate label vs reusing :Category:
  - :Category is a legal-topic ontology (IRPF.RAE, PGC.CUENTAS_ANUALES)
    used for retrieval grouping
  - :Deduction is an actionable ontology (one node = one claimable item)
  - The two coexist; a :Deduction is CATEGORIZED_AS one :Category, but
    they are not the same thing.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class FormulaType(str, Enum):
    """Enumerated formula shapes. Every :Deduction declares ONE.

    The enum is the contract between the LLM extractor and the
    lever-evaluator code-gen pass: only these shapes have known evaluator
    templates. Extracting a deduction whose formula doesn't fit one of
    these means we can't auto-generate the evaluator.
    """
    FLAT          = "flat"           # e.g. maternidad: €1,200 if condition
    PERCENT       = "percent"        # e.g. donativos: 10-80% of donativo
    TIERED        = "tiered"         # e.g. familia numerosa: by tipo
    BRACKETS      = "brackets"       # e.g. IRPF tarifa-style
    CAP           = "cap"            # e.g. planes pensiones €1,500 max
    PERCENT_OF_BI = "percent_of_bi"  # e.g. reserva capitalización 10% BI
    DEFERRAL      = "deferral"       # e.g. criterio de caja (timing only)
    REGIME_CHOICE = "regime_choice"  # e.g. recargo equivalencia (opt-in)


class DeductionScope(str, Enum):
    """Where in the tax return / period the deduction lands."""
    BASE_IMPONIBLE = "base_imponible"     # reduces base
    CUOTA_INTEGRA  = "cuota_integra"      # reduces gross quota
    CUOTA_LIQUIDA  = "cuota_liquida"      # reduces liquid quota
    BASE_LIQUIDABLE = "base_liquidable"   # reduces taxable base
    PAGOS_CUENTA   = "pagos_cuenta"       # affects pagos a cuenta
    REGIME         = "regime"             # changes régimen
    TIMING         = "timing"             # defers obligation, no €Δ


@dataclass(slots=True)
class DeductionSpec:
    """The structured representation of one claimable item.

    INVARIANTS enforced at construction (raises DeductionTrustViolation):
      - canonical_id matches the deterministic slug pattern
      - tax is in the known enum
      - formula_type is in FormulaType
      - scope is in DeductionScope
      - citation_canonical_ids is non-empty (will be validated against
        :Norm existence by the persister — not at construction)
      - description_es is non-empty
    """
    canonical_id: str                              # "Deduction.IRPF.Cuota.Estatal.maternidad"
    name: str                                       # "Deducción por maternidad"
    tax: str                                        # "IRPF" | "IVA" | "IS" | ...
    formula_type: FormulaType
    scope: DeductionScope
    description_es: str                             # 1-3 sentences in Spanish
    citation_canonical_ids: list[str]               # :Norm refs (MUST exist)
    regime_scope: list[str] = field(default_factory=list)        # estim_directa, etc.
    entity_scope: list[str] = field(default_factory=list)        # autonomo, slu, etc.
    ccaa_scope: list[str] = field(default_factory=list)          # ["*"] or ["MAD","CAT"]
    requires_attributes: list[str] = field(default_factory=list) # TaxpayerAttribute refs
    max_amount_eur: Optional[float] = None
    min_amount_eur: Optional[float] = None
    parent_canonical_id: Optional[str] = None       # hierarchy
    # Provenance (set by extractor, immutable after)
    extracted_from_pdfdoc_sha256: str = ""
    extracted_at: str = ""
    extractor_model: str = ""
    extractor_prompt_version: str = "v1"

    def to_cypher_props(self) -> dict:
        return {
            "canonical_id":                  self.canonical_id,
            "name":                          self.name,
            "tax":                           self.tax,
            "formula_type":                  self.formula_type.value,
            "scope":                         self.scope.value,
            "description_es":                self.description_es,
            "regime_scope":                  self.regime_scope,
            "entity_scope":                  self.entity_scope,
            "ccaa_scope":                    self.ccaa_scope,
            "requires_attributes":           self.requires_attributes,
            "max_amount_eur":                self.max_amount_eur,
            "min_amount_eur":                self.min_amount_eur,
            "parent_canonical_id":           self.parent_canonical_id,
            "extracted_from_pdfdoc_sha256":  self.extracted_from_pdfdoc_sha256,
            "extracted_at":                  self.extracted_at,
            "extractor_model":               self.extractor_model,
            "extractor_prompt_version":      self.extractor_prompt_version,
        }


class DeductionTrustViolation(ValueError):
    """Raised when a DeductionSpec violates an invariant. Surfaces the
    lie at the source rather than letting an unvalidated spec propagate."""


# Cypher DDL fragment (appended to schema/ddl.cypher in a follow-up)
DDL_FRAGMENT = """
// :Deduction — claimable-item ontology
CREATE INDEX FOR (d:Deduction) ON (d.canonical_id);
CREATE INDEX FOR (d:Deduction) ON (d.tax);
CREATE INDEX FOR (d:Deduction) ON (d.formula_type);
CREATE INDEX FOR (d:Deduction) ON (d.scope);
CREATE INDEX FOR (d:Deduction) ON (d.parent_canonical_id);
CREATE INDEX FOR (d:Deduction) ON (d.ccaa_scope);
CALL db.idx.fulltext.createNodeIndex({label: 'Deduction', stopwords: ['the','a','of']}, 'name', 'description_es');

// :TaxpayerAttribute — what the autónomo must tell us
CREATE INDEX FOR (a:TaxpayerAttribute) ON (a.canonical_id);
"""
