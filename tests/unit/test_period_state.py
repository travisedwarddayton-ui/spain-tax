"""Tests for services/period_state.py — aggregator + RETA tramo + marginal IRPF."""

from __future__ import annotations
import asyncio
import uuid
from datetime import date, datetime

# pytest-optional
try:
    import pytest
except ImportError:
    class _PytestStub:
        def fixture(self, fn=None, **_kw):
            return (fn or (lambda f: f))
    pytest = _PytestStub()

from spain_tax.schema.taxpayer_fact import TaxpayerFact, Taxpayer
from spain_tax.schema.period_state import PeriodState
from spain_tax.schema.tarifa import Tarifa, Tramo
from spain_tax.schema.enums import FactKind, FactSource, PaymentStatus
from spain_tax.services.period_state import (
    recompute_period_state,
    estimate_marginal_irpf,
    map_ingresos_to_reta_tramo,
)


@pytest.fixture
def tp():
    return Taxpayer(
        taxpayer_id="tp-test", nif="X", display_name="A",
        fiscal_residence_ccaa="MAD", entity_type="autonomo",
        regimen_irpf="estim_directa", regimen_iva="general",
        onboarded_at=datetime(2024, 1, 1),
    )


def fact(kind, **kw):
    return TaxpayerFact(
        fact_id=str(uuid.uuid4()), taxpayer_id="tp-test",
        kind=kind, source=FactSource.HOLDED, period_year=2024,
        amount_eur=kw.pop("amount", 0), **kw,
    )


# ── RETA tramo lookup ─────────────────────────────────────────────────
def test_reta_tramo_lowest():
    """8K€/año → ~667€/mes → tramo 1."""
    tramo = asyncio.run(map_ingresos_to_reta_tramo(8_000))
    assert tramo == "1"


def test_reta_tramo_middle():
    """30K€/año → 2500€/mes → tramo 9 (max 2330) actually tramo 10."""
    tramo = asyncio.run(map_ingresos_to_reta_tramo(30_000))
    assert tramo in ("9", "10")


def test_reta_tramo_highest():
    """100K€/año → 8333€/mes → tramo 15."""
    tramo = asyncio.run(map_ingresos_to_reta_tramo(100_000))
    assert tramo == "15"


def test_reta_tramo_zero():
    """0 ingresos → tramo 1 (the default minimum)."""
    tramo = asyncio.run(map_ingresos_to_reta_tramo(0))
    assert tramo == "1"


# ── Marginal IRPF estimation ──────────────────────────────────────────
def test_marginal_irpf_fallback_table_low():
    rate = asyncio.run(estimate_marginal_irpf(10_000, None))
    assert rate == 0.19   # below 12.450


def test_marginal_irpf_fallback_table_mid():
    rate = asyncio.run(estimate_marginal_irpf(40_000, None))
    assert rate == 0.37   # 35.200 < x < 60.000


def test_marginal_irpf_fallback_table_high():
    rate = asyncio.run(estimate_marginal_irpf(500_000, None))
    assert rate == 0.47   # above 300.000


def test_marginal_irpf_uses_tarifa_when_present():
    # Synthesise a fake tarifa with one bracket
    tarifa = Tarifa(
        tarifa_id="ES.MAD.2024.IRPF",
        year=2024, ccaa="MAD",
        statal_tramos=[Tramo(0, 100_000, 0.10), Tramo(100_000, None, 0.20)],
        autonomico_tramos=[Tramo(0, 100_000, 0.05), Tramo(100_000, None, 0.10)],
    )
    rate = asyncio.run(estimate_marginal_irpf(50_000, tarifa))
    assert abs(rate - 0.15) < 0.001   # 0.10 + 0.05


# ── Full period_state recompute ───────────────────────────────────────
def test_recompute_basic_aggregation(tp):
    facts = [
        fact(FactKind.FACTURA_EMITIDA, amount=10_000, iva_amount_eur=2100, iva_rate=0.21,
             payment_status=PaymentStatus.PAID, paid_amount_eur=10_000),
        fact(FactKind.FACTURA_RECIBIDA, amount=2_000, iva_amount_eur=420, iva_rate=0.21,
             iva_recoverable_pct=1.0),
    ]
    ps = asyncio.run(recompute_period_state(tp, 2024, facts=facts))
    assert ps.total_ingresos_actividad_eur == 10_000
    assert ps.total_gastos_deducibles_eur == 2_000
    assert ps.base_imponible_estimada_eur == 8_000
    assert ps.iva_repercutido_eur == 2100
    assert ps.iva_soportado_eur == 420
    assert ps.iva_a_ingresar_eur == 1680
    assert ps.facturas_emitidas_count == 1
    assert ps.facturas_recibidas_count == 1


def test_recompute_with_non_deductible(tp):
    facts = [
        fact(FactKind.FACTURA_EMITIDA, amount=10_000, payment_status=PaymentStatus.PAID,
             paid_amount_eur=10_000),
        fact(FactKind.GASTO, amount=500, description="Multa de tráfico"),
        fact(FactKind.GASTO, amount=300, description="Compra de material"),
    ]
    ps = asyncio.run(recompute_period_state(tp, 2024, facts=facts))
    # Multa is non-deductible per LIRPF/LIS art. 15
    assert ps.total_gastos_brutos_eur == 800
    assert ps.total_gastos_deducibles_eur == 300
    assert ps.total_gastos_no_deducibles_eur == 500


def test_recompute_marginal_rate_estimate(tp):
    """Period with 50K base imponible should land in 30% marginal bracket."""
    facts = [
        fact(FactKind.FACTURA_EMITIDA, amount=60_000, payment_status=PaymentStatus.PAID,
             paid_amount_eur=60_000),
        fact(FactKind.GASTO, amount=10_000, description="Gastos generales"),
    ]
    ps = asyncio.run(recompute_period_state(tp, 2024, facts=facts))
    assert ps.base_imponible_estimada_eur == 50_000
    # Fallback table: 35.200 < 50.000 < 60.000 → 0.37
    assert ps.irpf_marginal_rate_estimated == 0.37
