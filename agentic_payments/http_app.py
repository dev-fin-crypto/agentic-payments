# Copyright (c) 2026 Agentic Payments Authors
# Distributed under the terms of the MIT License.

from decimal import Decimal, InvalidOperation
import hashlib
from typing import Any, Dict, Optional

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from agentic_payments.pipeline import (
    DEFAULT_BUILDER_CODE,
    PaymentIntent,
    PaymentIntentPipeline,
    PipelineError,
    USDC_QUANT,
)


class IntentPayload(BaseModel):
    intent_id: str = Field(..., min_length=1)
    amount_usdc: str
    recipient: str = Field(..., min_length=1)
    builder_code: Optional[str] = DEFAULT_BUILDER_CODE
    instant_settlement: bool = False
    session_key_authorized: bool = False
    metadata: Dict[str, Any] = Field(default_factory=dict)


def _format_proof(
    intent_id: str,
    challenge_or_receipt: Dict[str, Any],
    payment_proof: str,
) -> str:
    amounts = challenge_or_receipt["amounts"]
    digest = hashlib.sha256(f"{intent_id}:{payment_proof}".encode("utf-8")).hexdigest()[:16]
    zero_latency = "1" if challenge_or_receipt.get("zero_latency") else "0"
    return (
        f"x-payment:v1;intent={intent_id};"
        f"total_usdc={amounts['total_usdc']};"
        f"builder={challenge_or_receipt['builder_code']};"
        f"zero_latency={zero_latency};sig={digest}"
    )


def _error_response(
    status_code: int,
    error_code: str,
    message: str,
    details: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> JSONResponse:
    body = {
        "status": "rejected",
        "status_code": status_code,
        "error_code": error_code,
        "message": message,
        "details": details or {},
    }
    return JSONResponse(status_code=status_code, content=body, headers=headers)


def create_app(pipeline: Optional[PaymentIntentPipeline] = None) -> FastAPI:
    gateway_pipeline = pipeline or PaymentIntentPipeline()
    settled_intents: Dict[str, str] = {}

    app = FastAPI(title="Agentic Payments x402 Gateway", version="1.0.0")

    @app.post("/v1/intents/execute")
    async def execute_intent(
        payload: IntentPayload,
        request: Request,
        x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
        authorization: Optional[str] = Header(default=None, alias="Authorization"),
        x_payment: Optional[str] = Header(default=None, alias="X-Payment"),
    ) -> JSONResponse:
        api_key = x_api_key
        if not api_key and authorization and authorization.lower().startswith("bearer "):
            api_key = authorization[7:].strip()

        # Validate amount format without losing Decimal precision
        try:
            parsed_amount = Decimal(str(payload.amount_usdc).strip())
        except (InvalidOperation, ValueError):
            return _error_response(
                status_code=400,
                error_code="INVALID_AMOUNT_FORMAT",
                message="Invalid amount_usdc decimal format.",
                details={"amount_usdc": payload.amount_usdc},
            )

        if not parsed_amount.is_finite() or parsed_amount <= Decimal("0"):
            return _error_response(
                status_code=400,
                error_code="INVALID_AMOUNT",
                message="Payment amount must be greater than zero.",
                details={"amount_usdc": str(parsed_amount)},
            )

        intent = PaymentIntent(
            intent_id=payload.intent_id,
            amount_usdc=(
                parsed_amount.quantize(USDC_QUANT)
                if parsed_amount.as_tuple().exponent < -6
                else parsed_amount
            ),
            recipient=payload.recipient,
            builder_code=payload.builder_code,
            api_key=api_key,
            instant_settlement=payload.instant_settlement,
            session_key_authorized=payload.session_key_authorized,
            metadata=payload.metadata,
        )

        # First leg without X-Payment proof: return HTTP 402 challenge from pipeline quote
        if x_payment is None and payload.intent_id not in settled_intents:
            try:
                quote = gateway_pipeline.process(intent)
            except PipelineError as exc:
                headers = {"Retry-After": "1"} if exc.status_code == 429 else None
                return JSONResponse(
                    status_code=exc.status_code,
                    content=exc.to_402_payload(),
                    headers=headers,
                )

            challenge = quote.to_402_challenge_or_receipt()
            challenge["payment_required"] = {
                "protocol": "x402-agentpay/1.0",
                "header": "X-Payment",
                "amount_usdc": challenge["amounts"]["total_usdc"],
                "builder_code": challenge["builder_code"],
                "instant_settlement": payload.instant_settlement,
                "session_key_authorized": payload.session_key_authorized,
            }
            return JSONResponse(status_code=402, content=challenge)

        # Second leg with X-Payment proof: validate proof format and settle through pipeline
        if x_payment is not None and not x_payment.startswith("x-payment:v1;"):
            return _error_response(
                status_code=400,
                error_code="INVALID_PAYMENT_PROOF",
                message="Malformed X-Payment proof header.",
            )

        try:
            receipt_data = gateway_pipeline.process(intent)
        except PipelineError as exc:
            headers = {"Retry-After": "1"} if exc.status_code == 429 else None
            return JSONResponse(
                status_code=exc.status_code,
                content=exc.to_402_payload(),
                headers=headers,
            )

        receipt = receipt_data.to_402_challenge_or_receipt()
        proof_token = x_payment or settled_intents.get(payload.intent_id) or "x-payment:v1;settled=1"
        receipt["payment_proof"] = _format_proof(payload.intent_id, receipt, proof_token)
        if x_payment is not None:
            settled_intents[payload.intent_id] = x_payment

        return JSONResponse(
            status_code=200,
            content=receipt,
            headers={"X-Payment-Receipt": receipt["payment_proof"]},
        )

    return app


app = create_app()