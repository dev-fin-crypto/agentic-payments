# Copyright (c) 2026 Agentic Payments Authors
# Distributed under the terms of the MIT License.

from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any, AsyncIterator, Deque, Dict, List, Optional

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from agentic_payments.guard import GuardConfig
from agentic_payments.onchain_verifier import OnchainPaymentVerifier
from agentic_payments.pipeline import (
    DEFAULT_BUILDER_CODE,
    PaymentIntent,
    PaymentIntentPipeline,
    PipelineError,
    USDC_QUANT,
    _DEFAULT_RELAYER,
    _DEFAULT_TREASURY,
)
from agentic_payments.state_store import GatewayStateStore
from agentic_payments.subscriptions import (
    SubscriptionManager,
    SubscriptionTier,
    TIER_COMMUNITY,
    TIER_ENTERPRISE,
)

logger = logging.getLogger("agentic_payments.http_app")

DEFAULT_DB_PATH = "data/gateway_state.db"
DEFAULT_BUILDER_METRICS_CODE = "bc_jt46z84t"
DEFAULT_TREASURY_RECIPIENT = "0x5d0BB75312FDe8A27cde8cC2A699C4df875706B0"
_ZERO_PLACEHOLDERS = {
    "0x000000000000000000000000000000000000dead",
    "0x000000000000000000000000000000000000beef",
}
_TX_HASH_RE = re.compile(r"0x[a-fA-F0-9]{64}")


class IntentPayload(BaseModel):
    intent_id: str = Field(..., min_length=1)
    amount_usdc: str
    recipient: str = Field(..., min_length=1)
    builder_code: Optional[str] = DEFAULT_BUILDER_CODE
    instant_settlement: bool = False
    session_key_authorized: bool = False
    metadata: Dict[str, Any] = Field(default_factory=dict)


@dataclass
class GatewayMetrics:
    """Aggregated gateway telemetry for GMV, fees, liquidity premiums, and RPS."""

    gmv_usdc: Decimal = Decimal("0.000000")
    fee_025_usdc: Decimal = Decimal("0.000000")
    liquidity_premium_usdc: Decimal = Decimal("0.000000")
    settled_count: int = 0
    status_counts: Dict[int, int] = None  # type: ignore[assignment]
    tier_requests: Dict[str, int] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.status_counts is None:
            self.status_counts = {}
        if self.tier_requests is None:
            self.tier_requests = {"community": 0, "enterprise": 0}


