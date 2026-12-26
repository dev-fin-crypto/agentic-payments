# Copyright (c) 2026 Agentic Payments Authors
# Distributed under the terms of the MIT License.

from decimal import Decimal
import sqlite3
import time

from fastapi.testclient import TestClient

from agentic_payments.guard import GuardConfig
from agentic_payments.http_app import create_app
from agentic_payments.liquidity import LiquidityConfig, LiquidityPremiumEngine
from agentic_payments.pipeline import DEFAULT_BUILDER_CODE, PaymentIntentPipeline
from agentic_payments.subscriptions import (
    SubscriptionManager,
    TIER_COMMUNITY,
    TIER_ENTERPRISE,
)


def _build_client(max_amount: Decimal = Decimal("500.00")) -> tuple[TestClient, str]:
    subs = SubscriptionManager(default_tier=TIER_COMMUNITY)
    subs.register_api_key("sk_enterprise_01", TIER_ENTERPRISE)

    allowed_recipient = "0xRec1p1ent0000000000000000000000000000001"
    guard = GuardConfig(
        max_amount,
        [allowed_recipient],
        DEFAULT_BUILDER_CODE,
    )
    liquidity = LiquidityPremiumEngine(
        LiquidityConfig(
            premium_rate=Decimal("0.001"),
            min_premium_usdc=Decimal("0.0005"),
            max_premium_usdc=Decimal("1.0000"),
        )
    )
    pipeline = PaymentIntentPipeline(
        subscription_manager=subs,
        guard_config=guard,
        liquidity_engine=liquidity,
    )
    return TestClient(create_app(pipeline=pipeline)), allowed_recipient


def test_http_402_challenge_and_200_base_flow():
    client, recipient = _build_client()
    payload = {
        "intent_id": "pi_http_001",
        "amount_usdc": "100.00",
        "recipient": recipient,
        "builder_code": "0xbc46z84t",
        "instant_settlement": False,
        "session_key_authorized": False,
    }

    resp_402 = client.post("/v1/intents/execute", json=payload)
    assert resp_402.status_code == 402
    data_402 = resp_402.json()
    assert data_402["protocol"] == "x402-agentpay/1.0"
    assert data_402["builder_code"] == "bc_jt46z84t"
    assert data_402["amounts"]["fee_025_usdc"] == "0.250000"
    assert data_402["amounts"]["recipient_usdc"] == "99.750000"
    assert data_402["amounts"]["liquidity_premium_usdc"] == "0.000000"
    assert data_402["amounts"]["total_usdc"] == "100.000000"

    proof = f"x-payment:v1;intent=pi_http_001;total_usdc={data_402['amounts']['total_usdc']}"
    resp_200 = client.post("/v1/intents/execute", json=payload, headers={"X-Payment": proof})
    assert resp_200.status_code == 200
    data_200 = resp_200.json()
    assert data_200["amounts"]["total_usdc"] == "100.000000"
    assert "total_usdc=100.000000" in data_200["payment_proof"]


