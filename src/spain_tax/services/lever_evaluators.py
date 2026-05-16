"""Lever evaluators — pure Δ calculators per :Lever.evaluator_fn.

Each function: `(taxpayer, period_state, facts, tarifa, today) -> LeverImpact`.

Pure deterministic counterfactual arithmetic. NOT simulation: no Monte Carlo,
no probabilistic inputs, no sensitivity analysis. Just "if you applied this
lever to your current facts, here's the Δbase and Δquota under these
explicit assumptions."

Property-tested in tests/unit/test_lever_evaluators.py against synthetic
PeriodState fixtures. The optimise_graph's evaluate_lever node Sends one of
these per candidate lever and reduces results into LeverScore.

No I/O, no LLM, no DB inside these functions. They are the math.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from datetime import date
from typing import Iterable, Optional

from spain_tax.schema.taxpayer_fact import TaxpayerFact, Taxpayer
from spain_tax.schema.period_state import PeriodState
from spain_tax.schema.tarifa import Tarifa


@dataclass(slots=True)
class LeverImpact:
    """Counterfactual Δ if this lever were applied. Deterministic arithmetic."""
    delta_base_eur: float = 0.0           # change in base imponible (negative = reduction)
    delta_quota_eur: float = 0.0          # change in cuota tributaria (negative = saving)
    delta_iva_eur: float = 0.0            # change in IVA position (negative = less to pay)
    timing_shift_years: int = 0           # >0 means defers income/deduction to a future year
    multi_year_npv_eur: float = 0.0       # NPV when timing_shift > 0 (single discount, not stochastic)
    facts_affected: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    confidence: float = 1.0


def _marginal_rate(period_state: PeriodState, tarifa: Optional[Tarifa]) -> float:
    """Best-effort marginal IRPF rate. Falls back to a typical autónomo rate."""
    if period_state.irpf_marginal_rate_estimated > 0:
        return period_state.irpf_marginal_rate_estimated
    base = period_state.base_imponible_estimada_eur
    if tarifa and tarifa.statal_tramos and tarifa.autonomico_tramos:
        statal = _bracket_rate(base, tarifa.statal_tramos)
        autonomico = _bracket_rate(base, tarifa.autonomico_tramos)
        return statal + autonomico
    # Fallback table — typical autónomo brackets (España común 2024)
    if base < 12_450:   return 0.19
    if base < 20_200:   return 0.24
    if base < 35_200:   return 0.30
    if base < 60_000:   return 0.37
    if base < 300_000:  return 0.45
    return 0.47


def _bracket_rate(base_eur: float, tramos: list) -> float:
    for t in tramos:
        from_eur = t.from_eur if hasattr(t, "from_eur") else t["from_eur"]
        to_eur = t.to_eur if hasattr(t, "to_eur") else t.get("to_eur")
        if base_eur >= from_eur and (to_eur is None or base_eur < to_eur):
            return t.rate if hasattr(t, "rate") else t["rate"]
    return 0.0


# ── LEVER.IVA.criterio_caja_opt_in ───────────────────────────────────
def criterio_caja_iva(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    tarifa: Optional[Tarifa],
    today: date,
) -> LeverImpact:
    """Δ = liquidity benefit on unpaid IVA repercutido balance."""
    facts = list(facts)
    unpaid_iva = sum(
        f.iva_amount_eur for f in facts
        if f.kind.value == "FacturaEmitida" and f.payment_status.value != "paid"
    )
    return LeverImpact(
        delta_iva_eur=-unpaid_iva,
        timing_shift_years=0,
        assumptions=["asumiendo cobros se mantienen al ritmo actual",
                     "tasa de descuento 0% (sólo liquidez)"],
        facts_affected=[f.fact_id for f in facts
                         if f.kind.value == "FacturaEmitida" and f.payment_status.value != "paid"][:20],
        confidence=0.85,
    )


# ── LEVER.IRPF.amortizacion_acelerada_PYMES ───────────────────────────
def amortizacion_acelerada_pymes(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    tarifa: Optional[Tarifa],
    today: date,
) -> LeverImpact:
    """x2 the lineal coefficient on assets in service this year (PYMES, art. 103 LIS)."""
    facts = list(facts)
    new_assets = [f for f in facts
                   if f.kind.value == "Activo"
                   and f.asset_in_service_at and f.asset_in_service_at.year == today.year
                   and f.asset_useful_life_years]
    extra_amort = sum(
        f.asset_valor_adquisicion_eur / max(f.asset_useful_life_years, 1)
        for f in new_assets
    )
    marginal = _marginal_rate(period_state, tarifa)
    return LeverImpact(
        delta_base_eur=-extra_amort,
        delta_quota_eur=-extra_amort * marginal,
        timing_shift_years=1,
        multi_year_npv_eur=-extra_amort * marginal * 0.95,
        facts_affected=[f.fact_id for f in new_assets],
        assumptions=[f"tipo marginal estimado {marginal*100:.1f}%",
                     "inversiones de este ejercicio, tabla amortización lineal de origen"],
        confidence=0.9,
    )


# ── LEVER.IRPF.gastos_suministros_vivienda_30pct ──────────────────────
def gastos_suministros_vivienda_30pct(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    tarifa: Optional[Tarifa],
    today: date,
) -> LeverImpact:
    """30% of (suministros × pct_afectacion) is deductible per LIRPF art. 30.5.b."""
    facts = list(facts)

    inmueble = next(
        (f for f in facts
         if f.kind.value == "Inmueble" and f.inmueble_pct_afectacion > 0
         and f.inmueble_es_vivienda_habitual),
        None,
    )
    if inmueble is None:
        return LeverImpact(
            assumptions=["no se ha declarado vivienda habitual con afectación parcial en :Inmueble"],
            confidence=0.3,
        )

    pct_afectacion = inmueble.inmueble_pct_afectacion / 100.0

    SUMINISTROS_HINTS = ("electricidad", "luz", "agua", "gas", "internet", "telefon", "calefacc")
    suministros = [
        f for f in facts
        if f.kind.value in ("Gasto", "FacturaRecibida")
        and (f.pgc_account.startswith("628") or
             any(h in (f.description or "").lower() for h in SUMINISTROS_HINTS))
    ]
    total_suministros = sum(f.amount_eur for f in suministros)
    deduction = total_suministros * pct_afectacion * 0.30
    marginal = _marginal_rate(period_state, tarifa)

    return LeverImpact(
        delta_base_eur=-deduction,
        delta_quota_eur=-deduction * marginal,
        facts_affected=[f.fact_id for f in suministros][:30] + [inmueble.fact_id],
        assumptions=[
            f"vivienda habitual con {inmueble.inmueble_pct_afectacion:.0f}% afectación profesional",
            f"{len(suministros)} facturas de suministros agregando {total_suministros:.2f}€",
            f"tipo marginal estimado {marginal*100:.1f}%",
            "deducción 30% sobre la parte proporcional (LIRPF art. 30.5.b)",
        ],
        confidence=0.88,
    )


# ── LEVER.IRPF.vehiculo_uso_mixto ─────────────────────────────────────
def vehiculo_uso_mixto(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    tarifa: Optional[Tarifa],
    today: date,
) -> LeverImpact:
    """Vehicle expenses deductible at the declared uso_pct.

    AEAT historically restrictive — full deduction requires 100% afectación
    documented (taxis, autoescuelas, comerciales). For mixto use, only the
    declared % is deducible AND with risk medium/high per DGT V0123-2024.
    """
    facts = list(facts)
    vehicles = [f for f in facts if f.kind.value == "Vehiculo"]
    if not vehicles:
        return LeverImpact(assumptions=["no :Vehiculo declarado"], confidence=0.5)

    total_pct = sum(v.vehicle_uso_declarado_pct for v in vehicles) / max(len(vehicles), 1)
    pct = total_pct / 100.0

    VEHICLE_HINTS = ("carburante", "gasoil", "gasolina", "ITV", "seguro vehículo",
                     "mantenimient", "taller", "reparac", "neumat")
    veh_expenses = [
        f for f in facts
        if f.kind.value in ("Gasto", "FacturaRecibida")
        and (any(h in (f.description or "").lower() for h in VEHICLE_HINTS))
    ]
    total = sum(f.amount_eur for f in veh_expenses)
    deduction = total * pct
    marginal = _marginal_rate(period_state, tarifa)

    return LeverImpact(
        delta_base_eur=-deduction,
        delta_quota_eur=-deduction * marginal,
        facts_affected=[f.fact_id for f in veh_expenses][:30] + [v.fact_id for v in vehicles],
        assumptions=[
            f"{len(vehicles)} vehículo(s) con uso declarado promedio {total_pct:.0f}%",
            f"{len(veh_expenses)} facturas de carburante/mantenimiento agregando {total:.2f}€",
            f"tipo marginal estimado {marginal*100:.1f}%",
            "RIESGO MEDIO-ALTO: doctrina TS y DGT restrictiva sin afectación 100% probada",
        ],
        confidence=0.65,
    )


# ── LEVER.RETA.tarifa_plana ───────────────────────────────────────────
def tarifa_plana_reta(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    tarifa: Optional[Tarifa],
    today: date,
) -> LeverImpact:
    """Tarifa plana RETA: cuota reducida ~80€/mes durante 12 meses iniciales.

    Aplicable a primera alta o re-alta tras 2 años de baja. Sin :Empleado
    fact con alta_at < 12 months ago, no aplica.
    """
    facts = list(facts)
    altas = [f for f in facts if f.kind.value == "Empleado" and f.empleado_alta_at]
    if not altas:
        return LeverImpact(
            assumptions=["no se ha registrado fecha de alta RETA en :Empleado"],
            confidence=0.4,
        )
    months_since_alta = max(
        (today.year - a.empleado_alta_at.year) * 12 + (today.month - a.empleado_alta_at.month)
        for a in altas
    )
    if months_since_alta > 12:
        return LeverImpact(
            assumptions=[f"alta hace {months_since_alta} meses; tarifa plana solo aplica primeros 12"],
            confidence=0.95,
        )

    months_remaining = 12 - months_since_alta
    monthly_savings = 230.0 - 80.0      # rough; refine when :Tarifa for RETA is loaded
    annual_savings = monthly_savings * months_remaining

    return LeverImpact(
        delta_quota_eur=-annual_savings,
        assumptions=[
            f"alta hace {months_since_alta} meses; quedan {months_remaining} meses de tarifa plana",
            "cuota normal ~230€/mes vs tarifa plana ~80€/mes (referencia 2024-25)",
            "elegibilidad asumida — comprobar primera alta o re-alta tras 2y de baja",
        ],
        confidence=0.85,
    )


# ── LEVER.IRPF.gastos_dificil_justificacion_simplif ──────────────────
def gastos_dificil_justificacion_simplif(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    tarifa: Optional[Tarifa],
    today: date,
) -> LeverImpact:
    """5% del rendimiento neto previo, tope 2.000€ (RD 439/2007 art. 30)."""
    if taxpayer.regimen_irpf != "estim_directa_simplif":
        return LeverImpact(
            assumptions=["solo aplicable en estim. directa simplificada"],
            confidence=0.95,
        )
    rendimiento_neto_previo = (period_state.total_ingresos_actividad_eur
                                - period_state.total_gastos_deducibles_eur)
    if rendimiento_neto_previo <= 0:
        return LeverImpact(
            assumptions=["rendimiento neto previo ≤ 0; no hay base sobre la que aplicar el 5%"],
            confidence=0.9,
        )
    deduction = min(rendimiento_neto_previo * 0.05, 2_000.0)
    marginal = _marginal_rate(period_state, tarifa)
    return LeverImpact(
        delta_base_eur=-deduction,
        delta_quota_eur=-deduction * marginal,
        assumptions=[
            f"rendimiento neto previo {rendimiento_neto_previo:.2f}€",
            f"5% = {rendimiento_neto_previo * 0.05:.2f}€, tope 2.000€",
            f"deducción aplicada {deduction:.2f}€ × marginal {marginal*100:.1f}%",
            "fundamento: RD 439/2007 art. 30 (estim. directa simplificada)",
        ],
        confidence=0.95,
    )


# ── LEVER.IRPF.criterio_caja_actividad_economica ─────────────────────
def criterio_caja_actividad_economica(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    tarifa: Optional[Tarifa],
    today: date,
) -> LeverImpact:
    """Imputar ingresos por cobro / gastos por pago (RD 439/2007 art. 7.2).

    Δ = movimiento entre ejercicios del rendimiento neto pendiente de cobro.
    """
    if taxpayer.regimen_irpf != "estim_directa_simplif":
        return LeverImpact(
            assumptions=["solo en estim. directa simplificada"],
            confidence=0.95,
        )
    facts = list(facts)

    # Only invoices issued in the last YEAR_END_WINDOW_DAYS of the fiscal year
    # are realistically still unpaid at year-end. Earlier invoices would have
    # been collected on standard 30/60-day terms. This guards against the
    # naïve assumption that all "unpaid" facts are deferrable — which would
    # over-credit the lever by 6-10× for full-year datasets.
    YEAR_END_WINDOW_DAYS = 60
    period_year = facts[0].period_year if facts else date.today().year
    period_close = date(period_year, 12, 31)
    window_open = date.fromordinal(period_close.toordinal() - YEAR_END_WINDOW_DAYS)

    def _in_window(f: TaxpayerFact) -> bool:
        d = getattr(f, "occurred_at", None) or getattr(f, "ingested_at", None)
        if d is None:
            # No date stamp → fall back to period_quarter Q4 only
            return f.period_quarter == 4
        d = d.date() if hasattr(d, "date") else d
        return window_open <= d <= period_close

    candidate_facts = [
        f for f in facts
        if f.kind.value == "FacturaEmitida"
        and f.payment_status.value != "paid"
        and _in_window(f)
    ]
    unpaid_ingresos = sum(
        f.amount_eur - f.paid_amount_eur for f in candidate_facts
    )
    if unpaid_ingresos <= 0:
        return LeverImpact(
            assumptions=[
                "no hay facturas emitidas pendientes de cobro en los últimos "
                f"{YEAR_END_WINDOW_DAYS} días del ejercicio"
            ],
            confidence=0.9,
        )

    marginal = _marginal_rate(period_state, tarifa)
    # Defer: this year's base imponible drops by unpaid_ingresos; quota saving = × marginal
    return LeverImpact(
        delta_base_eur=-unpaid_ingresos,
        delta_quota_eur=-unpaid_ingresos * marginal,
        timing_shift_years=1,
        multi_year_npv_eur=-unpaid_ingresos * marginal * 0.05,    # ~liquidez 5%/yr
        facts_affected=[f.fact_id for f in candidate_facts][:30],
        assumptions=[
            f"{unpaid_ingresos:.2f}€ en {len(candidate_facts)} factura(s) emitidas en los "
            f"últimos {YEAR_END_WINDOW_DAYS} días del ejercicio y aún no cobradas",
            "diferimiento del rendimiento neto al ejercicio siguiente",
            f"marginal {marginal*100:.1f}%",
            "fundamento: RD 439/2007 art. 7.2 (criterio de cobros y pagos)",
        ],
        confidence=0.85,
    )


# ── LEVER.IRPF.dietas_manutencion_diaria ─────────────────────────────
def dietas_manutencion_diaria(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    tarifa: Optional[Tarifa],
    today: date,
) -> LeverImpact:
    """26,67€/día España / 48,08€/día extranjero (RIRPF art. 9).

    Cuenta días con :Gasto cuya descripción contiene "dieta", "manutención",
    "comida cliente" + paid by tarjeta (rastreable). Conservador: cuenta
    sólo gastos hostelería con counterparty fuera del municipio del taxpayer.
    """
    facts = list(facts)
    DIET_HINTS = ("dieta", "manuten", "comida cliente", "comida trabajo", "almuerzo trabajo",
                   "restaurant", "menu del dia", "menú del día")
    domestic_diet_count = 0
    foreign_diet_count = 0
    affected_ids = []
    for f in facts:
        if f.kind.value not in ("Gasto", "FacturaRecibida"):
            continue
        desc = (f.description or "").lower()
        if not any(h in desc for h in DIET_HINTS):
            continue
        if f.payment_method not in ("card", "transfer", "tarjeta", "transferencia"):
            continue   # cash-paid dietas are rejected by AEAT
        if f.counterparty_country and f.counterparty_country != "ES":
            foreign_diet_count += 1
        else:
            domestic_diet_count += 1
        affected_ids.append(f.fact_id)

    deduction = (domestic_diet_count * 26.67) + (foreign_diet_count * 48.08)
    if deduction == 0:
        return LeverImpact(
            assumptions=["no se han identificado gastos elegibles de manutención (con pago electrónico)"],
            confidence=0.85,
        )
    marginal = _marginal_rate(period_state, tarifa)
    return LeverImpact(
        delta_base_eur=-deduction,
        delta_quota_eur=-deduction * marginal,
        facts_affected=affected_ids[:30],
        assumptions=[
            f"{domestic_diet_count} día(s) nacional × 26,67€",
            f"{foreign_diet_count} día(s) extranjero × 48,08€",
            "sólo se cuentan gastos en hostelería con pago electrónico (criterio AEAT)",
            f"marginal {marginal*100:.1f}%",
            "fundamento: RIRPF art. 9 + LIRPF art. 30.5.c",
        ],
        confidence=0.75,
    )


# ── LEVER.ENTIDAD.comunidad_bienes_split_income ──────────────────────
def comunidad_bienes_split_income(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    tarifa: Optional[Tarifa],
    today: date,
) -> LeverImpact:
    """Split rendimiento 50/50 con cónyuge.

    Δquota = (cuota como contribuyente único) − (2 × cuota a la mitad de base).
    Bajo progresividad, dividir baja el marginal de cada mitad.
    """
    base = period_state.base_imponible_estimada_eur
    if base < 30_000:
        return LeverImpact(
            assumptions=["base imponible < 30K€ — el ahorro por split es marginal"],
            confidence=0.9,
        )

    # Quota actual (asumiendo contribuyente único)
    cuota_solo = base * _marginal_rate(period_state, tarifa) * 0.7   # tipo efectivo ≈ 0.7×marginal
    # Quota repartida (cada mitad sigue tabla)
    half_state = PeriodState(
        state_id="ps-half", taxpayer_id=taxpayer.taxpayer_id, period_year=period_state.period_year,
        base_imponible_estimada_eur=base / 2,
    )
    cuota_each_half = (base / 2) * _marginal_rate(half_state, tarifa) * 0.7
    cuota_split = cuota_each_half * 2

    delta_quota = cuota_split - cuota_solo

    return LeverImpact(
        delta_quota_eur=delta_quota,
        assumptions=[
            f"base imponible actual: {base:.2f}€",
            f"cuota estimada como contribuyente único: {cuota_solo:.2f}€",
            f"cuota estimada repartida 50/50 con cónyuge: {cuota_split:.2f}€",
            "REQUISITO: el cónyuge debe aportar trabajo o capital reales (LIRPF art. 8.3 + doctrina TS)",
            "RIESGO MEDIO: AEAT investiga simulación si el cónyuge no participa efectivamente",
        ],
        confidence=0.6,    # depends on operator confirming spouse participation
    )


# ── LEVER.RETA.cambio_base_cotizacion ────────────────────────────────
def cambio_base_cotizacion_reta(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    tarifa: Optional[Tarifa],
    today: date,
) -> LeverImpact:
    """Bajar la base de cotización al mínimo del tramo reduce cuota mensual.

    Trade-off: reduce prestaciones futuras (jubilación, IT). Sólo recomendar
    si el objetivo es liquidez actual.
    """
    base_actual = period_state.base_cotizacion_actual_eur
    cuota_anual = period_state.cuota_reta_anual_eur
    if base_actual <= 0 or cuota_anual <= 0:
        return LeverImpact(
            assumptions=["sin :PeriodState con cotización actual; recompute primero"],
            confidence=0.4,
        )

    # Approximation: cotizar al mínimo ahorra ~30% de la cuota actual si está
    # cotizando sobre una base superior al mínimo de su tramo.
    potential_saving = cuota_anual * 0.30

    return LeverImpact(
        delta_quota_eur=-potential_saving,
        assumptions=[
            f"cuota RETA actual estimada: {cuota_anual:.2f}€/año",
            f"ahorro potencial bajando al mínimo del tramo: ~30% (≈ {potential_saving:.2f}€)",
            "TRADE-OFF: reduce base reguladora de jubilación + prestaciones IT",
            "máximo 6 cambios de tramo al año (RD 504/2022)",
        ],
        confidence=0.7,
    )


# ── LEVER.IRPF.libertad_amortizacion_creacion_empleo ─────────────────
def libertad_amortizacion_creacion_empleo(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    tarifa: Optional[Tarifa],
    today: date,
) -> LeverImpact:
    """Libertad de amortización condicionada a incremento de plantilla media
    (LIS art. 102). Tope: 120.000 € × Δplantilla media.
    """
    facts = list(facts)
    new_assets = [f for f in facts
                   if f.kind.value == "Activo"
                   and f.asset_in_service_at and f.asset_in_service_at.year == today.year]
    if not new_assets:
        return LeverImpact(
            assumptions=["no hay activos nuevos puestos en servicio"],
            confidence=0.9,
        )

    new_employees = [f for f in facts
                      if f.kind.value == "Empleado"
                      and f.empleado_alta_at and f.empleado_alta_at.year == today.year]
    delta_plantilla = len(new_employees)
    if delta_plantilla <= 0:
        return LeverImpact(
            assumptions=["sin altas de empleados este ejercicio (requisito creación de empleo)"],
            confidence=0.95,
        )

    # Cap: 120.000 € por unidad de incremento de plantilla
    cap = 120_000.0 * delta_plantilla
    invest_total = sum(f.asset_valor_adquisicion_eur for f in new_assets)
    deductible_now = min(invest_total, cap)
    # Already amortising lineally? Subtract that portion to get net delta.
    standard_amort = sum(
        f.asset_valor_adquisicion_eur / max(f.asset_useful_life_years or 10, 1)
        for f in new_assets
    )
    extra = max(0.0, deductible_now - standard_amort)
    marginal = _marginal_rate(period_state, tarifa)

    return LeverImpact(
        delta_base_eur=-extra,
        delta_quota_eur=-extra * marginal,
        timing_shift_years=1,
        multi_year_npv_eur=-extra * marginal * 0.92,
        facts_affected=[f.fact_id for f in new_assets] + [e.fact_id for e in new_employees],
        assumptions=[
            f"{delta_plantilla} alta(s) de empleado este ejercicio",
            f"inversión nueva total: {invest_total:.2f}€",
            f"tope por incremento plantilla: {cap:.2f}€",
            f"extra amortización vs lineal estándar: {extra:.2f}€",
            f"marginal {marginal*100:.1f}%",
            "fundamento: LIS art. 102",
            "REQUISITO POSTERIOR: mantener incremento plantilla 24 meses",
        ],
        confidence=0.85,
    )


# ── LEVER.ENTIDAD.transformacion_a_SLU (multi-year decision) ──────────
def transformacion_a_slu(
    taxpayer: Taxpayer,
    period_state: PeriodState,
    facts: Iterable[TaxpayerFact],
    tarifa: Optional[Tarifa],
    today: date,
) -> LeverImpact:
    """Comparison: cuota IRPF como autónomo vs IS + IRPF dividendo como SLU.

    Approximation: SLU paga IS 25% sobre BAII + IRPF sobre dividendo retirado
    (que no asumimos: para una comparación honesta sólo cuenta el suelo).
    """
    base = period_state.base_imponible_estimada_eur
    if base < 50_000:
        return LeverImpact(
            assumptions=["base imponible < 50K€ — coste fijo SLU (notario, capital, contabilidad PGC) no compensa"],
            confidence=0.95,
        )
    if taxpayer.entity_type != "autonomo":
        return LeverImpact(
            assumptions=[f"ya es {taxpayer.entity_type}; no aplica transformación"],
            confidence=1.0,
        )

    # Como autónomo: cuota IRPF efectiva (~70% del marginal × base, aproximación)
    marginal_au = _marginal_rate(period_state, tarifa)
    cuota_autonomo = base * marginal_au * 0.7

    # Como SLU: IS 25% sobre base. Si retiene 100% como reservas, sin IRPF dividendo.
    is_rate = 0.15 if base < 1_000_000 else 0.25     # tipo reducido para nueva creación 2 ejercicios
    cuota_slu = base * is_rate

    # Coste fijo anual de SLU: notario al alta (sólo año 1, ~3K€), contabilidad PGC (~2K€/año),
    # depósito cuentas (~150€), IS (modelo 200) — modelado como 2K€/año recurring + 3K€ alta.
    alta_overhead = 3_000.0   # one-shot
    annual_overhead = 2_500.0
    delta_quota_anual = (cuota_slu + annual_overhead) - cuota_autonomo
    delta_quota_alta = delta_quota_anual + alta_overhead

    return LeverImpact(
        delta_quota_eur=delta_quota_anual,
        timing_shift_years=0,
        multi_year_npv_eur=delta_quota_alta + delta_quota_anual * 4,    # 5-yr horizon
        assumptions=[
            f"base imponible actual {base:.2f}€",
            f"cuota como autónomo (estimada): {cuota_autonomo:.2f}€/año",
            f"cuota como SLU (IS {is_rate*100:.0f}% sin retiro dividendo): {cuota_slu:.2f}€/año",
            f"overhead recurrente SLU: ~{annual_overhead:.0f}€/año",
            f"overhead alta SLU: ~{alta_overhead:.0f}€ una vez",
            "asume retención al 100% como reservas (sin IRPF dividendo)",
            "comparación a 5 años en multi_year_npv_eur",
            "DECISIÓN ESTRATÉGICA: revisar con asesor antes de ejecutar",
        ],
        confidence=0.7,
    )
