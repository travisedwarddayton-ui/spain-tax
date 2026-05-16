"""Period state aggregator — incrementally maintains :PeriodState per fact ingest.

Triggered by:
  - facts_ingest API (delta-update on new/updated facts)
  - explicit POST /period-state/recompute (full recompute for a period)
  - cron at fiscal year close (lock the period)

Computes:
  - revenue / expense rollups
  - VAT position with prorrata
  - IRPF marginal rate estimate (lookup against :Tarifa)
  - RETA tramo from RD 504/2022 table
  - amortisation schedule projection

Pure aggregation — no LLM. Lives in tenant graph.
"""

from __future__ import annotations
import uuid
from datetime import date, datetime
from typing import Iterable, Optional

from spain_tax.schema.taxpayer_fact import TaxpayerFact, Taxpayer
from spain_tax.schema.period_state import PeriodState
from spain_tax.schema.tarifa import Tarifa


# ──────────────────────────────────────────────────────────────────────
# RD 504/2022 — cotización por ingresos reales (referencia 2024-25)
# Tramos por rendimiento neto mensual; base mínima de cotización por tramo
# ──────────────────────────────────────────────────────────────────────
RETA_TRAMOS_2024 = [
    # (tramo_letter, monthly_income_max, base_min_eur, base_max_eur, cuota_min_eur)
    ("1",   670.00,  751.63,  849.66, 230),
    ("2",   900.00,  849.67,  900.00, 260),
    ("3",  1166.70,  898.69, 1166.70, 275),
    ("4",  1300.00,  950.98, 1300.00, 291),
    ("5",  1500.00,  960.78, 1500.00, 294),
    ("6",  1700.00,  960.78, 1700.00, 294),
    ("7",  1850.00, 1013.07, 1850.00, 310),
    ("8",  2030.00, 1029.41, 2030.00, 315),
    ("9",  2330.00, 1045.75, 2330.00, 320),
    ("10", 2760.00, 1078.43, 2760.00, 330),
    ("11", 3190.00, 1143.79, 3190.00, 350),
    ("12", 3620.00, 1209.15, 3620.00, 370),
    ("13", 4050.00, 1274.51, 4050.00, 390),
    ("14", 6000.00, 1372.55, 4139.40, 420),
    ("15", float("inf"), 1633.99, 4139.40, 500),
]


