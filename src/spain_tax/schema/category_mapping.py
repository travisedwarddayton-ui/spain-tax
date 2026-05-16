"""CategoryMapping — per-tenant override-capable mapping from source categories.

Holded has hundreds of standard categories plus user-defined custom ones.
A static dict in code can't cover this. We need:
  - canonical mapping for known source categories (default, low confidence)
  - LLM-classified mapping for unknown categories (medium confidence)
  - user override (highest confidence — always wins)

Lives in the per-tenant graph because mappings are tenant-specific
(an accountant may map "marketing" differently for different clients).
"""

from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from spain_tax.schema.enums import FactSource, IVATreatment


@dataclass(slots=True)
class CategoryMapping:
    # ── identity ──────────────────────────────────────────────────────
    mapping_id: str                                  # UUID
    taxpayer_id: str
    source: FactSource
    source_category: str                             # raw category string from source

    # ── target ────────────────────────────────────────────────────────
    pgc_account: str = ""
    irpf_treatment_norms: list[str] = field(default_factory=list)  # canonical_ids
    iva_treatment: IVATreatment = IVATreatment.FULLY_DEDUCTIBLE
    iva_recoverable_pct: float = 1.0                 # 0..1; for prorrata-affected categories

    # ── lifecycle ─────────────────────────────────────────────────────
    confidence: float = 0.5
    overridden_by_user: bool = False
    overridden_at: Optional[datetime] = None
    overridden_by: str = ""                          # accountant user id
    notes: str = ""
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    def to_cypher_props(self) -> dict:
        d = {
            "mapping_id":             self.mapping_id,
            "taxpayer_id":            self.taxpayer_id,
            "source":                 self.source.value,
            "source_category":        self.source_category,
            "pgc_account":            self.pgc_account,
            "irpf_treatment_norms":   self.irpf_treatment_norms,
            "iva_treatment":          self.iva_treatment.value,
            "iva_recoverable_pct":    self.iva_recoverable_pct,
            "confidence":             self.confidence,
            "overridden_by_user":     self.overridden_by_user,
            "overridden_by":          self.overridden_by,
            "notes":                  self.notes,
        }
        if self.overridden_at:
            d["overridden_at"] = self.overridden_at.isoformat()
        if self.created_at:
            d["created_at"] = self.created_at.isoformat()
        if self.updated_at:
            d["updated_at"] = self.updated_at.isoformat()
        return d
