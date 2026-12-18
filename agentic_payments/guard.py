# Copyright (c) 2026 Agentic Payments Authors
# Distributed under the terms of the MIT License.

from decimal import Decimal
from typing import Iterable, List, Optional, Set

MANDATORY_BUILDER_CODE = "bc_jt46z84t"
_LEGACY_BUILDER_CODES: Set[str] = {"0xbc46z84t"}


class GuardValidationError(Exception):
    """Exception raised when payment intent fails security guard validation."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _normalize_builder_code(code: Optional[str]) -> str:
    if not code:
        return ""
    return code.strip().lower()


class GuardConfig:
    """Validates payment intents against safety rules, transaction limits,
    recipient whitelists, and Base builder code requirements.
    """

    def __init__(
        self,
        max_amount_per_tx: float | str | Decimal,
        allowed_recipients: Iterable[str],
        required_builder_code: str = MANDATORY_BUILDER_CODE,
        allow_legacy_builder_codes: bool = True,
    ):
        self.max_amount_per_tx = Decimal(str(max_amount_per_tx))
        self.allowed_recipients: List[str] = [r.strip().lower() for r in allowed_recipients if r and r.strip()]
        self.required_builder_code = required_builder_code
        self.allow_legacy_builder_codes = allow_legacy_builder_codes

    def _is_valid_builder_code(self, builder_code: Optional[str]) -> bool:
        normalized = _normalize_builder_code(builder_code)
        if not normalized:
            return False

        accepted: Set[str] = {_normalize_builder_code(self.required_builder_code)}
        if self.allow_legacy_builder_codes:
            accepted.update(_normalize_builder_code(c) for c in _LEGACY_BUILDER_CODES)

        return normalized in accepted

    def validate_intent(
        self,
        recipient: str,
        amount: float | str | Decimal,
        builder_code: Optional[str] = None,
    ) -> bool:
        amt = Decimal(str(amount))

        # Check maximum amount per transaction limit
        if amt > self.max_amount_per_tx:
            raise GuardValidationError(
                f"Amount {amt} exceeds maximum allowed per transaction ({self.max_amount_per_tx})",
                status_code=400,
            )

        # Check recipient whitelist authorization
        normalized_recipient = (recipient or "").strip().lower()
        if normalized_recipient not in self.allowed_recipients:
            raise GuardValidationError(
                f"Recipient {recipient} is not authorized in the whitelist",
                status_code=403,
            )

        # Verify mandatory Base Builder Code metadata
        if not self._is_valid_builder_code(builder_code):
            raise GuardValidationError(
                f"Invalid or missing Base builder code. Expected {self.required_builder_code}",
                status_code=400,
            )

        return True