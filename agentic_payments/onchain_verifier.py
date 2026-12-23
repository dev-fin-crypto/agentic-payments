from __future__ import annotations

import json
import os
import threading
import urllib.request
from dataclasses import dataclass
from typing import Optional

BASE_MAINNET_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
TRANSFER_TOPIC0 = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


@dataclass(frozen=True)
class VerificationResult:
    ok: bool
    reason: str
    tx_hash: Optional[str] = None


class OnchainPaymentVerifier:
    def __init__(
        self,
        rpc_url: Optional[str] = None,
        usdc_contract: Optional[str] = None,
        allow_self_transfer: Optional[bool] = None,
        timeout_sec: float = 10.0,
    ) -> None:
        self.rpc_url = (rpc_url or os.getenv("BASE_RPC_URL") or "https://mainnet.base.org").strip()
        self.usdc_contract = (usdc_contract or os.getenv("BASE_USDC_CONTRACT") or BASE_MAINNET_USDC).lower()
        env_self = os.getenv("X402_ALLOW_SELF_TRANSFER", "0").strip().lower() in {"1", "true", "yes"}
        self.allow_self_transfer = env_self if allow_self_transfer is None else allow_self_transfer
        self.timeout_sec = timeout_sec
        self._lock = threading.Lock()
        self._used_tx_hashes: set[str] = set()

    @staticmethod
    def is_enabled() -> bool:
        return os.getenv("X402_VERIFY_ONCHAIN", "0").strip().lower() in {"1", "true", "yes"}

    @staticmethod
    def extract_tx_hash(proof_header: str) -> Optional[str]:
        for part in proof_header.split(";"):
            if part.startswith("tx="):
                val = part.split("=", 1)[1].strip().lower()
                if val.startswith("0x") and len(val) == 66:
                    return val
        return None

    def _rpc_receipt(self, tx_hash: str) -> Optional[dict]:
        payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "eth_getTransactionReceipt",
                "params": [tx_hash],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            self.rpc_url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "Mozilla/5.0",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data.get("result")

    def verify_usdc_payment_proof(
        self,
        proof_header: str,
        expected_recipient: str,
        expected_amount_usdc: str,
        consume_replay: bool = True,
    ) -> VerificationResult:
        tx_hash = self.extract_tx_hash(proof_header)
        if not tx_hash:
            return VerificationResult(False, "Missing or invalid tx hash in X-Payment proof.")

        with self._lock:
            if tx_hash in self._used_tx_hashes:
                return VerificationResult(False, "Transaction hash has already been used.")

        try:
            receipt = self._rpc_receipt(tx_hash)
        except Exception as exc:
            return VerificationResult(False, f"RPC lookup failed: {exc}", tx_hash=tx_hash)

        if not receipt:
            return VerificationResult(False, "Transaction receipt not found yet.", tx_hash=tx_hash)
        if receipt.get("status") != "0x1":
            return VerificationResult(False, "Transaction did not succeed on-chain.", tx_hash=tx_hash)

        expected_to = expected_recipient.lower()
        expected_raw = int(round(float(expected_amount_usdc) * 1_000_000))
        matched_transfer = False

        for log in receipt.get("logs", []):
            if str(log.get("address", "")).lower() != self.usdc_contract:
                continue
            topics = [str(t).lower() for t in log.get("topics", [])]
            if len(topics) < 3 or topics[0] != TRANSFER_TOPIC0:
                continue
            src = "0x" + topics[1][-40:]
            dst = "0x" + topics[2][-40:]
            if src == dst and not self.allow_self_transfer:
                continue
            if dst != expected_to:
                continue
            raw_value = int(str(log.get("data", "0x0")), 16)
            if raw_value >= expected_raw:
                matched_transfer = True
                break

        if not matched_transfer:
            return VerificationResult(False, "No matching USDC Transfer log found.", tx_hash=tx_hash)

        if consume_replay:
            with self._lock:
                self._used_tx_hashes.add(tx_hash)

        return VerificationResult(True, "Verified on-chain.", tx_hash=tx_hash)