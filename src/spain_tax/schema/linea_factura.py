"""LineaFactura — invoice line item.

Holded invoices carry multiple lines, each with its own VAT, category, and
quantity. Reclassifying a single line is a real optimisation move; whole-
invoice nodes lose this granularity.

A :Factura node fans out to N :LineaFactura via [:HAS_LINEA].
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional

from spain_tax.schema.enums import IVATreatment


@dataclass(slots=True)
class LineaFactura:
    # ── identity ──────────────────────────────────────────────────────
    line_id: str                            # UUID, server-assigned
    factura_id: str                         # parent :Factura.fact_id
    taxpayer_id: str
    line_number: int                        # ordinal within the invoice

    # ── content ───────────────────────────────────────────────────────
    description: str = ""
    quantity: float = 1.0
    unit: str = ""                          # "ud", "h", "kg", etc.
    unit_price_eur: float = 0.0
    discount_pct: float = 0.0
    subtotal_eur: float = 0.0               # quantity × unit_price × (1 - discount)

    # ── VAT ───────────────────────────────────────────────────────────
    iva_rate: Optional[float] = None        # 0.04 / 0.10 / 0.21 / 0
    iva_amount_eur: float = 0.0
    iva_treatment: IVATreatment = IVATreatment.FULLY_DEDUCTIBLE
    irpf_retention_pct: Optional[float] = None
    irpf_retention_eur: float = 0.0

    # ── classification ────────────────────────────────────────────────
    pgc_account: str = ""                   # may differ from invoice header
    holded_category: str = ""               # raw source category
    classified_as: list[str] = field(default_factory=list)   # canonical_ids
    eligible_for: list[str] = field(default_factory=list)    # canonical_ids — what it COULD be claimed under
    classification_confidence: float = 0.0
    classifier_model: str = ""

    # ── product reference ─────────────────────────────────────────────
    product_external_id: str = ""           # Holded product id if any
    product_sku: str = ""

    def to_cypher_props(self) -> dict:
        d = {
            "line_id":               self.line_id,
            "factura_id":            self.factura_id,
            "taxpayer_id":           self.taxpayer_id,
            "line_number":           self.line_number,
            "description":           self.description,
            "quantity":              self.quantity,
            "unit":                  self.unit,
            "unit_price_eur":        self.unit_price_eur,
            "discount_pct":          self.discount_pct,
            "subtotal_eur":          self.subtotal_eur,
            "iva_amount_eur":        self.iva_amount_eur,
            "iva_treatment":         self.iva_treatment.value,
            "irpf_retention_eur":    self.irpf_retention_eur,
            "pgc_account":           self.pgc_account,
            "holded_category":       self.holded_category,
            "classified_as":         self.classified_as,
            "eligible_for":          self.eligible_for,
            "classification_confidence": self.classification_confidence,
            "classifier_model":      self.classifier_model,
            "product_external_id":   self.product_external_id,
            "product_sku":           self.product_sku,
        }
        if self.iva_rate is not None:
            d["iva_rate"] = self.iva_rate
        if self.irpf_retention_pct is not None:
            d["irpf_retention_pct"] = self.irpf_retention_pct
        return d
