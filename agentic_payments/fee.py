# Copyright (c) 2026 Agentic Payments Authors
# Distributed under the terms of the MIT License.

from decimal import Decimal

DEFAULT_FEE_RATE = Decimal("0.0025")  # 0.25% protocol fee


def calculate_fee(amount: float | str | Decimal, fee_rate: Decimal = DEFAULT_FEE_RATE) -> dict:
    """Calculates the protocol fee and splits the payment stream between 
    the target endpoint and the gateway treasury wallet.
    """
    amt = Decimal(str(amount))
    fee_amount = amt * fee_rate
    net_amount = amt - fee_amount
    
    return {
        "total_amount": str(amt),
        "fee_amount": str(fee_amount),
        "net_amount": str(net_amount),
        "fee_rate": str(fee_rate)
    }