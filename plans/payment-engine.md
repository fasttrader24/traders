# Payment Engine — Detailed Specification

> **Status: Implemented** — USDT matching, card-to-card, subscription lifecycle, and admin
> verification are live in `backend/app/billing/` (`usdt.py`, `card2card.py`, `subscriptions.py`,
> `plans.py`) with ORM models in `backend/app/models/billing.py`.
>
> USDT subscription payments on **two networks** (TRC20 / TRON and BEP20 / BSC),
> card-to-card (Rial) with admin verification, and the full subscription lifecycle.

---

## 1. Overview & Networks

The platform accepts USDT on two chains so traders can pay from any wallet/exchange:

| Network | Chain ID | USDT Contract | Block time | Explorer API |
|---------|----------|---------------|------------|--------------|
| **TRC20 (TRON)** | Mainnet | `TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t` | ~3s | TronGrid `https://api.trongrid.io` |
| **BEP20 (BSC)** | 56 | `0x55d398326f99059fF775485246999027B3197955` | ~3s | BSC RPC `https://bsc-dataseed.binance.org` + BscScan API |

The platform holds **one deposit wallet per network** (can be the same mnemonic-derived address on each chain). All incoming USDT transfers to these wallets are monitored and matched to user orders.

> Note: USDT transfers on TRC20/BEP20 do **not** reliably support memos. Therefore we use a **unique-amount-suffix** matching strategy (see §3) — robust on both chains.

---

## 2. Data Model

### 2.1 Plans (`billing_plans`)
| Column | Type | Notes |
|--------|------|-------|
| id | int | PK |
| code | str | `free`, `pro`, `elite` |
| name | str | display name |
| price_usdt | numeric | 0 / 15 / 39 |
| price_irr | bigint | Rial equivalent (card-to-card) |
| duration_days | int | 30 |
| features | jsonb | feature flags |

### 2.2 Orders (`payment_orders`)
| Column | Type | Notes |
|--------|------|-------|
| id | int | PK |
| user_id | int | FK |
| plan_id | int | FK |
| method | str | `usdt_trc20` / `usdt_bep20` / `card2card` |
| amount | numeric | exact amount incl. suffix, e.g. 15.07 |
| suffix | int | the cents used for matching, e.g. 7 |
| network | str | `tron` / `bsc` / null |
| status | str | `pending` / `paid` / `expired` / `rejected` |
| tx_hash | str | nullable, filled on confirm |
| receipt_path | str | nullable, card-to-card only |
| assigned_card_id | int | nullable, card-to-card only |
| created_at | timestamptz | |
| expires_at | timestamptz | order validity window (e.g. +2h) |
| confirmed_at | timestamptz | nullable |

### 2.3 Bank Cards (`bank_cards`) — admin managed
| Column | Type | Notes |
|--------|------|-------|
| id | int | PK |
| bank_name | str | e.g. ملت, ملی, صادرات |
| card_number | str | 16 digits |
| holder_name | str | account holder full name |
| active | bool | can be assigned |
| daily_limit_irr | bigint | max Rial/day to avoid bank flags |
| used_today_irr | bigint | rolling daily total |
| created_at | timestamptz | |

### 2.4 Subscriptions (`subscriptions`)
| Column | Type | Notes |
|--------|------|-------|
| id | int | PK |
| user_id | int | FK unique-active |
| plan_id | int | FK |
| status | str | `active` / `grace` / `expired` / `cancelled` |
| started_at | timestamptz | |
| expires_at | timestamptz | |
| grace_until | timestamptz | expires_at + 2 days |
| source_order_id | int | last payment order |

### 2.5 Incoming Transfers (`usdt_transfers`) — audit log
| Column | Type | Notes |
|--------|------|-------|
| id | int | PK |
| network | str | `tron` / `bsc` |
| tx_hash | str | unique |
| from_addr | str | |
| to_addr | str | platform wallet |
| amount | numeric | raw amount |
| matched_order_id | int | nullable |
| block_number | bigint | |
| confirmations | int | |
| status | str | `detected` / `confirmed` / `matched` / `unmatched` |
| detected_at | timestamptz | |

---

## 3. USDT Matching Strategy — Unique Amount Suffix

Because memos aren't reliable on USDT, each order gets a **unique fractional amount** that encodes the order.

### Algorithm
1. Plan price is a base, e.g. Pro = `15.00` USDT.
2. Order is assigned a `suffix` = a unique 2-digit counter scoped to that price (1–99), cycling.
   - Example: order #7 for Pro → amount = `15.07` USDT.
3. The exact `amount` (with suffix) is shown to the user as the amount to transfer.
4. When a transfer arrives, the engine looks up `payment_orders` where
   `amount == transfer.amount` AND `status == 'pending'` AND `method IN (usdt_trc20, usdt_bep20)`
   AND `network == transfer.network` AND `expires_at > now()`.
