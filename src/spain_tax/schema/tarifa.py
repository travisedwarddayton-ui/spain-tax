"""Tarifa + Tramo — IRPF marginal rates per year per CCAA.

Without these, lever evaluators can't translate Δbase → Δquota. They're sourced
from BOE (statal tramos in Ley de PGE annual) + each CCAA boletín
(autonomic tramos). Bitemporally locked per fiscal year — historical years
stay queryable for "what would I have paid in 2022" simulations.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional


@dataclass(slots=True, frozen=True)
class Tramo:
    """One bracket. `to_eur=None` means top bracket (open-ended)."""
    from_eur: float
    to_eur: Optional[float]
    rate: float                                      # 0.19 / 0.30 / etc.

    def to_dict(self) -> dict:
        return {"from_eur": self.from_eur, "to_eur": self.to_eur, "rate": self.rate}


@dataclass(slots=True)
class Tarifa:
    """Composite IRPF tariff — statal + autonómico.

    Formal income tax = sum of statal_tramos + autonómico_tramos applied
    to base liquidable. Rates are halves (statal half + autonómico half) per
    LIRPF arts. 63 + 74. We store both halves so we can recompute under
    different CCAA scenarios for jurisdiction_choice levers.
    """
    tarifa_id: str                                   # e.g. "ES.MAD.2024.IRPF"
    year: int
    ccaa: str                                        # CCAA code or "ESTATAL_HALF"
    tax: str = "IRPF"                                # IRPF | IS | IP | IRNR
    statal_tramos: list[Tramo] = field(default_factory=list)
    autonomico_tramos: list[Tramo] = field(default_factory=list)
    valid_from: Optional[str] = None                 # ISO date
    valid_to: Optional[str] = None
    sourced_from: list[str] = field(default_factory=list)   # canonical_ids of leyes/normas forales

    def to_cypher_props(self) -> dict:
        # FalkorDB property values must be primitives or arrays of primitives;
        # nested dicts (Tramo dicts) are JSON-stringified.
        import json
        return {
            "tarifa_id":           self.tarifa_id,
            "year":                self.year,
            "ccaa":                self.ccaa,
            "tax":                 self.tax,
            "statal_tramos_json":  json.dumps([t.to_dict() for t in self.statal_tramos]),
            "autonomico_tramos_json": json.dumps([t.to_dict() for t in self.autonomico_tramos]),
            "valid_from":          self.valid_from,
            "valid_to":            self.valid_to,
            "sourced_from":        self.sourced_from,
        }
