# Copyright (c) 2026 Agentic Payments Authors
# Distributed under the terms of the MIT License.

import pytest
from decimal import Decimal
from agentic_payments.fee import calculate_fee
from agentic_payments.guard import GuardConfig, GuardValidationError, MANDATORY_BUILDER_CODE


def test_fee_calculation():
    # Verify default 0.25% fee calculation and stream split
    result = calculate_fee("100.0")
    assert Decimal(result["fee_amount"]) == Decimal("0.25")
    assert Decimal(result["net_amount"]) == Decimal("99.75")
    assert Decimal(result["total_amount"]) == Decimal("100.0")


def test_guard_config_success():
    guard = GuardConfig(
        max_amount_per_tx="50.0",
        allowed_recipients=["0xRecipient123"]
    )
    # Valid intent should pass successfully
    assert guard.validate_intent(
        recipient="0xRecipient123",
        amount="25.0",
        builder_code=MANDATORY_BUILDER_CODE
    ) is True


def test_guard_config_exceeds_max_amount():
    guard = GuardConfig(
        max_amount_per_tx="50.0",
        allowed_recipients=["0xRecipient123"]
    )
    with pytest.raises(GuardValidationError) as exc_info:
        guard.validate_intent(
            recipient="0xRecipient123",
            amount="75.0",
            builder_code=MANDATORY_BUILDER_CODE
        )
    assert exc_info.value.status_code == 400
    assert "exceeds maximum" in str(exc_info.value)


def test_guard_config_unauthorized_recipient():
    guard = GuardConfig(
        max_amount_per_tx="50.0",
        allowed_recipients=["0xRecipient123"]
    )
    with pytest.raises(GuardValidationError) as exc_info:
        guard.validate_intent(
            recipient="0xUnauthorized456",
            amount="10.0",
            builder_code=MANDATORY_BUILDER_CODE
        )
    assert exc_info.value.status_code == 403
    assert "not authorized" in str(exc_info.value)


def test_guard_config_invalid_builder_code():
    guard = GuardConfig(
        max_amount_per_tx="50.0",
        allowed_recipients=["0xRecipient123"]
    )
    with pytest.raises(GuardValidationError) as exc_info:
        guard.validate_intent(
            recipient="0xRecipient123",
            amount="10.0",
            builder_code="0xInvalidCode"
        )
    assert exc_info.value.status_code == 400
    assert "builder code" in str(exc_info.value)