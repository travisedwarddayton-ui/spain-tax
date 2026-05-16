"""Form + Casilla — Spanish tax forms (modelos) at line-of-form precision.

The synthesizer surfaces "report this in casilla 187 of modelo 130 for 2024"
by walking from a deduction recommendation → the form it lands in →
the specific casilla.

One :Form per (form_code, year). One :Casilla per box on the form, edged to
the governing :Norm:Apartado.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional


@dataclass(slots=True, frozen=True)
class Casilla:
    number: int
    label: str
    description: str = ""
    governing_norm: str = ""                         # canonical_id of :Norm:Apartado
    section: str = ""                                # form section grouping
    aggregates_pgc_accounts: list[str] = field(default_factory=list)
    formula: str = ""                                # if computed from other casillas

    def to_dict(self) -> dict:
        return {
            "number":                    self.number,
            "label":                     self.label,
            "description":               self.description,
            "governing_norm":            self.governing_norm,
            "section":                   self.section,
            "aggregates_pgc_accounts":   self.aggregates_pgc_accounts,
            "formula":                   self.formula,
        }


@dataclass(slots=True)
class Form:
    form_code: str                                   # "130", "303", "100", "036", "720"
    year: int
    title: str
    periodicity: str = "trimestral"                  # trimestral | anual | mensual | informativa
    autonomo_relevant: bool = True
    casillas: list[Casilla] = field(default_factory=list)
    governing_orden: str = ""                        # canonical_id of OM HFP creating/updating this form-year
    valid_from: Optional[str] = None                 # ISO date
    valid_to: Optional[str] = None

    def to_cypher_props(self) -> dict:
        # FalkorDB doesn't accept nested dicts as property values — serialise
        # casillas as JSON. Per-casilla nodes can be promoted in v1.1.
        import json
        return {
            "form_code":          self.form_code,
            "year":               self.year,
            "title":              self.title,
            "casillas_json":      json.dumps([c.to_dict() for c in self.casillas]),
            "periodicity":        self.periodicity,
            "autonomo_relevant":  self.autonomo_relevant,
            "governing_orden":    self.governing_orden,
            "valid_from":         self.valid_from,
            "valid_to":           self.valid_to,
        }
