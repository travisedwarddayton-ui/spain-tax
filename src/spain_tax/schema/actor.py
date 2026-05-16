"""Actor — a normative organism that produces material with binding force.

The actor catalog (`catalog/actors.yaml`) is the architecture as data.
~50 actors across EU / Constitucional / Estado / CCAA / Foral / Local.
"""

from __future__ import annotations
from dataclasses import dataclass
from typing import Optional

from spain_tax.schema.enums import Jurisdiction, Branch, BindingForce


@dataclass(frozen=True, slots=True)
class Actor:
    actor_id: str                   # e.g. "ES.LEGISLATIVO.CORTES_GENERALES"
    jurisdiction: Jurisdiction
    branch: Branch
    organism: str                   # e.g. "CortesGenerales", "DGT", "TEAC", "TS_S3"
    short_name: str                 # human label
    binding_force: BindingForce
    channel_id: str                 # references catalog/channels.yaml
    autonomo_relevance: float       # default per-actor; per-doc score overrides
    accountant_relevance: float
    notes: str = ""
    license: str = "public_domain"  # public_domain | open | restricted_with_citation

    def to_cypher_props(self) -> dict:
        return {
            "actor_id": self.actor_id,
            "jurisdiction": self.jurisdiction.value,
            "branch": self.branch.value,
            "organism": self.organism,
            "short_name": self.short_name,
            "binding_force": self.binding_force.value,
            "channel_id": self.channel_id,
            "autonomo_relevance": self.autonomo_relevance,
            "accountant_relevance": self.accountant_relevance,
            "license": self.license,
        }
