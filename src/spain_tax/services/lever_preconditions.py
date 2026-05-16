"""Lever preconditions — pure predicates evaluated by optimise_graph.

One function per :Lever.precondition_fn module path. Each is a pure
function `(taxpayer, period_state, facts, today) -> PreconditionResult`.

PreconditionResult.applicable: bool — does the lever apply at all
PreconditionResult.blockers: list[str] — human-readable reasons it doesn't
PreconditionResult.evidence: list[fact_id] — facts that satisfy the precondition

Property-tested in tests/unit/test_lever_preconditions.py against synthetic
TaxpayerFact fixtures.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from datetime import date
from typing import Iterable

from spain_tax.schema.taxpayer_fact import TaxpayerFact, Taxpayer
from spain_tax.schema.period_state import PeriodState


@dataclass(slots=True)
class PreconditionResult:
    applicable: bool
    blockers: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)


# ── LEVER.IVA.criterio_caja_opt_in ───────────────────────────────────
def criterio_caja_iva(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    today: date,
) -> PreconditionResult:
    """Applies if facturación < 2M€ AND clients pay slowly (else no benefit)."""
    facts = list(facts)
    blockers: list[str] = []
    evidence: list[str] = []

    if period_state.total_ingresos_eur > 2_000_000:
        blockers.append("facturación supera 2M€")
    if taxpayer.regimen_iva == "criterio_caja":
        blockers.append("ya está en criterio de caja")

    unpaid_value = sum(
        f.amount_eur - f.paid_amount_eur for f in facts
        if f.kind.value == "FacturaEmitida" and f.payment_status.value != "paid"
    )
    if period_state.total_ingresos_eur > 0 and unpaid_value < period_state.total_ingresos_eur * 0.05:
        blockers.append("clientes pagan al contado — beneficio < 5%")
    elif unpaid_value > 0:
        evidence = [f.fact_id for f in facts
                    if f.kind.value == "FacturaEmitida" and f.payment_status.value != "paid"]

    return PreconditionResult(applicable=not blockers, blockers=blockers, evidence=evidence)


# ── LEVER.IRPF.amortizacion_acelerada_PYMES ──────────────────────────
def amortizacion_acelerada_pymes(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    today: date,
) -> PreconditionResult:
    """Applies to PYMES (cifra de negocios < 10M€) with new-asset acquisitions."""
    facts = list(facts)
    blockers = []
    if period_state.total_ingresos_eur > 10_000_000:
        blockers.append("supera el umbral PYMES (10M€ cifra de negocios)")

    new_assets = [f for f in facts
                   if f.kind.value == "Activo"
                   and f.asset_in_service_at and f.asset_in_service_at.year == today.year]
    if not new_assets:
        blockers.append("no hay activos nuevos puestos en servicio este ejercicio")

    return PreconditionResult(applicable=not blockers, blockers=blockers,
                                evidence=[f.fact_id for f in new_assets])


# ── LEVER.IRPF.gastos_suministros_vivienda_30pct ──────────────────────
def gastos_suministros_vivienda_30pct(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    today: date,
) -> PreconditionResult:
    """Requires :Inmueble with es_vivienda_habitual=True + pct_afectacion>0."""
    facts = list(facts)
    inmuebles = [f for f in facts
                  if f.kind.value == "Inmueble"
                  and f.inmueble_es_vivienda_habitual
                  and f.inmueble_pct_afectacion > 0]
    if not inmuebles:
        return PreconditionResult(applicable=False,
                                    blockers=["no hay vivienda habitual con afectación parcial declarada"])
    return PreconditionResult(applicable=True,
                                evidence=[f.fact_id for f in inmuebles])


# ── LEVER.IRPF.vehiculo_uso_mixto ─────────────────────────────────────
def vehiculo_uso_mixto(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    today: date,
) -> PreconditionResult:
    facts = list(facts)
    vehicles = [f for f in facts if f.kind.value == "Vehiculo"]
    if not vehicles:
        return PreconditionResult(applicable=False, blockers=["no :Vehiculo declarado"])
    return PreconditionResult(applicable=True,
                                evidence=[v.fact_id for v in vehicles])


# ── LEVER.RETA.tarifa_plana ───────────────────────────────────────────
def tarifa_plana_reta(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    today: date,
) -> PreconditionResult:
    facts = list(facts)
    altas = [f for f in facts if f.kind.value == "Empleado" and f.empleado_alta_at]
    if not altas:
        return PreconditionResult(applicable=False,
                                    blockers=["sin fecha de alta RETA registrada"])
    months_since = max(
        (today.year - a.empleado_alta_at.year) * 12 + (today.month - a.empleado_alta_at.month)
        for a in altas
    )
    if months_since > 12:
        return PreconditionResult(applicable=False,
                                    blockers=[f"alta hace {months_since} meses (límite 12)"])
    return PreconditionResult(applicable=True,
                                evidence=[a.fact_id for a in altas])


# ── LEVER.IRPF.gastos_dificil_justificacion_simplif ──────────────────
def gastos_dificil_justificacion_simplif(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    today: date,
) -> PreconditionResult:
    if taxpayer.regimen_irpf != "estim_directa_simplif":
        return PreconditionResult(applicable=False,
                                    blockers=["solo aplicable en estim. directa simplificada"])
    return PreconditionResult(applicable=True)


# ── LEVER.ENTIDAD.transformacion_a_SLU ────────────────────────────────
def transformacion_a_slu(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    today: date,
) -> PreconditionResult:
    if taxpayer.entity_type != "autonomo":
        return PreconditionResult(applicable=False,
                                    blockers=["ya no es persona física en estim. directa"])
    if period_state.base_imponible_estimada_eur < 50_000:
        return PreconditionResult(applicable=False,
                                    blockers=["beneficio anual < 50K€ — el coste fijo SLU no compensa"])
    return PreconditionResult(applicable=True)


# ── LEVER.ENTIDAD.comunidad_bienes_split_income ──────────────────────
def comunidad_bienes_split_income(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    today: date,
) -> PreconditionResult:
    if period_state.base_imponible_estimada_eur < 30_000:
        return PreconditionResult(applicable=False,
                                    blockers=["beneficio < 30K€ — progresividad ya plana"])
    # Cannot detect spouse-participates from current schema; precondition is
    # only "potentially applicable" — operator confirms.
    return PreconditionResult(applicable=True,
                                blockers=["requiere verificar que el cónyuge aporta trabajo o capital reales"])


# ── LEVER.RETA.cambio_base_cotizacion ────────────────────────────────
def cambio_base_cotizacion_reta(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    today: date,
) -> PreconditionResult:
    return PreconditionResult(applicable=True)   # always available; up to 6 changes/year


# ── LEVER.IRPF.libertad_amortizacion_creacion_empleo ─────────────────
def libertad_amortizacion_creacion_empleo(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    today: date,
) -> PreconditionResult:
    facts = list(facts)
    blockers = []
    if period_state.total_ingresos_eur > 10_000_000:
        blockers.append("supera el umbral PYMES")
    new_assets = [f for f in facts
                   if f.kind.value == "Activo"
                   and f.asset_in_service_at and f.asset_in_service_at.year == today.year]
    if not new_assets:
        blockers.append("no hay activos nuevos en el ejercicio")

    employees = [f for f in facts if f.kind.value == "Empleado" and f.empleado_alta_at
                  and f.empleado_alta_at.year == today.year]
    if not employees:
        blockers.append("no hay altas de empleados en el ejercicio (requisito creación de empleo)")

    return PreconditionResult(applicable=not blockers, blockers=blockers,
                                evidence=[f.fact_id for f in new_assets + employees])


# ── LEVER.IRPF.criterio_caja_actividad_economica ─────────────────────
def criterio_caja_actividad_economica(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    today: date,
) -> PreconditionResult:
    if taxpayer.regimen_irpf != "estim_directa_simplif":
        return PreconditionResult(applicable=False,
                                    blockers=["criterio de caja IRPF solo en estim. directa simplificada"])
    return PreconditionResult(applicable=True)


# ── LEVER.IRPF.dietas_manutencion_diaria ─────────────────────────────
def dietas_manutencion_diaria(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    today: date,
) -> PreconditionResult:
    return PreconditionResult(applicable=True)   # always potentially applicable
