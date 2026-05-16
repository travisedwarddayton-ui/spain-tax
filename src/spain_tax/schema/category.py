"""Category — Spanish tax taxonomy node.

Hierarchical: top-level Tax (IRPF, IVA, IS, …) → sub-area → concrete topic.
~120 leaves loaded from `catalog/taxonomy.yaml`.

Edges this label produces:
  (:Category)-[:HAS_CHILD]->(:Category)         hierarchy
  (:Norm)-[:CATEGORIZED_AS {score, method,      classifier output
                            ref_keywords[]}]->(:Category)

The Category id is **dotted**, mirroring the Norm canonical_id grammar so
both can be navigated and matched by the same prefix-stripping logic
(IRPF.RAE.suministros_vivienda_30pct strips back to IRPF.RAE then IRPF).
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional


@dataclass(slots=True)
class Category:
    canonical_id: str                                    # IRPF.RAE.suministros_vivienda_30pct
    name: str
    parent_canonical_id: Optional[str] = None            # None for top-level
    tax: str = ""                                        # Tax enum value as string
    scope: str = "both"                                  # autonomo | accountant | both
    keywords: list[str] = field(default_factory=list)
    anchor_norms: list[str] = field(default_factory=list)
    description_md: str = ""

    def to_cypher_props(self) -> dict:
        return {
            "canonical_id":         self.canonical_id,
            "name":                 self.name,
            "parent_canonical_id":  self.parent_canonical_id or "",
            "tax":                  self.tax,
            "scope":                self.scope,
            "keywords":             self.keywords,
            "anchor_norms":         self.anchor_norms,
            "description_md":       self.description_md,
        }

    @property
    def depth(self) -> int:
        """Hierarchy depth — IRPF=1, IRPF.RAE=2, IRPF.RAE.suministros_vivienda_30pct=3."""
        return self.canonical_id.count(".") + 1
