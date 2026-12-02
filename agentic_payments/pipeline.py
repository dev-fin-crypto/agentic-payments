# Copyright (c) 2026 Agentic Payments Authors
# Distributed under the terms of the MIT License.

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, Optional

from agentic_payments.fee import DEFAULT_FEE_RATE, calculate_fee
from agentic_payments.guard import (
    GuardConfig,
    GuardValidationError,
    MANDATORY_BUILDER_CODE,
)
from agentic_payments.liquidity import (
    LiquidityConfig,
    LiquidityPremiumEngine,
    LiquidityQuote,
)
from agentic_payments.subscriptions import (
    SubscriptionError,
    SubscriptionManager,
)

DEFAULT_BUILDER_CODE = MANDATORY_BUILDER_CODE
USDC_QUANT = Decimal("0.000001")


class PipelineError(Exception):
    """Base error for PaymentIntent pipeline execution."""

    def __init__(
        self,
        message: str,
        status_code: int = 400,
        error_code: str = "PIPELINE_ERROR",
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_code = error_code
        self.details = details or {}

    def to_402_payload(self) -> Dict[str, Any]:
        """Formats error/requirement payload compatible with AgentPayClient 402 loop."""
        return {
            "status": "payment_required" if self.status_code == 402 else "rejected",
            "status_code": self.status_code,
            "error_code": self.error_code,
            "message": self.message,
            "details": self.details,
        }


class GuardError(PipelineError):
    """Raised when a PaymentIntent violates GuardConfig policies."""


@dataclass(frozen=True)
class PaymentIntent:
    """Incoming agent payment intent processed by Sphere #1 gateway."""

    intent_id: str
    amount_usdc: Decimal | int | str | float
    recipient: str
    builder_code: Optional[str] = DEFAULT_BUILDER_CODE
    api_key: Optional[str] = None
    instant_settlement: bool = False
    session_key_authorized: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PipelineResult:
    """Unified settlement and payout breakdown returned by PaymentIntentPipeline."""

    intent_id: str
    tier_name: str
    max_rps: int
    recipient: str
    treasury_address: str
    relayer_address: str
    recipient_amount_usdc: Decimal
    protocol_fee_usdc: Decimal
    liquidity_premium_usdc: Decimal
    total_charge_usdc: Decimal
    zero_latency_enabled: bool
    builder_code: str
    metadata: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "intent_id": self.intent_id,
            "tier": {
                "name": self.tier_name,
                "max_rps": self.max_rps,
            },
            "settlement": {
                "recipient": self.recipient,
                "treasury_address": self.treasury_address,
                "relayer_address": self.relayer_address,
                "recipient_amount_usdc": self.recipient_amount_usdc,
                "protocol_fee_usdc": self.protocol_fee_usdc,
                "liquidity_premium_usdc": self.liquidity_premium_usdc,
                "total_charge_usdc": self.total_charge_usdc,
                "zero_latency_enabled": self.zero_latency_enabled,
            },
            "metadata": {
                "builder_code": self.builder_code,
                **self.metadata,
            },
        }

    def to_402_challenge_or_receipt(self) -> Dict[str, Any]:
        """Builds an AgentPayClient-compatible payload with exact Decimal/string fields."""
        return {
            "protocol": "x402-agentpay/1.0",
            "intent_id": self.intent_id,
            "builder_code": self.builder_code,
            "tier": self.tier_name,
            "amounts": {
                "recipient_usdc": str(self.recipient_amount_usdc),
                "fee_025_usdc": str(self.protocol_fee_usdc),
                "liquidity_premium_usdc": str(self.liquidity_premium_usdc),
                "total_usdc": str(self.total_charge_usdc),
            },
            "destinations": {
                "recipient": self.recipient,
                "treasury": self.treasury_address,
                "relayer": self.relayer_address,
            },
            "zero_latency": self.zero_latency_enabled,
        }



import os
from pathlib import Path as _Path

def _load_env_default(keys, fallback):
    env_path = _Path(".env")
    if env_path.exists():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip("'").strip('"')
            if k and k not in os.environ:
                os.environ[k] = v
    for k in keys:
        val = os.environ.get(k, "").strip()
        if val:
            return val
    return fallback

_DEFAULT_TREASURY = _load_env_default(
    ("TREASURY_ADDRESS", "PUBLIC_ADDRESS"),
    "0x000000000000000000000000000000000000dEaD",
)
_DEFAULT_RELAYER = _load_env_default(
    ("RELAYER_ADDRESS", "TREASURY_ADDRESS", "PUBLIC_ADDRESS"),
    "0x000000000000000000000000000000000000bEEF",
)

