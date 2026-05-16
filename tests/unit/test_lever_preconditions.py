"""Property tests for lever preconditions.

Each precondition is a pure (taxpayer, period_state, facts, today) → PreconditionResult.
"""

from __future__ import annotations
import uuid
from datetime import date, datetime

# pytest-optional: tests work under both pytest and the unified runner.
try:
    import pytest
except ImportError:
    class _PytestStub:
        def fixture(self, fn=None, **_kw):
            if fn is None:
                return lambda f: f
            return fn
    pytest = _PytestStub()

from spain_tax.schema.taxpayer_fact import TaxpayerFact, Taxpayer
from spain_tax.schema.period_state import PeriodState
from spain_tax.schema.enums import FactKind, FactSource, PaymentStatus, AmortizationMethod
from spain_tax.services.lever_preconditions import (
    PreconditionResult,
    criterio_caja_iva,
    amortizacion_acelerada_pymes,
    gastos_suministros_vivienda_30pct,
    vehiculo_uso_mixto,
    tarifa_plana_reta,
    gastos_dificil_justificacion_simplif,
    transformacion_a_slu,
    comunidad_bienes_split_income,
    cambio_base_cotizacion_reta,
    libertad_amortizacion_creacion_empleo,
    criterio_caja_actividad_economica,
    dietas_manutencion_diaria,
)


@pytest.fixture
def tp_simplif():
    return Taxpayer(
        taxpayer_id="tp-1", nif="X", display_name="A", fiscal_residence_ccaa="MAD",
        entity_type="autonomo", regimen_irpf="estim_directa_simplif", regimen_iva="general",
        onboarded_at=datetime(2024, 1, 1),
    )


@pytest.fixture
def tp_directa():
    return Taxpayer(
        taxpayer_id="tp-2", nif="Y", display_name="B", fiscal_residence_ccaa="MAD",
        entity_type="autonomo", regimen_irpf="estim_directa", regimen_iva="general",
        onboarded_at=datetime(2024, 1, 1),
    )


@pytest.fixture
def period_normal():
    return PeriodState(
        state_id="ps", taxpayer_id="tp", period_year=2024,
        total_ingresos_eur=50_000, total_gastos_deducibles_eur=10_000,
        base_imponible_estimada_eur=40_000,
        total_ingresos_actividad_eur=50_000,
    )


def fact(kind, **kw):
    return TaxpayerFact(
        fact_id=str(uuid.uuid4()), taxpayer_id="tp",
        kind=kind, source=FactSource.HOLDED, period_year=2024,
        amount_eur=kw.pop("amount", 0), **kw,
    )


# ── criterio_caja_iva ─────────────────────────────────────────────────
def test_criterio_caja_iva_blocked_when_already_in_regime(tp_simplif, period_normal):
    # slots=True dataclass — construct a new Taxpayer with the override
    tp_in_caja = Taxpayer(
        taxpayer_id=tp_simplif.taxpayer_id, nif=tp_simplif.nif,
        display_name=tp_simplif.display_name,
        fiscal_residence_ccaa=tp_simplif.fiscal_residence_ccaa,
        entity_type=tp_simplif.entity_type,
        iae_codes=tp_simplif.iae_codes,
        regimen_irpf=tp_simplif.regimen_irpf,
        regimen_iva="criterio_caja",
        onboarded_at=tp_simplif.onboarded_at,
    )
    res = criterio_caja_iva(tp_in_caja, period_normal, [], date(2024, 6, 15))
    assert not res.applicable
    assert "ya está en criterio de caja" in res.blockers


def test_criterio_caja_iva_blocked_when_clients_pay_fast(tp_directa, period_normal):
    facts = [fact(FactKind.FACTURA_EMITIDA, amount=1000,
                   payment_status=PaymentStatus.PAID, paid_amount_eur=1000)]
    res = criterio_caja_iva(tp_directa, period_normal, facts, date(2024, 6, 15))
    assert not res.applicable


