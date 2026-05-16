"""Canonical schema for the Spain tax/accounting RAG corpus.

This module defines the contract every adapter and graph node writes against.
v0.1 locked 2026-05-14; v0.2 patch 2026-05-14 (Holded-fitness audit).

Change requires a `record_decision(supersedes=...)` in HiveMind workspace=spain-tax.
"""

from spain_tax.schema.enums import (
    BindingForce,
    Tax,
    Regime,
    AccTopic,
    Entity,
    Phase,
    Jurisdiction,
    Branch,
    NormKind,
    LeverEffect,
    LeverMagnitude,
    LeverRisk,
    LeverGroundingRole,
    LeverPrecondition,
    FactSource,
    FactKind,
    PeriodKind,
    PaymentStatus,
    IVATreatment,
    CounterpartyRelationship,
    AmortizationMethod,
)
from spain_tax.schema.norm import Norm, Apartado, Citation
from spain_tax.schema.actor import Actor
from spain_tax.schema.citation import CitationKind, parse_citation, render_canonical_id
from spain_tax.schema.lever import Lever
from spain_tax.schema.taxpayer_fact import TaxpayerFact, Taxpayer
from spain_tax.schema.linea_factura import LineaFactura
from spain_tax.schema.period_state import PeriodState
from spain_tax.schema.category_mapping import CategoryMapping
from spain_tax.schema.pgc_account import PGCAccount
from spain_tax.schema.tarifa import Tarifa, Tramo
from spain_tax.schema.form import Form, Casilla
from spain_tax.schema.fetch_event import FetchEvent

__all__ = [
    # enums
    "BindingForce", "Tax", "Regime", "AccTopic", "Entity", "Phase",
    "Jurisdiction", "Branch", "NormKind",
    "LeverEffect", "LeverMagnitude", "LeverRisk", "LeverGroundingRole", "LeverPrecondition",
    "FactSource", "FactKind", "PeriodKind",
    "PaymentStatus", "IVATreatment", "CounterpartyRelationship", "AmortizationMethod",
    # nodes
    "Norm", "Apartado", "Citation", "Actor", "Lever",
    "TaxpayerFact", "Taxpayer", "LineaFactura",
    "PeriodState", "CategoryMapping", "PGCAccount",
    "Tarifa", "Tramo", "Form", "Casilla", "FetchEvent",
    # citation tools
    "CitationKind", "parse_citation", "render_canonical_id",
]
