# Copyright (c) 2026 Agentic Payments Authors
# Distributed under the terms of the MIT License.

from decimal import Decimal
from typing import Any, Dict

import pytest

from agentic_payments.liquidity import LiquidityConfig, LiquidityPremiumEngine
from agentic_payments.pipeline import (
    DEFAULT_BUILDER_CODE,
    GuardConfig,
    GuardError,
    PaymentIntent,
    PaymentIntentPipeline,
    PipelineError,
)
from agentic_payments.subscriptions import (
    SubscriptionManager,
    TIER_COMMUNITY,
    TIER_ENTERPRISE,
)


class MockAgentPayClient:
    """Lightweight client stand-in simulating Sphere #2 AgentPayClient 402 handling loop."""

    def __init__(self, pipeline: PaymentIntentPipeline, api_key: str | None = None) -> None:
        self.pipeline = pipeline
        self.api_key = api_key

    def execute_with_402_loop(self, raw_intent: Dict[str, Any]) -> Dict[str, Any]:
        intent = PaymentIntent(
            intent_id=raw_intent["intent_id"],
            amount_usdc=raw_intent["amount_usdc"],
            recipient=raw_intent["recipient"],
            builder_code=raw_intent.get("builder_code"),
            api_key=self.api_key,
            instant_settlement=raw_intent.get("instant_settlement", False),
            session_key_authorized=raw_intent.get("session_key_authorized", False),
            metadata=raw_intent.get("metadata", {}),
        )
        try:
            result = self.pipeline.process(intent)
            return {
                "http_status": 200,
                "payment_settled": True,
                "payload": result.to_402_challenge_or_receipt(),
            }
        except PipelineError as exc:
            # Simulates 402 / policy / rate-limit response inspection by the client
            return {
                "http_status": exc.status_code,
                "payment_settled": False,
                "payload": exc.to_402_payload(),
            }


def _build_pipeline() -> PaymentIntentPipeline:
    subs = SubscriptionManager(default_tier=TIER_COMMUNITY)
    subs.register_api_key("sk_ent_001", TIER_ENTERPRISE)

    guard = GuardConfig(
        Decimal("500.00"),
        ["0xAbC1230000000000000000000000000000000001"],
        DEFAULT_BUILDER_CODE,
    )

    liquidity = LiquidityPremiumEngine(
        LiquidityConfig(
            premium_rate=Decimal("0.001"),  # 0.10%
            min_premium_usdc=Decimal("0.0005"),
            max_premium_usdc=Decimal("1.00"),
        )
    )

    return PaymentIntentPipeline(
        subscription_manager=subs,
        guard_config=guard,
        liquidity_engine=liquidity,
        treasury_address="0xTreasury0000000000000000000000000000001",
        relayer_address="0xRelayer0000000000000000000000000000001",
    )


def test_pipeline_success_with_enterprise_and_liquidity_premium():
    pipeline = _build_pipeline()
    intent = PaymentIntent(
        intent_id="pi_001",
        amount_usdc="100.00",
        recipient="0xabc1230000000000000000000000000000000001",
        builder_code="0xbc46z84t",
        api_key="sk_ent_001",
        instant_settlement=True,
        session_key_authorized=True,
        metadata={"agent": "research-bot-v1"},
    )

    res = pipeline.process(intent)
    as_dict = res.to_dict()

    assert res.tier_name == "enterprise"
    assert res.max_rps == 50
    assert res.protocol_fee_usdc == Decimal("0.250000")       # 0.25% of 100
    assert res.recipient_amount_usdc == Decimal("99.750000")   # 100 - 0.25
    assert res.liquidity_premium_usdc == Decimal("0.100000")  # 0.10% of 100
    assert res.total_charge_usdc == Decimal("100.100000")     # 99.75 + 0.25 + 0.10
    assert res.zero_latency_enabled is True
    assert res.builder_code == "bc_jt46z84t"
    assert as_dict["metadata"]["builder_code"] == "bc_jt46z84t"
    assert as_dict["metadata"]["agent"] == "research-bot-v1"


