"""TaxpayerFact — runtime-ingested per-tenant data (Holded, manual, bank).

Lives in its own label space (`:TaxpayerFact`) so the corpus stays clean and
reusable across taxpayers. Multi-tenancy is enforced at the FalkorDB graph
boundary: each taxpayer gets its own FalkorDB graph (`spain_tax_<taxpayer_id>`)
with the normativa graph cloned/symlinked at provision time.

The container ships with NO :TaxpayerFact nodes. Facts arrive via the
runtime ingestion API per taxpayer.

v0.2 patch (2026-05-14): added invoice metadata, payment state, multi-currency,
IVA treatment vocab, counterparty relationship, asset/vehicle/inmueble subfields,
and the `eligible_for` field for missed-deduction detection.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

from spain_tax.schema.enums import (
    FactKind,
    FactSource,
    PeriodKind,
    PaymentStatus,
    IVATreatment,
    CounterpartyRelationship,
    AmortizationMethod,
)


@dataclass(slots=True)
class TaxpayerFact:
    # ── identity / multi-tenancy ──────────────────────────────────────
    fact_id: str                            # UUID, server-assigned
    taxpayer_id: str                        # tenant root
    kind: FactKind
    source: FactSource
    external_id: str = ""                   # source system's id
    source_uri: str = ""                    # original URL/document if applicable

    # ── invoice metadata (relevant for :Factura kinds) ────────────────
    serie_factura: str = ""
    numero_factura: str = ""
    factura_rectificativa: bool = False
    factura_recapitulativa: bool = False
    factura_simplificada: bool = False
    rectifies_factura_id: str = ""          # links a rectificativa to its origin

    # ── period ────────────────────────────────────────────────────────
    period_year: int = 0
    period_quarter: Optional[int] = None    # 1..4
    period_month: Optional[int] = None      # 1..12
    period_locked: bool = False             # period has been declared, no edits

    # ── financial: amount + multi-currency ────────────────────────────
    amount_eur: float = 0.0                 # always normalised to EUR
    amount_original: Optional[float] = None # original currency amount
    currency: str = "EUR"                   # ISO 4217
    fx_rate_at_date: Optional[float] = None

    # ── financial: VAT ────────────────────────────────────────────────
    iva_amount_eur: float = 0.0
    iva_rate: Optional[float] = None        # 0.04 / 0.10 / 0.21 / 0
    iva_recoverable: bool = False           # legacy coarse flag — kept for migration
    iva_treatment: IVATreatment = IVATreatment.FULLY_DEDUCTIBLE
    iva_recoverable_pct: float = 1.0        # 0..1 — used when prorrata applies

    # ── financial: IRPF retention ─────────────────────────────────────
    irpf_retention_eur: float = 0.0
    irpf_retention_pct: Optional[float] = None

    # ── payment status (CRITICAL for criterio_caja) ───────────────────
    payment_status: PaymentStatus = PaymentStatus.UNPAID
    paid_at: Optional[date] = None
    paid_amount_eur: float = 0.0
    payment_method: str = ""                # "transfer" | "card" | "cash" | etc.

    # ── counterparty ──────────────────────────────────────────────────
    counterparty_nif: str = ""
    counterparty_name: str = ""
    counterparty_country: str = "ES"        # ISO; for intracomunitarios + exports
    counterparty_relationship: CounterpartyRelationship = CounterpartyRelationship.INDEPENDENT

    # ── classification (set at ingest by classify_facts node) ─────────
    pgc_account: str = ""                   # e.g. "629" gastos diversos
    holded_category: str = ""               # raw source category if applicable
    classified_as: list[str] = field(default_factory=list)  # canonical_ids — what it IS claimed under
    eligible_for: list[str] = field(default_factory=list)   # canonical_ids — what it COULD be claimed under
    classification_confidence: float = 0.0
    classifier_model: str = ""

    # ── asset-specific subfields (when kind in {Activo, Vehiculo, Inmueble}) ──
    asset_valor_adquisicion_eur: float = 0.0
    asset_valor_residual_eur: float = 0.0
    asset_useful_life_years: Optional[int] = None
    asset_amortization_method: Optional[AmortizationMethod] = None
    asset_accumulated_amortization_eur: float = 0.0
    asset_in_service_at: Optional[date] = None
    asset_disposed_at: Optional[date] = None
    asset_grupo_pgc: int = 2                # group 2 = inmovilizado

    # ── vehicle-specific (kind=Vehiculo) ──────────────────────────────
    vehicle_matricula: str = ""
    vehicle_tipo: str = ""                  # turismo | industrial | mixto | moto | otro
    vehicle_combustible: str = ""           # gasolina | diesel | electrico | hibrido
    vehicle_uso_declarado_pct: float = 0.0  # 0..100 — % declared as professional use
    vehicle_co2_g_km: Optional[float] = None
    vehicle_fecha_matriculacion: Optional[date] = None

    # ── inmueble-specific (kind=Inmueble) ─────────────────────────────
    inmueble_referencia_catastral: str = ""
    inmueble_m2_totales: float = 0.0
    inmueble_m2_afectos: float = 0.0
    inmueble_pct_afectacion: float = 0.0    # 0..100
    inmueble_es_vivienda_habitual: bool = False
    inmueble_uso_alquiler: bool = False

    # ── employee-specific (kind=Empleado) ─────────────────────────────
    empleado_nif: str = ""
    empleado_grupo_cotizacion: str = ""
    empleado_tipo_contrato: str = ""
    empleado_jornada_pct: float = 100.0
    empleado_alta_at: Optional[date] = None
    empleado_baja_at: Optional[date] = None

    # ── content ───────────────────────────────────────────────────────
    description: str = ""
    project_id: str = ""                    # Holded proyecto id if any
    cost_center: str = ""
    attachments: list[str] = field(default_factory=list)    # GCS URIs
    raw: dict = field(default_factory=dict)                  # original source payload

    # ── lifecycle ─────────────────────────────────────────────────────
    occurred_at: Optional[date] = None      # economic date
    ingested_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    confidence: float = 1.0                 # extraction confidence

    def to_cypher_props(self) -> dict:
        d = {
            "fact_id":                    self.fact_id,
            "taxpayer_id":                self.taxpayer_id,
            "kind":                       self.kind.value,
            "source":                     self.source.value,
            "external_id":                self.external_id,
            "source_uri":                 self.source_uri,
            "serie_factura":              self.serie_factura,
            "numero_factura":             self.numero_factura,
            "factura_rectificativa":      self.factura_rectificativa,
            "factura_recapitulativa":     self.factura_recapitulativa,
            "factura_simplificada":       self.factura_simplificada,
            "rectifies_factura_id":       self.rectifies_factura_id,
            "period_year":                self.period_year,
            "period_locked":              self.period_locked,
            "amount_eur":                 self.amount_eur,
            "currency":                   self.currency,
            "iva_amount_eur":             self.iva_amount_eur,
            "iva_recoverable":            self.iva_recoverable,
            "iva_treatment":              self.iva_treatment.value,
            "iva_recoverable_pct":        self.iva_recoverable_pct,
            "irpf_retention_eur":         self.irpf_retention_eur,
            "payment_status":             self.payment_status.value,
            "paid_amount_eur":            self.paid_amount_eur,
            "payment_method":             self.payment_method,
            "counterparty_nif":           self.counterparty_nif,
            "counterparty_name":          self.counterparty_name,
            "counterparty_country":       self.counterparty_country,
            "counterparty_relationship":  self.counterparty_relationship.value,
            "pgc_account":                self.pgc_account,
            "holded_category":            self.holded_category,
            "classified_as":              self.classified_as,
            "eligible_for":               self.eligible_for,
            "classification_confidence":  self.classification_confidence,
            "classifier_model":           self.classifier_model,
            "asset_valor_adquisicion_eur": self.asset_valor_adquisicion_eur,
            "asset_valor_residual_eur":   self.asset_valor_residual_eur,
            "asset_accumulated_amortization_eur": self.asset_accumulated_amortization_eur,
            "asset_grupo_pgc":            self.asset_grupo_pgc,
            "vehicle_matricula":          self.vehicle_matricula,
            "vehicle_tipo":               self.vehicle_tipo,
            "vehicle_combustible":        self.vehicle_combustible,
            "vehicle_uso_declarado_pct":  self.vehicle_uso_declarado_pct,
            "inmueble_referencia_catastral": self.inmueble_referencia_catastral,
            "inmueble_m2_totales":        self.inmueble_m2_totales,
            "inmueble_m2_afectos":        self.inmueble_m2_afectos,
            "inmueble_pct_afectacion":    self.inmueble_pct_afectacion,
            "inmueble_es_vivienda_habitual": self.inmueble_es_vivienda_habitual,
            "inmueble_uso_alquiler":      self.inmueble_uso_alquiler,
            "empleado_nif":               self.empleado_nif,
            "empleado_grupo_cotizacion":  self.empleado_grupo_cotizacion,
            "empleado_tipo_contrato":     self.empleado_tipo_contrato,
            "empleado_jornada_pct":       self.empleado_jornada_pct,
            "description":                self.description,
            "project_id":                 self.project_id,
            "cost_center":                self.cost_center,
            "attachments":                self.attachments,
            "confidence":                 self.confidence,
        }
        # optional / dated fields
        if self.period_quarter is not None:
            d["period_quarter"] = self.period_quarter
        if self.period_month is not None:
            d["period_month"] = self.period_month
        if self.amount_original is not None:
            d["amount_original"] = self.amount_original
        if self.fx_rate_at_date is not None:
            d["fx_rate_at_date"] = self.fx_rate_at_date
        if self.iva_rate is not None:
            d["iva_rate"] = self.iva_rate
        if self.irpf_retention_pct is not None:
            d["irpf_retention_pct"] = self.irpf_retention_pct
        if self.paid_at:
            d["paid_at"] = self.paid_at.isoformat()
        if self.asset_useful_life_years is not None:
            d["asset_useful_life_years"] = self.asset_useful_life_years
        if self.asset_amortization_method is not None:
            d["asset_amortization_method"] = self.asset_amortization_method.value
        if self.asset_in_service_at:
            d["asset_in_service_at"] = self.asset_in_service_at.isoformat()
        if self.asset_disposed_at:
            d["asset_disposed_at"] = self.asset_disposed_at.isoformat()
        if self.vehicle_co2_g_km is not None:
            d["vehicle_co2_g_km"] = self.vehicle_co2_g_km
        if self.vehicle_fecha_matriculacion:
            d["vehicle_fecha_matriculacion"] = self.vehicle_fecha_matriculacion.isoformat()
        if self.empleado_alta_at:
            d["empleado_alta_at"] = self.empleado_alta_at.isoformat()
        if self.empleado_baja_at:
            d["empleado_baja_at"] = self.empleado_baja_at.isoformat()
        if self.occurred_at:
            d["occurred_at"] = self.occurred_at.isoformat()
        if self.ingested_at:
            d["ingested_at"] = self.ingested_at.isoformat()
        if self.updated_at:
            d["updated_at"] = self.updated_at.isoformat()
        return d


@dataclass(slots=True, frozen=True)
class Taxpayer:
    """Tenant root node. One per Spanish tax-resident person/entity served."""
    taxpayer_id: str                        # internal UUID
    nif: str                                # Spanish tax id (encrypted at rest)
    display_name: str                       # owner-supplied label
    fiscal_residence_ccaa: str              # CCAA code (e.g. "MAD","CAT","PV-BIZ","NAV")
    entity_type: str                        # autonomo|SLU|SL|SA|...
    iae_codes: tuple[str, ...] = ()
    regimen_irpf: str = "estim_directa"
    regimen_iva: str = "general"
    onboarded_at: Optional[datetime] = None
    moved_to_ccaa_at: Optional[date] = None    # if moved mid-year, both jurisdictions apply pro-rata
    previous_ccaa: str = ""

    def to_cypher_props(self) -> dict:
        d = {
            "taxpayer_id":             self.taxpayer_id,
            "nif":                     self.nif,
            "display_name":            self.display_name,
            "fiscal_residence_ccaa":   self.fiscal_residence_ccaa,
            "entity_type":             self.entity_type,
            "iae_codes":               list(self.iae_codes),
            "regimen_irpf":            self.regimen_irpf,
            "regimen_iva":             self.regimen_iva,
            "onboarded_at":            (self.onboarded_at or datetime.utcnow()).isoformat(),
            "previous_ccaa":           self.previous_ccaa,
        }
        if self.moved_to_ccaa_at:
            d["moved_to_ccaa_at"] = self.moved_to_ccaa_at.isoformat()
        return d