def _quantize_usdc(value: Decimal) -> Decimal:
    return value.quantize(USDC_QUANT, rounding=ROUND_HALF_UP)


def _classify_guard_error(exc: GuardValidationError, recipient: str, builder_code: Optional[str]) -> str:
    msg = str(exc)
    if "exceeds maximum allowed per transaction" in msg:
        return "MAX_AMOUNT_EXCEEDED"
    if "not authorized in the whitelist" in msg:
        return "RECIPIENT_NOT_ALLOWED"
    if "Invalid or missing Base builder code" in msg:
        return "INVALID_BUILDER_CODE"
    return "GUARD_VALIDATION_FAILED"


class PaymentIntentPipeline:
    """End-to-end Sphere #1 gateway pipeline uniting subscriptions, guardrails,
    0.25% fee split, and EVM session key liquidity premium.
    """

    def __init__(
        self,
        subscription_manager: Optional[SubscriptionManager] = None,
        guard_config: Optional[GuardConfig] = None,
        liquidity_engine: Optional[LiquidityPremiumEngine] = None,
        fee_rate: Decimal = DEFAULT_FEE_RATE,
        treasury_address: str = _DEFAULT_TREASURY,
        relayer_address: str = _DEFAULT_RELAYER,
    ) -> None:
        self.subscriptions = subscription_manager or SubscriptionManager()
        self.guard = guard_config or GuardConfig(
            max_amount_per_tx=Decimal("1000.00"),
            allowed_recipients=[],
            required_builder_code=DEFAULT_BUILDER_CODE,
        )
        self.liquidity = liquidity_engine or LiquidityPremiumEngine(LiquidityConfig())
        self.fee_rate = Decimal(str(fee_rate))
        self.treasury_address = treasury_address
        self.relayer_address = relayer_address

    def process(self, intent: PaymentIntent) -> PipelineResult:
        # 1. Subscription & RPS rate limit validation (429 on violation)
        tier = self.subscriptions.get_tier_for_key(intent.api_key)
        try:
            self.subscriptions.validate_request(intent.api_key)
        except SubscriptionError as exc:
            raise PipelineError(
                str(exc),
                status_code=exc.status_code,
                error_code="RATE_LIMIT_EXCEEDED",
                details={"tier": tier.name, "max_rps": tier.max_rps},
            ) from exc

        # 2. GuardConfig security checks (amount > 0, max_amount_per_tx, whitelist, builder_code)
        amount = Decimal(str(intent.amount_usdc))
        if amount <= Decimal("0"):
            raise GuardError(
                "Payment amount must be greater than zero.",
                status_code=400,
                error_code="INVALID_AMOUNT",
                details={"amount_usdc": str(amount)},
            )

        try:
            self.guard.validate_intent(
                recipient=intent.recipient,
                amount=amount,
                builder_code=intent.builder_code,
            )
        except GuardValidationError as exc:
            error_code = _classify_guard_error(exc, intent.recipient, intent.builder_code)
            raise GuardError(
                str(exc),
                status_code=exc.status_code,
                error_code=error_code,
                details={
                    "amount_usdc": str(amount),
                    "recipient": intent.recipient,
                    "provided_builder_code": intent.builder_code,
                    "required_builder_code": self.guard.required_builder_code,
                },
            ) from exc

        # 3. Base fee & split calculation via agentic_payments.fee.calculate_fee
        fee_breakdown = calculate_fee(amount=amount, fee_rate=self.fee_rate)
        protocol_fee = _quantize_usdc(Decimal(fee_breakdown["fee_amount"]))
        recipient_amount = _quantize_usdc(Decimal(fee_breakdown["net_amount"]))

        # 4. Optional EVM Session Key Liquidity Premium (zero-latency relayer)
        liquidity_quote: LiquidityQuote = self.liquidity.calculate_premium(
            amount_usdc=amount,
            instant_settlement=intent.instant_settlement,
            session_key_authorized=intent.session_key_authorized,
        )
        liquidity_premium = _quantize_usdc(liquidity_quote.liquidity_premium_usdc)
        total_charge = _quantize_usdc(
            recipient_amount + protocol_fee + liquidity_premium
        )

        return PipelineResult(
            intent_id=intent.intent_id,
            tier_name=tier.name,
            max_rps=tier.max_rps,
            recipient=intent.recipient,
            treasury_address=self.treasury_address,
            relayer_address=self.relayer_address,
            recipient_amount_usdc=recipient_amount,
            protocol_fee_usdc=protocol_fee,
            liquidity_premium_usdc=liquidity_premium,
            total_charge_usdc=total_charge,
            zero_latency_enabled=liquidity_quote.zero_latency_enabled,
            builder_code=self.guard.required_builder_code,
            metadata=dict(intent.metadata),
        )