def test_http_200_instant_settlement_liquidity_premium():
    client, recipient = _build_client()
    payload = {
        "intent_id": "pi_http_002",
        "amount_usdc": "25.00",
        "recipient": recipient,
        "builder_code": "0xbc46z84t",
        "instant_settlement": True,
        "session_key_authorized": True,
    }
    headers = {"X-API-Key": "sk_enterprise_01", "X-Payment": "x-payment:v1;intent=pi_http_002"}

    resp = client.post("/v1/intents/execute", json=payload, headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["zero_latency"] is True
    assert body["amounts"]["fee_025_usdc"] == "0.062500"
    assert body["amounts"]["liquidity_premium_usdc"] == "0.025000"
    assert body["amounts"]["total_usdc"] == "25.025000"


def test_http_429_community_vs_enterprise():
    client, recipient = _build_client()

    for i in range(5):
        r = client.post(
            "/v1/intents/execute",
            json={
                "intent_id": f"pi_ent_{i}",
                "amount_usdc": "5.00",
                "recipient": recipient,
                "builder_code": "0xbc46z84t",
            },
            headers={"X-API-Key": "sk_enterprise_01", "X-Payment": f"x-payment:v1;ent_{i}"},
        )
        assert r.status_code == 200

    time.sleep(1.05)

    comm_1 = client.post(
        "/v1/intents/execute",
        json={
            "intent_id": "pi_comm_1",
            "amount_usdc": "5.00",
            "recipient": recipient,
            "builder_code": "0xbc46z84t",
        },
        headers={"X-Payment": "x-payment:v1;comm_1"},
    )
    assert comm_1.status_code == 200

    comm_2 = client.post(
        "/v1/intents/execute",
        json={
            "intent_id": "pi_comm_2",
            "amount_usdc": "5.00",
            "recipient": recipient,
            "builder_code": "0xbc46z84t",
        },
        headers={"X-Payment": "x-payment:v1;comm_2"},
    )
    assert comm_2.status_code == 200

    overflow_comm = client.post(
        "/v1/intents/execute",
        json={
            "intent_id": "pi_comm_3",
            "amount_usdc": "5.00",
            "recipient": recipient,
            "builder_code": "0xbc46z84t",
        },
        headers={"X-Payment": "x-payment:v1;comm_3"},
    )
    assert overflow_comm.status_code == 429
    assert overflow_comm.json()["error_code"] == "RATE_LIMIT_EXCEEDED"
    assert "Retry-After" in overflow_comm.headers


def test_http_guardrails_400_403():
    client, valid_recipient = _build_client(max_amount=Decimal("200.00"))
    headers = {"X-API-Key": "sk_enterprise_01"}

    r_amt = client.post(
        "/v1/intents/execute",
        json={
            "intent_id": "pi_g_amt",
            "amount_usdc": "200.01",
            "recipient": valid_recipient,
            "builder_code": "0xbc46z84t",
        },
        headers=headers,
    )
    assert r_amt.status_code == 400
    assert r_amt.json()["error_code"] == "MAX_AMOUNT_EXCEEDED"

    r_rec = client.post(
        "/v1/intents/execute",
        json={
            "intent_id": "pi_g_rec",
            "amount_usdc": "10.00",
            "recipient": "0xUnlisted00000000000000000000000000000000",
            "builder_code": "0xbc46z84t",
        },
        headers=headers,
    )
    assert r_rec.status_code == 403
    assert r_rec.json()["error_code"] == "RECIPIENT_NOT_ALLOWED"

    r_bc = client.post(
        "/v1/intents/execute",
        json={
            "intent_id": "pi_g_bc",
            "amount_usdc": "10.00",
            "recipient": valid_recipient,
            "builder_code": "0xinvalid",
        },
        headers=headers,
    )
    assert r_bc.status_code == 400
    assert r_bc.json()["error_code"] == "INVALID_BUILDER_CODE"


def test_http_409_duplicate_tx_hash_and_metrics(tmp_path, monkeypatch):
    """Verify atomic tx_hash deduplication (409) and SQLite cumulative metrics."""
    db_file = tmp_path / "gateway_state.db"
    monkeypatch.setenv("GATEWAY_DB_PATH", str(db_file))

    client, recipient = _build_client()
    payload = {
        "intent_id": "pi_http_dup_001",
        "amount_usdc": "100.00",
        "recipient": recipient,
        "builder_code": "0xbc46z84t",
        "instant_settlement": False,
        "session_key_authorized": False,
    }
    tx_hash = "0x" + "a" * 64
    headers = {"X-Payment": f"x-payment:v1;intent=pi_http_dup_001;tx={tx_hash}"}

    with client:
        first = client.post("/v1/intents/execute", json=payload, headers=headers)
        assert first.status_code == 200

        duplicate = client.post("/v1/intents/execute", json=payload, headers=headers)
        assert duplicate.status_code == 409
        assert duplicate.json()["error_code"] == "DUPLICATE_TX_HASH"

    conn = sqlite3.connect(str(db_file))
    try:
        row = conn.execute(
            """
            SELECT requests_total, gmv_usdc, fee_025_usdc, liquidity_premium_usdc
            FROM gateway_metrics
            WHERE builder_code = ? AND recipient = ?
            """,
            ("bc_jt46z84t", "0x5d0BB75312FDe8A27cde8cC2A699C4df875706B0"),
        ).fetchone()
    finally:
        conn.close()

    assert row is not None
    assert row[0] == 1
    assert row[1] == "100.000000"
    assert row[2] == "0.250000"
    assert row[3] == "0.000000"