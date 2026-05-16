"""PeriodState — incrementally-maintained aggregate of taxpayer's facts per period.

Updated on fact ingest by services/period_state.py. Read by the optimise
graph so lever evaluators don't have to re-walk thousands of fact nodes per
lever evaluation.

One :PeriodState node per (taxpayer_id, period_year, period_quarter|None).
Quarterly + annual rolled separately.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


@dataclass(slots=True)
class PeriodState:
    # ── identity ──────────────────────────────────────────────────────
    state_id: str                                   # UUID
    taxpayer_id: str
    period_year: int
    period_quarter: Optional[int] = None            # None = annual roll-up
    period_month: Optional[int] = None

    # ── ingresos ──────────────────────────────────────────────────────
    total_ingresos_eur: float = 0.0
    total_ingresos_actividad_eur: float = 0.0       # rendimientos AE
    total_ingresos_otros_eur: float = 0.0
    facturas_emitidas_count: int = 0

    # ── gastos ────────────────────────────────────────────────────────
    total_gastos_brutos_eur: float = 0.0
    total_gastos_deducibles_eur: float = 0.0
    total_gastos_no_deducibles_eur: float = 0.0
    facturas_recibidas_count: int = 0

    # ── IVA position ──────────────────────────────────────────────────
    iva_repercutido_eur: float = 0.0
    iva_soportado_eur: float = 0.0
    iva_soportado_deducible_eur: float = 0.0        # post-prorrata
    iva_a_ingresar_eur: float = 0.0                  # repercutido - soportado_deducible
    prorrata_pct: float = 1.0                        # default 100%

    # ── IRPF position ─────────────────────────────────────────────────
    base_imponible_estimada_eur: float = 0.0         # ingresos - gastos deducibles
    irpf_pagado_a_cuenta_eur: float = 0.0            # retenciones + 130 + 131
    irpf_marginal_rate_estimated: float = 0.0        # statal + autonómico, estimated for next €
    irpf_efectivo_rate_estimated: float = 0.0        # avg over base
    cuota_irpf_estimada_eur: float = 0.0

    # ── RETA / SegSoc ─────────────────────────────────────────────────
    cuota_reta_anual_eur: float = 0.0
    base_cotizacion_actual_eur: float = 0.0
    tramo_ingresos_reales: str = ""                  # tramo letter from RD 504/2022 table

    # ── activos / amortizaciones ──────────────────────────────────────
    valor_activos_neto_eur: float = 0.0
    amortizacion_periodo_eur: float = 0.0
    amortizacion_acelerada_aplicada: bool = False
    libertad_amortizacion_aplicada: bool = False

    # ── pagos a cuenta ────────────────────────────────────────────────
    pagos_fraccionados_realizados_eur: float = 0.0
    retenciones_recibidas_eur: float = 0.0           # cuando es profesional con clientes empresa

    # ── lifecycle ─────────────────────────────────────────────────────
    last_recomputed_at: Optional[datetime] = None
    facts_count_at_recompute: int = 0
    period_locked: bool = False

    def to_cypher_props(self) -> dict:
        d = {
            "state_id":                       self.state_id,
            "taxpayer_id":                    self.taxpayer_id,
            "period_year":                    self.period_year,
            "total_ingresos_eur":             self.total_ingresos_eur,
            "total_ingresos_actividad_eur":   self.total_ingresos_actividad_eur,
            "total_ingresos_otros_eur":       self.total_ingresos_otros_eur,
            "facturas_emitidas_count":        self.facturas_emitidas_count,
            "total_gastos_brutos_eur":        self.total_gastos_brutos_eur,
            "total_gastos_deducibles_eur":    self.total_gastos_deducibles_eur,
            "total_gastos_no_deducibles_eur": self.total_gastos_no_deducibles_eur,
            "facturas_recibidas_count":       self.facturas_recibidas_count,
            "iva_repercutido_eur":            self.iva_repercutido_eur,
            "iva_soportado_eur":              self.iva_soportado_eur,
            "iva_soportado_deducible_eur":    self.iva_soportado_deducible_eur,
            "iva_a_ingresar_eur":             self.iva_a_ingresar_eur,
            "prorrata_pct":                   self.prorrata_pct,
            "base_imponible_estimada_eur":    self.base_imponible_estimada_eur,
            "irpf_pagado_a_cuenta_eur":       self.irpf_pagado_a_cuenta_eur,
            "irpf_marginal_rate_estimated":   self.irpf_marginal_rate_estimated,
            "irpf_efectivo_rate_estimated":   self.irpf_efectivo_rate_estimated,
            "cuota_irpf_estimada_eur":        self.cuota_irpf_estimada_eur,
            "cuota_reta_anual_eur":           self.cuota_reta_anual_eur,
            "base_cotizacion_actual_eur":     self.base_cotizacion_actual_eur,
            "tramo_ingresos_reales":          self.tramo_ingresos_reales,
            "valor_activos_neto_eur":         self.valor_activos_neto_eur,
            "amortizacion_periodo_eur":       self.amortizacion_periodo_eur,
            "amortizacion_acelerada_aplicada": self.amortizacion_acelerada_aplicada,
            "libertad_amortizacion_aplicada": self.libertad_amortizacion_aplicada,
            "pagos_fraccionados_realizados_eur": self.pagos_fraccionados_realizados_eur,
            "retenciones_recibidas_eur":      self.retenciones_recibidas_eur,
            "facts_count_at_recompute":       self.facts_count_at_recompute,
            "period_locked":                  self.period_locked,
        }
        if self.period_quarter is not None:
            d["period_quarter"] = self.period_quarter
        if self.period_month is not None:
            d["period_month"] = self.period_month
        if self.last_recomputed_at:
            d["last_recomputed_at"] = self.last_recomputed_at.isoformat()
        return d
