"""Property tests for lever evaluators.

Real-app discipline: every evaluator that ships with v1 has a property test.
Evaluators are pure functions over (taxpayer, period_state, facts, tarifa, today)
returning LeverImpact — easy to test against synthetic fixtures.

Run: pytest tests/unit/test_lever_evaluators.py
"""

from __future__ import annotations
from datetime import date, datetime
import uuid

# pytest-optional: tests work under both pytest and the unified runner.
try:
    import pytest
except ImportError:
    class _Approx:
        def __init__(self, v, tol=0.01):
            self.v = v
            self.tol = tol
        def __eq__(self, other):
            try:
                return abs(self.v - other) <= self.tol
            except Exception:
                return False
        def __repr__(self):
            return f"~{self.v}"
    class _PytestStub:
        def fixture(self, fn=None, **_kw):
            if fn is None:
                return lambda f: f
            return fn
        def approx(self, value, rel=None, abs=None):
            return _Approx(value, tol=(abs if abs else 0.01))
    pytest = _PytestStub()

from spain_tax.schema.taxpayer_fact import TaxpayerFact, Taxpayer
from spain_tax.schema.period_state import PeriodState
from spain_tax.schema.enums import (
    FactKind, FactSource, PaymentStatus, IVATreatment,
    CounterpartyRelationship, AmortizationMethod,
)
from spain_tax.services.lever_evaluators import (
    LeverImpact,
    criterio_caja_iva,
    amortizacion_acelerada_pymes,
    gastos_suministros_vivienda_30pct,
    vehiculo_uso_mixto,
    tarifa_plana_reta,
)


# ── fixtures ──────────────────────────────────────────────────────────
@pytest.fixture
def taxpayer():
    return Taxpayer(
        taxpayer_id="tp-test-001",
        nif="00000000T",
        display_name="Test Autónomo",
        fiscal_residence_ccaa="MAD",
        entity_type="autonomo",
        regimen_irpf="estim_directa",
        regimen_iva="general",
        onboarded_at=datetime(2024, 1, 1),
    )


@pytest.fixture
def period_state_30k():
    """Period with base imponible 30K → marginal 30% per fallback table."""
    return PeriodState(
        state_id="ps-001",
        taxpayer_id="tp-test-001",
        period_year=2024,
        total_ingresos_eur=40_000,
        total_gastos_deducibles_eur=10_000,
        base_imponible_estimada_eur=30_000,
        irpf_marginal_rate_estimated=0.0,   # forces fallback table → 0.30
    )


def _factura_emitida(amount=1000.0, paid=True, iva=210.0):
    return TaxpayerFact(
        fact_id=str(uuid.uuid4()),
        taxpayer_id="tp-test-001",
        kind=FactKind.FACTURA_EMITIDA,
        source=FactSource.HOLDED,
        period_year=2024,
        amount_eur=amount,
        iva_amount_eur=iva,
        iva_rate=0.21,
        payment_status=PaymentStatus.PAID if paid else PaymentStatus.UNPAID,
        paid_amount_eur=amount if paid else 0.0,
    )


# ── criterio_caja_iva ─────────────────────────────────────────────────
def test_criterio_caja_iva_zero_when_all_paid(taxpayer, period_state_30k):
    facts = [_factura_emitida(1000, paid=True), _factura_emitida(2000, paid=True)]
    impact = criterio_caja_iva(taxpayer, period_state_30k, facts, None, date(2024, 6, 15))
    assert impact.delta_iva_eur == 0
    assert impact.confidence == 0.85


def test_criterio_caja_iva_negative_when_unpaid(taxpayer, period_state_30k):
    facts = [
        _factura_emitida(1000, paid=False, iva=210),
        _factura_emitida(2000, paid=True, iva=420),
        _factura_emitida(500, paid=False, iva=105),
    ]
    impact = criterio_caja_iva(taxpayer, period_state_30k, facts, None, date(2024, 6, 15))
    # Unpaid IVA = 210 + 105 = 315; defer benefit = -315
    assert impact.delta_iva_eur == -315
    assert len(impact.facts_affected) == 2


# ── amortizacion_acelerada_pymes ──────────────────────────────────────
def test_amortizacion_acelerada_zero_no_assets(taxpayer, period_state_30k):
    impact = amortizacion_acelerada_pymes(taxpayer, period_state_30k, [], None, date(2024, 6, 15))
    assert impact.delta_base_eur == 0
    assert impact.delta_quota_eur == 0


def test_amortizacion_acelerada_doubles_lineal(taxpayer, period_state_30k):
    asset = TaxpayerFact(
        fact_id=str(uuid.uuid4()),
        taxpayer_id="tp-test-001",
        kind=FactKind.ACTIVO,
        source=FactSource.HOLDED,
        period_year=2024,
        amount_eur=10_000,
        asset_valor_adquisicion_eur=10_000,
        asset_useful_life_years=10,           # lineal = 1000/yr; PYMES x2 = 2000/yr
        asset_in_service_at=date(2024, 3, 1),
        asset_amortization_method=AmortizationMethod.ACELERADA_PYMES,
    )
    impact = amortizacion_acelerada_pymes(taxpayer, period_state_30k, [asset], None, date(2024, 6, 15))
    # extra amort over the standard lineal = 1000; @ marginal 0.30 = -300
    assert impact.delta_base_eur == -1000
    assert impact.delta_quota_eur == pytest.approx(-300.0)
    assert impact.timing_shift_years == 1


