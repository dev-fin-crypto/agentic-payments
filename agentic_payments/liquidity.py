# Copyright (c) 2026 Agentic Payments Authors
# Distributed under the terms of the MIT License.

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP


class LiquidityError(ValueError):
    """Raised when liquidity parameters or amounts are invalid."""


@dataclass(frozen=True)
class LiquidityConfig:
    """Configuration for EVM Session Key zero-latency relayer premium."""

    premium_rate: Decimal = Decimal("0.0005")  # 0.05% liquidity margin
    min_premium_usdc: Decimal = Decimal("0.0001")  # Minimum flat floor in USDC
    max_premium_usdc: Decimal = Decimal("0.25")  # Optional cap per instant settlement


@dataclass(frozen=True)
class LiquidityQuote:
    """Breakdown of instant settlement liquidity premium for a PaymentIntent."""

    principal_usdc: Decimal
    liquidity_premium_usdc: Decimal
    total_relayer_charge_usdc: Decimal
    zero_latency_enabled: bool


class LiquidityPremiumEngine:
    """Calculates micro-margin for instant on-chain settlement via session keys."""

    QUANT = Decimal("0.000001")  # 6 decimals for USDC precision

    def __init__(self, config: LiquidityConfig | None = None) -> None:
        self.config = config or LiquidityConfig()
        self._validate_config()

    def _validate_config(self) -> None:
        if self.config.premium_rate < Decimal("0"):
            raise LiquidityError("premium_rate cannot be negative")
        if self.config.min_premium_usdc < Decimal("0"):
            raise LiquidityError("min_premium_usdc cannot be negative")
        if (
            self.config.max_premium_usdc is not None
            and self.config.max_premium_usdc < self.config.min_premium_usdc
        ):
            raise LiquidityError("max_premium_usdc cannot be less than min_premium_usdc")

    def calculate_premium(
        self,
        amount_usdc: Decimal | int | str,
        *,
        instant_settlement: bool = True,
        session_key_authorized: bool = True,
    ) -> LiquidityQuote:
        principal = Decimal(str(amount_usdc))
        if principal <= Decimal("0"):
            raise LiquidityError("amount_usdc must be greater than zero")

        if not instant_settlement or not session_key_authorized:
            zero_principal = principal.quantize(self.QUANT, rounding=ROUND_HALF_UP)
            return LiquidityQuote(
                principal_usdc=zero_principal,
                liquidity_premium_usdc=Decimal("0.000000"),
                total_relayer_charge_usdc=zero_principal,
                zero_latency_enabled=False,
            )

        raw_premium = principal * self.config.premium_rate
        bounded_premium = max(raw_premium, self.config.min_premium_usdc)
        if self.config.max_premium_usdc is not None:
            bounded_premium = min(bounded_premium, self.config.max_premium_usdc)

        premium_q = bounded_premium.quantize(self.QUANT, rounding=ROUND_HALF_UP)
        principal_q = principal.quantize(self.QUANT, rounding=ROUND_HALF_UP)
        total_q = (principal_q + premium_q).quantize(self.QUANT, rounding=ROUND_HALF_UP)

        return LiquidityQuote(
            principal_usdc=principal_q,
            liquidity_premium_usdc=premium_q,
            total_relayer_charge_usdc=total_q,
            zero_latency_enabled=True,
        )