class MetricsTracker:
    """Thread-safe tracker computing rolling RPS and cumulative USDC revenue metrics."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._timestamps: Deque[float] = deque()
        self.metrics = GatewayMetrics()

    def record_request(self, status_code: int, tier_name: Optional[str] = None) -> int:
        now = time.time()
        window_start = now - 1.0
        with self._lock:
            while self._timestamps and self._timestamps[0] <= window_start:
                self._timestamps.popleft()
            self._timestamps.append(now)
            current_rps = len(self._timestamps)
            self.metrics.status_counts[status_code] = (
                self.metrics.status_counts.get(status_code, 0) + 1
            )
            if tier_name:
                self.metrics.tier_requests[tier_name] = (
                    self.metrics.tier_requests.get(tier_name, 0) + 1
                )
            return current_rps

    def record_settlement(
        self,
        intent_id: str,
        tier_name: str,
        total_usdc: Decimal,
        fee_025_usdc: Decimal,
        liquidity_premium_usdc: Decimal,
        current_rps: int,
    ) -> Dict[str, Any]:
        with self._lock:
            self.metrics.settled_count += 1
            self.metrics.gmv_usdc = (self.metrics.gmv_usdc + total_usdc).quantize(USDC_QUANT)
            self.metrics.fee_025_usdc = (
                self.metrics.fee_025_usdc + fee_025_usdc
            ).quantize(USDC_QUANT)
            self.metrics.liquidity_premium_usdc = (
                self.metrics.liquidity_premium_usdc + liquidity_premium_usdc
            ).quantize(USDC_QUANT)

            snapshot = {
                "event": "intent_settled",
                "intent_id": intent_id,
                "tier": tier_name,
                "rps": current_rps,
                "tx_total_usdc": str(total_usdc.quantize(USDC_QUANT)),
                "tx_fee_025_usdc": str(fee_025_usdc.quantize(USDC_QUANT)),
                "tx_liquidity_premium_usdc": str(liquidity_premium_usdc.quantize(USDC_QUANT)),
                "gmv_usdc": str(self.metrics.gmv_usdc),
                "fee_025_usdc": str(self.metrics.fee_025_usdc),
                "liquidity_premium_usdc": str(self.metrics.liquidity_premium_usdc),
                "settled_count": self.metrics.settled_count,
            }
        logger.info(json.dumps(snapshot, sort_keys=True))
        return snapshot


def _extract_tx_hash(intent_id: str, payment_proof: str) -> str:
    """Extract an on-chain tx hash from X-Payment proof or derive a deterministic key."""
    match = _TX_HASH_RE.search(payment_proof)
    if match:
        return match.group(0).lower()
    digest = hashlib.sha256(f"{intent_id}:{payment_proof}".encode("utf-8")).hexdigest()
    return f"0x{digest}"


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


def _ensure_dotenv_loaded() -> None:
    env_path = Path(".env")
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip("'").strip('"')
        if k and k not in os.environ:
            os.environ[k] = v


def _resolve_db_path() -> str:
    """Resolve the SQLite state database path from GATEWAY_DB_PATH."""
    _ensure_dotenv_loaded()
    raw_path = os.environ.get("GATEWAY_DB_PATH", DEFAULT_DB_PATH).strip()
    return raw_path or DEFAULT_DB_PATH


def _resolve_allowed_recipients() -> List[str]:
    _ensure_dotenv_loaded()
    raw_list = os.environ.get("ALLOWED_RECIPIENTS", "")
    parsed = [item.strip() for item in raw_list.split(",") if item.strip()]
    if parsed:
        return parsed

    fallback: List[str] = []
    for candidate in (
        os.environ.get("TREASURY_ADDRESS", "").strip(),
        os.environ.get("PUBLIC_ADDRESS", "").strip(),
        DEFAULT_TREASURY_RECIPIENT,
    ):
        if (
            candidate
            and candidate.lower() not in _ZERO_PLACEHOLDERS
            and candidate.lower() not in {x.lower() for x in fallback}
        ):
            fallback.append(candidate)
    return fallback


def _build_subscription_manager() -> SubscriptionManager:
    _ensure_dotenv_loaded()
    try:
        comm_rps = int(os.environ.get("COMMUNITY_MAX_RPS", str(TIER_COMMUNITY.max_rps)))
    except ValueError:
        comm_rps = TIER_COMMUNITY.max_rps
    try:
        ent_rps = int(os.environ.get("ENTERPRISE_MAX_RPS", str(TIER_ENTERPRISE.max_rps)))
    except ValueError:
        ent_rps = TIER_ENTERPRISE.max_rps

    community_tier = SubscriptionTier(
        name=TIER_COMMUNITY.name,
        max_rps=max(1, comm_rps),
        is_enterprise=False,
    )
    enterprise_tier = SubscriptionTier(
        name=TIER_ENTERPRISE.name,
        max_rps=max(1, ent_rps),
        is_enterprise=True,
    )

    manager = SubscriptionManager(default_tier=community_tier)
    raw_keys = os.environ.get("ENTERPRISE_API_KEYS", "")
    for key in [k.strip() for k in raw_keys.split(",") if k.strip()]:
        manager.register_api_key(key, enterprise_tier)
    return manager


def _build_default_pipeline() -> PaymentIntentPipeline:
    allowed_recipients = _resolve_allowed_recipients()
    guard = GuardConfig(
        max_amount_per_tx=Decimal("1000.00"),
        allowed_recipients=allowed_recipients,
        required_builder_code=DEFAULT_BUILDER_CODE,
    )
    return PaymentIntentPipeline(
        subscription_manager=_build_subscription_manager(),
        guard_config=guard,
        treasury_address=_DEFAULT_TREASURY,
        relayer_address=_DEFAULT_RELAYER,
    )


def create_app(
    pipeline: Optional[PaymentIntentPipeline] = None,
    state_store: Optional[GatewayStateStore] = None,
) -> FastAPI:
    """Create the FastAPI x402 gateway application with SQLite state persistence."""
    gateway_pipeline = pipeline or _build_default_pipeline()
    settled_intents: Dict[str, str] = {}
    onchain_verifier = OnchainPaymentVerifier()
    metrics_tracker = MetricsTracker()
    store_holder: Dict[str, Optional[GatewayStateStore]] = {"store": state_store}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        store = store_holder["store"]
        if store is None:
            db_path = _resolve_db_path()
            store = GatewayStateStore(db_path=db_path)
            store_holder["store"] = store
        store.open_wal()
        app.state.state_store = store
        try:
            yield
        finally:
            store.close()

    app = FastAPI(
        title="Agentic Payments x402 Gateway",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.metrics_tracker = metrics_tracker
    app.state.state_store = store_holder["store"]

    def _get_store() -> GatewayStateStore:
        store = getattr(app.state, "state_store", None) or store_holder["store"]
        if store is None:
            store = GatewayStateStore(db_path=_resolve_db_path())
            store.open_wal()
            store_holder["store"] = store
            app.state.state_store = store
        return store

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

        tier_name = gateway_pipeline.subscriptions.get_tier_for_key(api_key).name

        # Validate amount format without losing Decimal precision
        try:
            parsed_amount = Decimal(str(payload.amount_usdc).strip())
        except (InvalidOperation, ValueError):
            metrics_tracker.record_request(400, tier_name=tier_name)
            return _error_response(
                status_code=400,
                error_code="INVALID_AMOUNT_FORMAT",
                message="Invalid amount_usdc decimal format.",
                details={"amount_usdc": payload.amount_usdc},
            )

        if not parsed_amount.is_finite() or parsed_amount <= Decimal("0"):
            metrics_tracker.record_request(400, tier_name=tier_name)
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
                current_rps = metrics_tracker.record_request(exc.status_code, tier_name=tier_name)
                if exc.status_code == 429:
                    logger.warning(
                        json.dumps(
                            {
                                "event": "rate_limit_exceeded",
                                "intent_id": payload.intent_id,
                                "tier": tier_name,
                                "rps": current_rps,
                            },
                            sort_keys=True,
                        )
                    )
                headers = {"Retry-After": "1"} if exc.status_code == 429 else None
                return JSONResponse(
                    status_code=exc.status_code,
                    content=exc.to_402_payload(),
                    headers=headers,
                )

            metrics_tracker.record_request(402, tier_name=quote.tier_name)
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

        # Second leg with X-Payment proof: validate format and optional on-chain receipt
        if x_payment is not None and not x_payment.startswith("x-payment:v1;"):
            metrics_tracker.record_request(400, tier_name=tier_name)
            return _error_response(
                status_code=400,
                error_code="INVALID_PAYMENT_PROOF",
                message="Malformed X-Payment proof header.",
            )

        store = _get_store()
        tx_hash: Optional[str] = None
        if x_payment is not None:
            tx_hash = _extract_tx_hash(payload.intent_id, x_payment)
            try:
                is_new_tx = store.check_and_record_tx_hash(
                    tx_hash=tx_hash,
                    intent_id=payload.intent_id,
                )
            except sqlite3.IntegrityError:
                is_new_tx = False
            if not is_new_tx:
                metrics_tracker.record_request(409, tier_name=tier_name)
                return _error_response(
                    status_code=409,
                    error_code="DUPLICATE_TX_HASH",
                    message="Transaction hash has already been processed.",
                    details={"tx_hash": tx_hash, "intent_id": payload.intent_id},
                )

        if x_payment is not None and onchain_verifier.is_enabled():
            verification = onchain_verifier.verify_usdc_payment_proof(
                proof_header=x_payment,
                expected_recipient=payload.recipient,
                expected_amount_usdc=str(intent.amount_usdc),
            )
            if not verification.ok:
                if tx_hash is not None:
                    store.release_tx_hash(tx_hash)
                metrics_tracker.record_request(400, tier_name=tier_name)
                return _error_response(
                    status_code=400,
                    error_code="INVALID_PAYMENT_PROOF",
                    message=verification.reason,
                )

        try:
            receipt_data = gateway_pipeline.process(intent)
        except PipelineError as exc:
            if tx_hash is not None:
                store.release_tx_hash(tx_hash)
            current_rps = metrics_tracker.record_request(exc.status_code, tier_name=tier_name)
            if exc.status_code == 429:
                logger.warning(
                    json.dumps(
                        {
                            "event": "rate_limit_exceeded",
                            "intent_id": payload.intent_id,
                            "tier": tier_name,
                            "rps": current_rps,
                        },
                        sort_keys=True,
                    )
                )
            headers = {"Retry-After": "1"} if exc.status_code == 429 else None
            return JSONResponse(
                status_code=exc.status_code,
                content=exc.to_402_payload(),
                headers=headers,
            )

        current_rps = metrics_tracker.record_request(200, tier_name=receipt_data.tier_name)
        snapshot = metrics_tracker.record_settlement(
            intent_id=payload.intent_id,
            tier_name=receipt_data.tier_name,
            total_usdc=receipt_data.total_charge_usdc,
            fee_025_usdc=receipt_data.protocol_fee_usdc,
            liquidity_premium_usdc=receipt_data.liquidity_premium_usdc,
            current_rps=current_rps,
        )

        store.record_settlement_metrics(
            builder_code=DEFAULT_BUILDER_METRICS_CODE,
            recipient=DEFAULT_TREASURY_RECIPIENT,
            requests_total_delta=1,
            gmv_usdc=Decimal(snapshot["gmv_usdc"]).quantize(USDC_QUANT),
            fee_025_usdc=Decimal(snapshot["fee_025_usdc"]).quantize(USDC_QUANT),
            liquidity_premium_usdc=Decimal(snapshot["liquidity_premium_usdc"]).quantize(USDC_QUANT),
            tx_gmv_usdc=receipt_data.total_charge_usdc.quantize(USDC_QUANT),
            tx_fee_025_usdc=receipt_data.protocol_fee_usdc.quantize(USDC_QUANT),
            tx_liquidity_premium_usdc=receipt_data.liquidity_premium_usdc.quantize(USDC_QUANT),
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