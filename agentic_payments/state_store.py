# Copyright (c) 2026 Agentic Payments Authors
# Distributed under the terms of the MIT License.

from decimal import Decimal
from pathlib import Path
import sqlite3
import threading
from typing import Optional

from agentic_payments.pipeline import USDC_QUANT


class GatewayStateStore:
    """SQLite persistence layer for tx deduplication and cumulative gateway metrics."""

    def __init__(self, db_path: str = "data/gateway_state.db") -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None

    def open_wal(self) -> None:
        """Open SQLite connection with WAL journal mode and initialize tables."""
        with self._lock:
            if self._conn is not None:
                return
            path = Path(self.db_path)
            if path.parent and str(path.parent) not in ("", "."):
                path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(path), check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_tx_hashes (
                    tx_hash TEXT PRIMARY KEY,
                    intent_id TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS gateway_metrics (
                    builder_code TEXT NOT NULL,
                    recipient TEXT NOT NULL,
                    requests_total INTEGER NOT NULL DEFAULT 0,
                    gmv_usdc TEXT NOT NULL DEFAULT '0.000000',
                    fee_025_usdc TEXT NOT NULL DEFAULT '0.000000',
                    liquidity_premium_usdc TEXT NOT NULL DEFAULT '0.000000',
                    PRIMARY KEY (builder_code, recipient)
                )
                """
            )
            conn.commit()
            self._conn = conn

    def close(self) -> None:
        """Close the SQLite connection if open."""
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def check_and_record_tx_hash(self, tx_hash: str, intent_id: str) -> bool:
        """Atomically record tx_hash; return False if already present."""
        with self._lock:
            if self._conn is None:
                self.open_wal()
            assert self._conn is not None
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO seen_tx_hashes (tx_hash, intent_id, created_at) VALUES (?, ?, julianday('now'))",
                (tx_hash, intent_id),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def release_tx_hash(self, tx_hash: str) -> None:
        """Remove a reserved tx_hash when verification or pipeline processing fails."""
        with self._lock:
            if self._conn is None:
                return
            self._conn.execute("DELETE FROM seen_tx_hashes WHERE tx_hash = ?", (tx_hash,))
            self._conn.commit()

    def record_settlement_metrics(
        self,
        builder_code: str,
        recipient: str,
        requests_total_delta: int,
        gmv_usdc: Decimal,
        fee_025_usdc: Decimal,
        liquidity_premium_usdc: Decimal,
        tx_gmv_usdc: Decimal,
        tx_fee_025_usdc: Decimal,
        tx_liquidity_premium_usdc: Decimal,
    ) -> None:
        """Persist cumulative USDC metrics formatted to 6 decimal places."""
        with self._lock:
            if self._conn is None:
                self.open_wal()
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT requests_total, gmv_usdc, fee_025_usdc, liquidity_premium_usdc FROM gateway_metrics WHERE builder_code = ? AND recipient = ?",
                (builder_code, recipient),
            ).fetchone()
            if row is None:
                next_requests = requests_total_delta
                next_gmv = tx_gmv_usdc.quantize(USDC_QUANT)
                next_fee = tx_fee_025_usdc.quantize(USDC_QUANT)
                next_liq = tx_liquidity_premium_usdc.quantize(USDC_QUANT)
            else:
                next_requests = int(row[0]) + requests_total_delta
                next_gmv = (Decimal(row[1]) + tx_gmv_usdc).quantize(USDC_QUANT)
                next_fee = (Decimal(row[2]) + tx_fee_025_usdc).quantize(USDC_QUANT)
                next_liq = (Decimal(row[3]) + tx_liquidity_premium_usdc).quantize(USDC_QUANT)
            self._conn.execute(
                """
                INSERT INTO gateway_metrics (builder_code, recipient, requests_total, gmv_usdc, fee_025_usdc, liquidity_premium_usdc)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(builder_code, recipient) DO UPDATE SET
                    requests_total = excluded.requests_total,
                    gmv_usdc = excluded.gmv_usdc,
                    fee_025_usdc = excluded.fee_025_usdc,
                    liquidity_premium_usdc = excluded.liquidity_premium_usdc
                """,
                (
                    builder_code,
                    recipient,
                    next_requests,
                    f"{next_gmv:.6f}",
                    f"{next_fee:.6f}",
                    f"{next_liq:.6f}",
                ),
            )
            self._conn.commit()