def test_criterio_caja_iva_applicable_with_unpaid(tp_directa, period_normal):
    facts = [fact(FactKind.FACTURA_EMITIDA, amount=10_000,
                   payment_status=PaymentStatus.UNPAID)]
    res = criterio_caja_iva(tp_directa, period_normal, facts, date(2024, 6, 15))
    assert res.applicable
    assert len(res.evidence) == 1


# ── amortizacion_acelerada_pymes ──────────────────────────────────────
def test_amort_blocked_for_large_company(tp_directa):
    period = PeriodState(state_id="x", taxpayer_id="tp", period_year=2024,
                         total_ingresos_eur=15_000_000, base_imponible_estimada_eur=2_000_000)
    res = amortizacion_acelerada_pymes(tp_directa, period, [], date(2024, 6, 15))
    assert not res.applicable
    assert any("PYMES" in b for b in res.blockers)


# ── gastos_suministros_vivienda_30pct ─────────────────────────────────
def test_suministros_blocked_without_inmueble(tp_directa, period_normal):
    res = gastos_suministros_vivienda_30pct(tp_directa, period_normal, [], date(2024, 6, 15))
    assert not res.applicable


def test_suministros_applicable_with_inmueble(tp_directa, period_normal):
    inmueble = fact(FactKind.INMUEBLE, amount=0,
                     inmueble_pct_afectacion=20.0, inmueble_es_vivienda_habitual=True)
    res = gastos_suministros_vivienda_30pct(tp_directa, period_normal, [inmueble], date(2024, 6, 15))
    assert res.applicable
    assert inmueble.fact_id in res.evidence


# ── tarifa_plana_reta ─────────────────────────────────────────────────
def test_tarifa_plana_blocked_after_12_months(tp_directa, period_normal):
    alta = fact(FactKind.EMPLEADO, amount=0, empleado_alta_at=date(2022, 1, 1))
    res = tarifa_plana_reta(tp_directa, period_normal, [alta], date(2024, 6, 15))
    assert not res.applicable


def test_tarifa_plana_applicable_within_window(tp_directa, period_normal):
    alta = fact(FactKind.EMPLEADO, amount=0, empleado_alta_at=date(2024, 3, 1))
    res = tarifa_plana_reta(tp_directa, period_normal, [alta], date(2024, 6, 15))
    assert res.applicable


# ── transformacion_a_slu ──────────────────────────────────────────────
def test_slu_blocked_below_threshold(tp_directa):
    period = PeriodState(state_id="x", taxpayer_id="tp", period_year=2024,
                         base_imponible_estimada_eur=30_000)
    res = transformacion_a_slu(tp_directa, period, [], date(2024, 6, 15))
    assert not res.applicable
    assert any("50K€" in b for b in res.blockers)


def test_slu_applicable_at_high_base(tp_directa):
    period = PeriodState(state_id="x", taxpayer_id="tp", period_year=2024,
                         base_imponible_estimada_eur=80_000)
    res = transformacion_a_slu(tp_directa, period, [], date(2024, 6, 15))
    assert res.applicable


# ── 5% gastos difícil justif ──────────────────────────────────────────
def test_5pct_only_in_simplif(tp_directa, tp_simplif, period_normal):
    res_d = gastos_dificil_justificacion_simplif(tp_directa, period_normal, [], date(2024, 6, 15))
    assert not res_d.applicable

    res_s = gastos_dificil_justificacion_simplif(tp_simplif, period_normal, [], date(2024, 6, 15))
    assert res_s.applicable


# ── libertad amortización ─────────────────────────────────────────────
def test_libertad_requires_employee_growth(tp_directa, period_normal):
    asset = fact(FactKind.ACTIVO, amount=10_000,
                  asset_in_service_at=date(2024, 3, 1))
    res = libertad_amortizacion_creacion_empleo(tp_directa, period_normal, [asset], date(2024, 6, 15))
    assert not res.applicable
    assert any("creación de empleo" in b for b in res.blockers)