5. Match found → mark order `paid`, activate subscription, mark transfer `matched`.
6. No match → transfer logged as `unmatched` for manual admin review (refund handling).

### Suffix allocation
- Maintain a Redis set `suffix:used:{price}` of currently-pending suffixes.
- On order creation, pick the lowest free suffix 1–99; release it when the order is paid/expired.
- This supports up to 99 concurrent pending orders per price point — plenty for a signal platform; can extend to 3 digits if needed.

### Edge cases handled
- **Overpayment / underpayment**: if transfer amount doesn't exactly match any pending order, flag `unmatched` for admin.
- **Duplicate tx**: `usdt_transfers.tx_hash` unique constraint prevents double-activation.
- **Late payment**: if transfer arrives after order `expires_at`, still try to match within a 24h grace window, else `unmatched`.
- **Two networks same amount**: `network` column disambiguates; a TRC20 15.07 and a BEP20 15.07 are different orders.

---

## 4. USDT Wallet Monitoring Flow

A background worker (`app/tasks/usdt_scanner.py`) runs two scanners — one per network — polling every ~5–10 seconds.

```mermaid
flowchart TD
    A[USDT Scanner Worker] --> B[TRC20 Scanner - TronGrid]
    A --> C[BEP20 Scanner - BSC RPC]

    B --> B1[GET trc20 transfers to platform wallet since last block]
    B1 --> B2[For each transfer: parse amount, from, tx_hash, block]
    B2 --> B3[Wait 1-2 block confirmations]
    B3 --> D[Match Engine]

    C --> C1[eth_getLogs Transfer events to platform wallet]
    C1 --> C2[For each log: decode amount, from, tx_hash, block]
    C2 --> C3[Wait 3-5 block confirmations]
    C3 --> D

    D --> D1[Insert usdt_transfers if new tx_hash]
    D1 --> D2{Exact amount matches pending order?}
    D2 -- yes --> D3[Mark order paid + activate subscription]
    D2 -- no --> D4[Mark transfer unmatched - admin review]
    D3 --> D5[Send Telegram + in-app notification]
```

### 4.1 TRC20 Scanner (TronGrid)
- Endpoint: `GET https://api.trongrid.io/v1/accounts/{WALLET}/transactions/trc20`
  - params: `contract_address=TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t`, `limit=50`, `only_to=true`, `min_timestamp=...`
- Response contains `data[].transaction_id`, `from`, `to`, `value` (raw, divide by 1e6), `block_timestamp`.
- Track `last_scanned_timestamp` in Redis to avoid re-scanning.
- Confirmation: fetch transaction info, ensure it's in a block ≥ 1 block deep.

### 4.2 BEP20 Scanner (BSC)
- Use JSON-RPC `eth_getLogs`:
  - `address` = USDT contract `0x55d3...`
  - `topics[0]` = `Transfer(address,address,uint256)` signature
  - `topics[2]` = padded platform wallet address (32-byte)
  - `fromBlock` = last scanned block
- Decode `data` (uint256) → divide by 1e6 for USDT amount.
- Confirmation: `eth_blockNumber` - log.blockNumber ≥ 3.
- Optional BscScan API as backup for reliability.

### 4.3 Proxy usage
Both scanners route outbound HTTPS through `ProxyRouter` (same as exchange connectors) so they work from Iran.

### 4.4 Wallet security
- Platform deposit wallet is **deposit-only**; spending key kept in env/secret, never in DB.
- Hot wallet sweep to cold storage is a manual admin action (out of scope for v1, but documented).

---

## 5. Card-to-Card Admin Workflow

```mermaid
sequenceDiagram
    participant U as User
    participant FE as Frontend
    participant API as Backend API
    participant DB as Database
    participant Admin as Admin Panel

    U->>FE: Click Upgrade -> choose Card-to-Card
    FE->>API: POST /payments/card2card/create {plan_id}
    API->>DB: Pick least-loaded active bank card
    API->>DB: Create order status=pending, assigned_card_id
    API-->>FE: Return card (bank, number, holder, amount_irr, order_id)
    FE->>U: Show card details + upload receipt
    U->>U: Bank transfer Rial to card
    U->>FE: Upload receipt image
    FE->>API: POST /payments/card2card/{order_id}/receipt (multipart)
    API->>DB: Store receipt_path, status=pending_review
    API->>Admin: Notify admin (Telegram + panel queue)
    Admin->>API: POST /admin/payments/{order_id}/verify {approve|reject}
    alt approved
        API->>DB: order.status=paid, activate subscription
        API-->>U: Notify active
    else rejected
        API->>DB: order.status=rejected, release card load
        API-->>U: Notify rejection + reason
    end
```

### Card assignment logic
- Among `active=true` cards where `used_today_irr + order_irr ≤ daily_limit_irr`, pick the one with the **lowest `used_today_irr`** (load balancing to avoid bank fraud flags).
- If none available → return "all cards busy, try again shortly" + notify admin.
- `used_today_irr` resets daily via cron (midnight Tehran time).

