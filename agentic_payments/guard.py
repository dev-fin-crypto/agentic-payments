# Copyright (c) 2026 Agentic Payments Authors
# Distributed under the terms of the MIT License.

from decimal import Decimal
from typing import List, Optional

MANDATORY_BUILDER_CODE = "0xbc46z84t"


class GuardValidationError(Exception):
    """Exception raised when payment intent fails security guard validation."""
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


class GuardConfig:
    """Validates payment intents against safety rules, transaction limits,
    recipient whitelists, and Base builder code requirements.
    """
    def __init__(
        self,
        max_amount_per_tx: float | str | Decimal,
        allowed_recipients: List[str],
        required_builder_code: str = MANDATORY_BUILDER_CODE
    ):
        self.max_amount_per_tx = Decimal(str(max_amount_per_tx))
        self.allowed_recipients = [r.lower() for r in allowed_recipients]
        self.required_builder_code = required_builder_code

    def validate_intent(
        self, 
        recipient: str, 
        amount: float | str | Decimal, 
        builder_code: Optional[str] = None
    ) -> bool:
        amt = Decimal(str(amount))

        # Check maximum amount per transaction limit
        if amt > self.max_amount_per_tx:
            raise GuardValidationError(
                f"Amount {amt} exceeds maximum allowed per transaction ({self.max_amount_per_tx})",
                status_code=400
            )

        # Check recipient whitelist authorization
        if recipient.lower() not in self.allowed_recipients:
            raise GuardValidationError(
                f"Recipient {recipient} is not authorized in the whitelist",
                status_code=403
            )

        # Verify mandatory Base Builder Code metadata
        if builder_code != self.required_builder_code:
            raise GuardValidationError(
                f"Invalid or missing Base builder code. Expected {self.required_builder_code}",
                status_code=400
            )

        return True