def test_pipeline_rejects_on_429_rate_limit():
    pipeline = _build_pipeline()

    for idx in range(TIER_COMMUNITY.max_rps):
        intent = PaymentIntent(
            intent_id=f"pi_comm_{idx}",
            amount_usdc="1.00",
            recipient="0xabc1230000000000000000000000000000000001",
            builder_code="0xbc46z84t",
            api_key=None,  # community tier -> 2 RPS
        )
        pipeline.process(intent)

    overflow_intent = PaymentIntent(
        intent_id="pi_comm_overflow",
        amount_usdc="1.00",
        recipient="0xabc1230000000000000000000000000000000001",
        builder_code="0xbc46z84t",
        api_key=None,
    )

    with pytest.raises(PipelineError) as exc_info:
        pipeline.process(overflow_intent)

    assert exc_info.value.status_code == 429
    assert exc_info.value.error_code == "RATE_LIMIT_EXCEEDED"


def test_pipeline_guard_rejects_max_amount_allowlist_and_builder_code():
    pipeline = _build_pipeline()
    valid_recipient = "0xabc1230000000000000000000000000000000001"

    # 1. Exceeds max_amount_per_tx (500.00)
    with pytest.raises(GuardError) as exc_amount:
        pipeline.process(
            PaymentIntent(
                intent_id="pi_big",
                amount_usdc="500.01",
                recipient=valid_recipient,
                builder_code="0xbc46z84t",
                api_key="sk_ent_001",
            )
        )
    assert exc_amount.value.status_code == 400
    assert exc_amount.value.error_code == "MAX_AMOUNT_EXCEEDED"

    # 2. Recipient outside allowlist
    with pytest.raises(GuardError) as exc_recipient:
        pipeline.process(
            PaymentIntent(
                intent_id="pi_untrusted",
                amount_usdc="10.00",
                recipient="0x9999990000000000000000000000000000000999",
                builder_code="0xbc46z84t",
                api_key="sk_ent_001",
            )
        )
    assert exc_recipient.value.status_code == 403
    assert exc_recipient.value.error_code == "RECIPIENT_NOT_ALLOWED"

    # 3. Missing or wrong Base Builder Code
    with pytest.raises(GuardError) as exc_builder:
        pipeline.process(
            PaymentIntent(
                intent_id="pi_no_builder",
                amount_usdc="10.00",
                recipient=valid_recipient,
                builder_code="0xwrongcode",
                api_key="sk_ent_001",
            )
        )
    assert exc_builder.value.status_code == 400
    assert exc_builder.value.error_code == "INVALID_BUILDER_CODE"


def test_agent_pay_client_402_loop_compatibility():
    pipeline = _build_pipeline()
    client = MockAgentPayClient(pipeline=pipeline, api_key="sk_ent_001")

    settled = client.execute_with_402_loop(
        {
            "intent_id": "pi_client_1",
            "amount_usdc": "20.00",
            "recipient": "0xabc1230000000000000000000000000000000001",
            "builder_code": "0xbc46z84t",
            "instant_settlement": True,
            "session_key_authorized": True,
        }
    )

    assert settled["http_status"] == 200
    assert settled["payment_settled"] is True
    assert settled["payload"]["protocol"] == "x402-agentpay/1.0"
    assert settled["payload"]["builder_code"] == "bc_jt46z84t"
    assert settled["payload"]["amounts"]["fee_025_usdc"] == "0.050000"
    assert settled["payload"]["amounts"]["liquidity_premium_usdc"] == "0.020000"
    assert settled["payload"]["amounts"]["total_usdc"] == "20.020000"

    rejected = client.execute_with_402_loop(
        {
            "intent_id": "pi_client_2",
            "amount_usdc": "20.00",
            "recipient": "0xabc1230000000000000000000000000000000001",
            "builder_code": None,
        }
    )

    assert rejected["http_status"] == 400
    assert rejected["payment_settled"] is False
    assert rejected["payload"]["error_code"] == "INVALID_BUILDER_CODE"