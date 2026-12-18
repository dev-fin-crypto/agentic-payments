# Agentic Payments (`x402-agentpay/1.0`)

A lightweight FastAPI payment gateway implementing the **`x402-agentpay/1.0`** payment intent pipeline on Base. It handles HTTP `402 Payment Required` quotes, `Decimal`-precise USDC fee splitting, optional instant-settlement liquidity premiums, subscription tier rate limiting, and canonical Base builder code validation.

## Quick Start (2 Minutes)

### 1. Environment Setup
Create a local `.env` file in the repository root (never commit it):

```env
PRIVATE_KEY=0xYOUR_PRIVATE_KEY
PUBLIC_ADDRESS=0xYOUR_PUBLIC_ADDRESS
RPC_URL=https://sepolia.base.org
```

*(Optional overrides for production)*:
- `TREASURY_ADDRESS` / `RELAYER_ADDRESS` — defaults to `PUBLIC_ADDRESS` if unset.
- `ALLOWED_RECIPIENTS` — comma-separated EVM allowlist (defaults to `TREASURY_ADDRESS`, `PUBLIC_ADDRESS`, and the primary treasury wallet).
- `ENTERPRISE_API_KEYS` — comma-separated API keys assigned to the `enterprise` tier (`50` RPS).
- `COMMUNITY_MAX_RPS` / `ENTERPRISE_MAX_RPS` — custom rate limits (defaults: `2` and `50` RPS).

### 2. Run Tests
```powershell
python -m pytest
```

### 3. Start the Gateway
```powershell
uvicorn agentic_payments.http_app:app --host 0.0.0.0 --port 8000
```

---

## Usage: `x402` Flow Example

The gateway endpoint `POST /v1/intents/execute` operates in two legs:
1. **Quote (`402 Payment Required`)** — send the payment intent without `X-Payment` to receive the exact fee breakdown and challenge.
2. **Settle (`200 OK`)** — retry the same intent with the `X-Payment` proof header to receive a signed receipt (`X-Payment-Receipt`).

### Step 1: Request a `402` Quote
```bash
curl -X POST http://127.0.0.1:8000/v1/intents/execute \
  -H "Content-Type: application/json" \
  -d '{
    "intent_id": "pi_demo_001",
    "amount_usdc": "100.00",
    "recipient": "0xYOUR_RECIPIENT_ADDRESS",
    "builder_code": "bc_jt46z84t",
    "instant_settlement": true,
    "session_key_authorized": true
  }'
```

### Step 2: Settle with `X-Payment` Proof (`200 OK`)
```bash
curl -X POST http://127.0.0.1:8000/v1/intents/execute \
  -H "Content-Type: application/json" \
  -H "X-Payment: x-payment:v1;intent=pi_demo_001;total_usdc=100.100000" \
  -d '{
    "intent_id": "pi_demo_001",
    "amount_usdc": "100.00",
    "recipient": "0xYOUR_RECIPIENT_ADDRESS",
    "builder_code": "bc_jt46z84t",
    "instant_settlement": true,
    "session_key_authorized": true
  }'
```

---

## Fee & Builder Code Rules

All calculations use `Decimal` arithmetic quantized to 6 decimals (`0.000001` USDC):

| Component | Rate | Example on `100.00` USDC |
| :--- | :--- | :--- |
| **Protocol Fee** (`fee_025_usdc`) | `0.25%` | `0.250000` |
| **Recipient Net** (`recipient_usdc`) | `99.75%` | `99.750000` |
| **Liquidity Premium** (`liquidity_premium_usdc`, optional) | `0.10%` (only if `instant_settlement` & `session_key_authorized` are `true`) | `0.100000` |
| **Total Charge** (`total_usdc`) | Net + Protocol Fee + Premium | `100.100000` |

- **Canonical Builder Code:** `bc_jt46z84t` (returned in all quotes and receipts).
- **Backward Compatibility:** legacy `0xbc46z84t` is accepted on incoming requests and normalized to `bc_jt46z84t`.

---

## Rate Limiting & Telemetry

- **Subscription Tiers:**
  - `community` (default): `2` RPS
  - `enterprise` (via `X-API-Key` or `Authorization: Bearer <key>`): `50` RPS
  - Exceeding limits returns `429 Too Many Requests` with `Retry-After: 1`.
- **Structured Logging:** every `200` settlement logs a JSON event to `agentic_payments.http_app` containing `gmv_usdc`, `fee_025_usdc`, `liquidity_premium_usdc`, `settled_count`, and rolling `rps`.

---

## Companion / Legacy TypeScript SDK (`agentic-payments-guard`)

[![npm version](https://img.shields.io/npm/v/agentic-payments-guard.svg)](https://www.npmjs.com/package/agentic-payments-guard)
[![license](https://img.shields.io/github/license/dev-fin-crypto/agentic-payments.svg)](LICENSE)

A lightweight TypeScript SDK and modular smart contract system designed to secure autonomous AI agent transactions on Ethereum & L2s. Enforce strict spending limits, utilize ephemeral session keys, and integrate ERC-4337 smart accounts effortlessly.

### Features

- **ERC-4337 Smart Account Compatibility**: Secure agent operations via Safe modular accounts.
- **Spend Limit Guardrails**: Real-time simulation and on-chain validation of USDC daily spend limits.
- **Ephemeral Session Keys**: Authorize autonomous agent actions safely without exposing master private keys.
- **TypeScript First**: Fully typed client configuration and seamless developer experience.

### Installation

```bash
npm install agentic-payments-guard
```

### Quick Start

```typescript
import { SpendLimitClient } from "agentic-payments-guard";

const client = new SpendLimitClient({
  privateKey: "0xYOUR_PRIVATE_KEY",
  moduleAddress: "0x4939abee6cf623b680a97a059c400b5081a3bd1e",
  usdcAddress: "0x94a9D9AC8a22534e3FaCa9F4e7F2E2cf85d5E4C8" // Sepolia USDC
});

async function run() {
  // Check remaining allowance
  const allowance = await client.getRemainingAllowance("0xB03A0e6B64060225427dBca74DD9e7ec651386c3");
  console.log(`Remaining Allowance: ${allowance}`);

  // Simulate agent spend
  const isAllowed = await client.simulateSpend("0xB03A0e6B64060225427dBca74DD9e7ec651386c3", "10");
  console.log(`Spend allowed: ${isAllowed}`);
}

run();
```

### Running Tests

Compile TypeScript files and run integration tests:

```bash
npx tsc
node dist/scripts/testSdkE2E.js
node dist/scripts/testSdkClient.js
```

---

## License

Distributed under the MIT License. See `LICENSE` for more information.