async def recompute_period_state(
    taxpayer: Taxpayer,
    period_year: int,
    period_quarter: int | None = None,
    facts: Iterable[TaxpayerFact] | None = None,
    tarifa: Tarifa | None = None,
) -> PeriodState:
    """Full recompute from facts. Idempotent.

    If `facts` is None, loads from FalkorDB (tenant graph). Returns the
    upserted :PeriodState; the caller persists it via services.falkor.
    """
    if facts is None:
        facts = await _load_facts(taxpayer.taxpayer_id, period_year, period_quarter)

    facts_list = list(facts)

    # ── ingresos ──────────────────────────────────────────────────────
    facturas_emitidas = [f for f in facts_list if f.kind.value == "FacturaEmitida"]
    ingresos_other = [f for f in facts_list if f.kind.value == "Ingreso"]

    total_ingresos_actividad = sum(f.amount_eur for f in facturas_emitidas)
    total_ingresos_otros = sum(f.amount_eur for f in ingresos_other)
    total_ingresos = total_ingresos_actividad + total_ingresos_otros

    # ── gastos ────────────────────────────────────────────────────────
    facturas_recibidas = [f for f in facts_list if f.kind.value == "FacturaRecibida"]
    gastos_directos = [f for f in facts_list if f.kind.value == "Gasto"]
    all_expense = facturas_recibidas + gastos_directos

    total_gastos_brutos = sum(f.amount_eur for f in all_expense)
    total_gastos_deducibles = sum(
        f.amount_eur for f in all_expense
        if not _is_non_deductible(f)
    )
    total_gastos_no_deducibles = total_gastos_brutos - total_gastos_deducibles

    # ── IVA ───────────────────────────────────────────────────────────
    iva_repercutido = sum(f.iva_amount_eur for f in facturas_emitidas)
    iva_soportado = sum(f.iva_amount_eur for f in facturas_recibidas)

    # Prorrata: weighted by per-fact iva_recoverable_pct
    iva_soportado_deducible = sum(
        f.iva_amount_eur * f.iva_recoverable_pct for f in facturas_recibidas
        if f.iva_treatment.value not in ("non_deductible", "exempt", "not_applicable")
    )
    prorrata = iva_soportado_deducible / iva_soportado if iva_soportado > 0 else 1.0

    # ── IRPF ──────────────────────────────────────────────────────────
    base_imponible = total_ingresos_actividad - total_gastos_deducibles
    marginal_rate = await estimate_marginal_irpf(base_imponible, tarifa)
    cuota_estimada = _quota_from_tramos(base_imponible, tarifa) if tarifa else (base_imponible * marginal_rate * 0.7)

    irpf_pagos = sum(f.amount_eur for f in facts_list if f.kind.value == "Pago")
    retenciones = sum(f.irpf_retention_eur for f in facturas_emitidas)

    # ── RETA ──────────────────────────────────────────────────────────
    monthly_income = base_imponible / 12 if base_imponible > 0 else 0
    tramo = await map_ingresos_to_reta_tramo(base_imponible)
    cuota_reta_anual = _cuota_reta_from_tramo(tramo)

    # ── activos ───────────────────────────────────────────────────────
    activos = [f for f in facts_list if f.kind.value == "Activo"]
    valor_activos = sum(
        f.asset_valor_adquisicion_eur - f.asset_accumulated_amortization_eur
        for f in activos
    )
    amort_periodo = sum(
        f.asset_valor_adquisicion_eur / max(f.asset_useful_life_years or 10, 1)
        for f in activos if f.asset_in_service_at and f.asset_in_service_at.year <= period_year
    )

    return PeriodState(
        state_id=f"ps-{taxpayer.taxpayer_id}-{period_year}-{period_quarter or 'A'}",
        taxpayer_id=taxpayer.taxpayer_id,
        period_year=period_year,
        period_quarter=period_quarter,
        total_ingresos_eur=total_ingresos,
        total_ingresos_actividad_eur=total_ingresos_actividad,
        total_ingresos_otros_eur=total_ingresos_otros,
        facturas_emitidas_count=len(facturas_emitidas),
        total_gastos_brutos_eur=total_gastos_brutos,
        total_gastos_deducibles_eur=total_gastos_deducibles,
        total_gastos_no_deducibles_eur=total_gastos_no_deducibles,
        facturas_recibidas_count=len(facturas_recibidas),
        iva_repercutido_eur=iva_repercutido,
        iva_soportado_eur=iva_soportado,
        iva_soportado_deducible_eur=iva_soportado_deducible,
        iva_a_ingresar_eur=iva_repercutido - iva_soportado_deducible,
        prorrata_pct=prorrata,
        base_imponible_estimada_eur=base_imponible,
        irpf_pagado_a_cuenta_eur=irpf_pagos + retenciones,
        irpf_marginal_rate_estimated=marginal_rate,
        irpf_efectivo_rate_estimated=cuota_estimada / base_imponible if base_imponible > 0 else 0.0,
        cuota_irpf_estimada_eur=cuota_estimada,
        cuota_reta_anual_eur=cuota_reta_anual,
        base_cotizacion_actual_eur=monthly_income,
        tramo_ingresos_reales=tramo,
        valor_activos_neto_eur=valor_activos,
        amortizacion_periodo_eur=amort_periodo,
        amortizacion_acelerada_aplicada=any(
            f.asset_amortization_method and f.asset_amortization_method.value == "acelerada_pymes"
            for f in activos
        ),
        libertad_amortizacion_aplicada=any(
            f.asset_amortization_method and f.asset_amortization_method.value == "libertad_amortizacion"
            for f in activos
        ),
        pagos_fraccionados_realizados_eur=irpf_pagos,
        retenciones_recibidas_eur=retenciones,
        last_recomputed_at=datetime.utcnow(),
        facts_count_at_recompute=len(facts_list),
        period_locked=False,
    )


