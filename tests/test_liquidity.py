# Copyright (c) 2026 Agentic Payments Authors
# Distributed under the terms of the MIT License.

from decimal import Decimal
import pytest
from agentic_payments.liquidity import (
    LiquidityConfig,
    LiquidityError,
    LiquidityPremiumEngine,
)


def test_standard_micro_payment_premium():
    engine = LiquidityPremiumEngine(
        LiquidityConfig(
            premium_rate=Decimal("0.001"),  # 0.10%
            min_premium_usdc=Decimal("0.0005"),
            max_premium_usdc=Decimal("1.00"),
        )
    )
    quote = engine.calculate_premium("10.00")
    assert quote.zero_latency_enabled is True
    assert quote.principal_usdc == Decimal("10.000000")
    assert quote.liquidity_premium_usdc == Decimal("0.010000")
    assert quote.total_relayer_charge_usdc == Decimal("10.010000")


def test_min_floor_applied_on_tiny_agent_tx():
    engine = LiquidityPremiumEngine(
        LiquidityConfig(
            premium_rate=Decimal("0.0005"),  # 0.05% of $0.10 = $0.00005
            min_premium_usdc=Decimal("0.0002"),
            max_premium_usdc=Decimal("0.50"),
        )
    )
    quote = engine.calculate_premium(Decimal("0.10"))
    assert quote.liquidity_premium_usdc == Decimal("0.000200")
    assert quote.total_relayer_charge_usdc == Decimal("0.100200")


def test_max_cap_applied_on_large_tx():
    engine = LiquidityPremiumEngine(
        LiquidityConfig(
            premium_rate=Decimal("0.01"),  # 1% of $1000 = $10
            min_premium_usdc=Decimal("0.001"),
            max_premium_usdc=Decimal("0.25"),
        )
    )
    quote = engine.calculate_premium(Decimal("1000"))
    assert quote.liquidity_premium_usdc == Decimal("0.250000")
    assert quote.total_relayer_charge_usdc == Decimal("1000.250000")


def test_no_premium_when_zero_latency_disabled_or_no_session_key():
    engine = LiquidityPremiumEngine()
    q1 = engine.calculate_premium("5.00", instant_settlement=False)
    q2 = engine.calculate_premium("5.00", session_key_authorized=False)

    assert q1.liquidity_premium_usdc == Decimal("0.000000")
    assert q1.zero_latency_enabled is False
    assert q2.liquidity_premium_usdc == Decimal("0.000000")
    assert q2.zero_latency_enabled is False


def test_invalid_amount_and_config_raise():
    engine = LiquidityPremiumEngine()
    with pytest.raises(LiquidityError):
        engine.calculate_premium("0")
    with pytest.raises(LiquidityError):
        engine.calculate_premium("-1.5")
    with pytest.raises(LiquidityError):
        LiquidityPremiumEngine(
            LiquidityConfig(min_premium_usdc=Decimal("1.0"), max_premium_usdc=Decimal("0.5"))
        )