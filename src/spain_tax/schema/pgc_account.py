"""PGCAccount — Spanish chart of accounts (Plan General Contable).

Reference table — corpus-wide, baked into the container. ~1000 accounts in
PGC + ~700 in PGC PYMES (mostly aligned). Each :PGCAccount has edges:
  [:DEDUCTIBLE_UNDER]      → :Norm:Apartado     // IRPF/IS articles governing deductibility
  [:GOVERNED_BY]           → :Norm              // ICAC consultas / PGC norma de valoración
  [:MAPS_TO_FORM_LINE]     → :Form              // which form/casilla it feeds

Seed data sourced from RD 1514/2007 (PGC) + RD 1515/2007 (PGC PYMES) at
crawl time. Loaded once into the corpus graph at provisioning.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional


@dataclass(slots=True, frozen=True)
class PGCAccount:
    code: str                                        # "629" / "623001" (sub-account)
    title: str
    pgc_version: str = "PGC_2007"                    # "PGC_2007" | "PGC_PYMES_2007"
    grupo: int = 0                                   # 1..9 PGC group
    subgrupo: int = 0                                # 2-digit
    parent_code: Optional[str] = None                # for sub-accounts
    description: str = ""
    typical_irpf_treatment: str = ""                 # quick-look hint, formal mapping via edges

    def to_cypher_props(self) -> dict:
        d = {
            "code":                     self.code,
            "title":                    self.title,
            "pgc_version":              self.pgc_version,
            "grupo":                    self.grupo,
            "subgrupo":                 self.subgrupo,
            "description":              self.description,
            "typical_irpf_treatment":   self.typical_irpf_treatment,
        }
        if self.parent_code:
            d["parent_code"] = self.parent_code
        return d