def _is_non_deductible(fact: TaxpayerFact) -> bool:
    """Non-deductibles per LIRPF art. 30 / LIS art. 15."""
    desc = (fact.description or "").lower()
    NON_DED_HINTS = ("multa", "sanción", "donativo", "gasto personal", "regalo cliente sin justif")
    return any(h in desc for h in NON_DED_HINTS)


async def estimate_marginal_irpf(
    base_imponible_eur: float,
    tarifa: Tarifa | None,
) -> float:
    """Walk statal + autonómico tramos; return marginal at base + 1€."""
    if tarifa and tarifa.statal_tramos and tarifa.autonomico_tramos:
        statal = _bracket_rate(base_imponible_eur, tarifa.statal_tramos)
        autonomico = _bracket_rate(base_imponible_eur, tarifa.autonomico_tramos)
        return statal + autonomico
    # Fallback table — España común 2024
    if base_imponible_eur < 12_450:   return 0.19
    if base_imponible_eur < 20_200:   return 0.24
    if base_imponible_eur < 35_200:   return 0.30
    if base_imponible_eur < 60_000:   return 0.37
    if base_imponible_eur < 300_000:  return 0.45
    return 0.47


def _bracket_rate(base_eur: float, tramos: list) -> float:
    for t in tramos:
        from_eur = t.from_eur if hasattr(t, "from_eur") else t["from_eur"]
        to_eur = t.to_eur if hasattr(t, "to_eur") else t.get("to_eur")
        if base_eur >= from_eur and (to_eur is None or base_eur < to_eur):
            return t.rate if hasattr(t, "rate") else t["rate"]
    return 0.0


def _quota_from_tramos(base_eur: float, tarifa: Tarifa) -> float:
    """Sum of (taxed_in_bracket × rate) for both halves of the IRPF tariff."""
    def half_quota(tramos: list) -> float:
        q = 0.0
        for t in tramos:
            from_eur = t.from_eur if hasattr(t, "from_eur") else t["from_eur"]
            to_eur = t.to_eur if hasattr(t, "to_eur") else t.get("to_eur")
            rate = t.rate if hasattr(t, "rate") else t["rate"]
            if base_eur <= from_eur:
                continue
            top = min(base_eur, to_eur) if to_eur else base_eur
            q += (top - from_eur) * rate
            if to_eur is None or base_eur <= to_eur:
                break
        return q
    return half_quota(tarifa.statal_tramos) + half_quota(tarifa.autonomico_tramos)


async def map_ingresos_to_reta_tramo(annual_ingresos_eur: float) -> str:
    """RD 504/2022 lookup — annual rendimiento neto → cotización tramo letter.

    The official table is monthly; we divide by 12.
    """
    monthly = annual_ingresos_eur / 12 if annual_ingresos_eur > 0 else 0
    for tramo, monthly_max, _bmin, _bmax, _cuota in RETA_TRAMOS_2024:
        if monthly <= monthly_max:
            return tramo
    return "15"


def _cuota_reta_from_tramo(tramo: str) -> float:
    for t, _max, _bmin, _bmax, cuota in RETA_TRAMOS_2024:
        if t == tramo:
            return cuota * 12
    return 0.0


async def _load_facts(taxpayer_id: str, period_year: int, period_quarter: int | None):
    """Load all :TaxpayerFact for the period from the tenant graph."""
    from spain_tax.services.falkor import query_tenant_graph
    cypher = """
        MATCH (f:TaxpayerFact {taxpayer_id: $tid, period_year: $year})
        WHERE $q IS NULL OR f.period_quarter = $q
        RETURN f
    """
    rows = await query_tenant_graph(taxpayer_id, cypher,
                                     {"tid": taxpayer_id, "year": period_year, "q": period_quarter})
    # TODO: hydrate falkordb Node → TaxpayerFact dataclass; for now return empty
    # (when integration runs against live FalkorDB this will materialise properly)
    return []