### Receipt handling
- Receipts stored under `./data/receipts/{order_id}.{ext}` (or MinIO/S3 in prod).
- Allowed: jpg/png/pdf, max 5MB.
- Optional OCR (phase 4) to pre-fill amount for admin cross-check.

### Admin panel features
- Queue of `pending_review` orders with receipt preview.
- Approve / Reject buttons + reason field.
- Card pool CRUD (add/edit/deactivate cards).
- Daily reset of `used_today_irr`.
- Revenue dashboard (USDT + card-to-card totals, by day/plan).

---

## 6. Subscription Lifecycle

```mermaid
stateDiagram-v2
    [*] --> Free: Register
    Free --> Pending: Create order
    Pending --> Active: Payment confirmed
    Active --> Active: Renewal payment extends expires_at
    Active --> Grace: expires_at reached
    Grace --> Active: Renewal within grace_until
    Grace --> Expired: grace_until reached
    Expired --> Free: Downgrade to free tier
    Free --> [*]: Account deleted
    Active --> Cancelled: User cancels
    Cancelled --> Free: At expires_at
```

### States
| State | Meaning | Tier access |
|-------|---------|-------------|
| `Free` | No active subscription | Free tier (delayed signals, 1 symbol) |
| `Pending` | Order created, awaiting payment | Free tier until paid |
| `Active` | Paid subscription, `now < expires_at` | Full paid tier |
| `Grace` | `expires_at < now < grace_until` (2 days) | Full paid tier (grace) |
| `Expired` | Past grace, no renewal | Downgraded to Free |
| `Cancelled` | User-initiated cancel, runs until `expires_at` | Full tier until expiry, then Free |

### Lifecycle cron (`app/tasks/subscription_cron.py`, hourly)
1. Find `Active` subscriptions where `expires_at < now` → set `Grace`, `grace_until = expires_at + 2d`.
2. Find `Grace` subscriptions where `grace_until < now` → set `Expired`, downgrade user tier to Free.
3. Send expiry warnings via Telegram/in-app at T-24h, T-1h.

### Renewal
- User can pay anytime before/after expiry.
- On confirm: `expires_at = max(now, current_expires_at) + plan.duration_days`.
  - Paying early extends from current expiry (no lost days).
  - Paying during grace extends from `now`.
- Same order-matching flow applies.

### Tier enforcement
- Enforced at the **WS Hub** and **REST dependency** layer (`auth/deps.py`):
  - `require_tier("pro")` dependency checks `subscription.status in (Active, Grace)` and `plan.code >= pro`.
  - WS channel subscription rejected/limited for Free tier (delayed feed, fewer symbols).
- This is the monetization gate that drives upgrades.

---

## 7. API Endpoints (Payment)

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/billing/plans` | public | List plans + prices |
| POST | `/payments/usdt/create` | user | `{plan_id, network}` → returns `{order_id, amount, wallet, network, expires_at}` |
| GET | `/payments/usdt/{order_id}/status` | user | Poll order status |
| POST | `/payments/card2card/create` | user | `{plan_id}` → returns `{order_id, card, amount_irr}` |
| POST | `/payments/card2card/{order_id}/receipt` | user | multipart upload receipt |
| GET | `/payments/orders` | user | User's payment history |
| GET | `/payments/wallets` | public | Platform USDT wallets per network |
| POST | `/admin/payments/{order_id}/verify` | admin | `{action: approve\|reject, reason}` |
| GET | `/admin/payments/pending` | admin | Card-to-card review queue |
| GET/POST/PUT/DELETE | `/admin/bank-cards` | admin | Card pool CRUD |
| GET | `/admin/transfers/unmatched` | admin | Unmatched USDT transfers for review |

---

## 8. Notification Hooks

On payment confirmation / expiry:
- **In-app**: WS push to user's `notifications` channel.
- **Telegram bot**: message to user's linked chat ID (if linked).
- **Admin**: Telegram message to admin channel for card-to-card reviews and unmatched transfers.

---

## 9. Security & Fraud Considerations

- **Replay protection**: `usdt_transfers.tx_hash` unique; idempotent processing.
- **Double-spend**: only activate subscription once per order (DB row lock + status check).
- **Card fraud**: load balancing + daily limits + active flag to retire flagged cards instantly.
- **Amount tampering**: server computes exact amount; user cannot choose it.
- **Receipt fraud**: admin manual review (OCR assist later); receipt image required.
- **Wallet key**: deposit wallet private key never in app memory for scanning (read-only monitoring via public APIs); spending is manual cold-storage sweep.
- **Rate limiting** on payment-creation endpoints to prevent suffix exhaustion / abuse — **implemented** via `RateLimiter` in `app/utils/cache.py` (Redis INCR-based sliding window).