# ── gastos_suministros_vivienda_30pct ─────────────────────────────────
def test_suministros_no_deduction_without_inmueble(taxpayer, period_state_30k):
    impact = gastos_suministros_vivienda_30pct(taxpayer, period_state_30k, [], None, date(2024, 6, 15))
    assert impact.delta_base_eur == 0
    assert "no se ha declarado vivienda" in impact.assumptions[0]


def test_suministros_30pct_calc(taxpayer, period_state_30k):
    inmueble = TaxpayerFact(
        fact_id=str(uuid.uuid4()),
        taxpayer_id="tp-test-001",
        kind=FactKind.INMUEBLE,
        source=FactSource.MANUAL,
        period_year=2024,
        amount_eur=0,
        inmueble_m2_totales=100,
        inmueble_m2_afectos=20,
        inmueble_pct_afectacion=20.0,
        inmueble_es_vivienda_habitual=True,
    )
    luz = TaxpayerFact(
        fact_id=str(uuid.uuid4()),
        taxpayer_id="tp-test-001",
        kind=FactKind.GASTO,
        source=FactSource.HOLDED,
        period_year=2024,
        amount_eur=1000,
        description="Factura Iberdrola electricidad",
    )
    internet = TaxpayerFact(
        fact_id=str(uuid.uuid4()),
        taxpayer_id="tp-test-001",
        kind=FactKind.GASTO,
        source=FactSource.HOLDED,
        period_year=2024,
        amount_eur=500,
        description="Movistar internet",
    )
    impact = gastos_suministros_vivienda_30pct(
        taxpayer, period_state_30k, [inmueble, luz, internet], None, date(2024, 6, 15),
    )
    # 1500 * 0.20 * 0.30 = 90 € deducible → @ marginal 0.30 → -27 €
    assert impact.delta_base_eur == pytest.approx(-90.0)
    assert impact.delta_quota_eur == pytest.approx(-27.0)
    assert impact.confidence > 0.8


# ── vehiculo_uso_mixto ────────────────────────────────────────────────
def test_vehiculo_no_vehicle(taxpayer, period_state_30k):
    impact = vehiculo_uso_mixto(taxpayer, period_state_30k, [], None, date(2024, 6, 15))
    assert impact.delta_base_eur == 0
    assert "no :Vehiculo declarado" in impact.assumptions[0]


def test_vehiculo_50pct_use(taxpayer, period_state_30k):
    veh = TaxpayerFact(
        fact_id=str(uuid.uuid4()),
        taxpayer_id="tp-test-001",
        kind=FactKind.VEHICULO,
        source=FactSource.MANUAL,
        period_year=2024,
        amount_eur=0,
        vehicle_tipo="turismo",
        vehicle_uso_declarado_pct=50.0,
        vehicle_combustible="diesel",
    )
    fuel = TaxpayerFact(
        fact_id=str(uuid.uuid4()),
        taxpayer_id="tp-test-001",
        kind=FactKind.GASTO,
        source=FactSource.HOLDED,
        period_year=2024,
        amount_eur=2000,
        description="Repsol carburante",
    )
    impact = vehiculo_uso_mixto(taxpayer, period_state_30k, [veh, fuel], None, date(2024, 6, 15))
    # 2000 * 0.50 = 1000 deducible → @ 0.30 → -300
    assert impact.delta_base_eur == pytest.approx(-1000.0)
    assert impact.delta_quota_eur == pytest.approx(-300.0)
    # risk-aware: confidence < 0.7
    assert impact.confidence < 0.7


# ── tarifa_plana_reta ─────────────────────────────────────────────────
def test_tarifa_plana_no_alta_record(taxpayer, period_state_30k):
    impact = tarifa_plana_reta(taxpayer, period_state_30k, [], None, date(2024, 6, 15))
    assert impact.delta_quota_eur == 0


def test_tarifa_plana_within_window(taxpayer, period_state_30k):
    """Alta 3 months ago → 9 months of tarifa plana remaining."""
    alta = TaxpayerFact(
        fact_id=str(uuid.uuid4()),
        taxpayer_id="tp-test-001",
        kind=FactKind.EMPLEADO,
        source=FactSource.MANUAL,
        period_year=2024,
        amount_eur=0,
        empleado_alta_at=date(2024, 3, 15),
    )
    impact = tarifa_plana_reta(taxpayer, period_state_30k, [alta], None, date(2024, 6, 15))
    # 9 months remaining × (230 - 80) = 1350 € savings
    assert impact.delta_quota_eur == pytest.approx(-1350.0)
    assert impact.confidence == 0.85


def test_tarifa_plana_window_expired(taxpayer, period_state_30k):
    alta = TaxpayerFact(
        fact_id=str(uuid.uuid4()),
        taxpayer_id="tp-test-001",
        kind=FactKind.EMPLEADO,
        source=FactSource.MANUAL,
        period_year=2024,
        amount_eur=0,
        empleado_alta_at=date(2022, 1, 1),
    )
    impact = tarifa_plana_reta(taxpayer, period_state_30k, [alta], None, date(2024, 6, 15))
    assert impact.delta_quota_eur == 0
    assert "no aplica" in impact.assumptions[0] or "solo aplica primeros" in impact.assumptions[0]


# ── LeverImpact dataclass ─────────────────────────────────────────────
def test_lever_impact_defaults():
    li = LeverImpact()
    assert li.delta_base_eur == 0
    assert li.delta_quota_eur == 0
    assert li.confidence == 1.0
    assert li.assumptions == []
    assert li.facts_affected == []
