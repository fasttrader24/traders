"""USDT payment scanner — TRC20 (TRON) + BEP20 (BSC).

Polls for incoming USDT transfers to the platform wallet on both networks,
matches them to pending orders by unique amount suffix, and confirms payments.

Both scanners route outbound HTTPS through the ProxyRouter so they work from Iran.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import aiohttp
from sqlalchemy import select

from app.billing.subscriptions import confirm_order
from app.config import settings
from app.models.billing import PaymentOrder, UsdtTransfer
from app.models.database import async_session
from app.proxy.router import proxy_router
from app.utils.logging import get_logger
from app.utils.redis import get_redis

log = get_logger(__name__)

# Transfer event topic for ERC20 Transfer(address,address,uint256)
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


# ============================================================ TRC20 (TRON)
async def scan_trc20() -> list[dict]:
    """Fetch recent TRC20 USDT transfers to the platform wallet from TronGrid."""
    wallet = settings.usdt_trc20_wallet
    if not wallet:
        return []
    url = f"{settings.tron_node}/v1/accounts/{wallet}/transactions/trc20"
    params = {
        "contract_address": settings.usdt_trc20_contract,
        "only_to": "true",
        "limit": 50,
    }
    r = get_redis()
    min_ts = await r.get("usdt:tron:last_ts")
    if min_ts:
        params["min_timestamp"] = min_ts
    session = await proxy_router.aiohttp_session()
    try:
        async with session.get(url, params=params) as resp:
            if resp.status != 200:
                log.warning("usdt.trc20.scan.http_error", status=resp.status)
                return []
            data = await resp.json()
    finally:
        await session.close()

    transfers = []
    for tx in data.get("data", []):
        tx_hash = tx.get("transaction_id", "")
        from_addr = tx.get("from", "")
        to_addr = tx.get("to", "")
        value_raw = tx.get("value", "0")
        block_ts = tx.get("block_timestamp", 0)
        if to_addr.lower() != wallet.lower():
            continue
        amount = int(value_raw) / 1_000_000  # USDT has 6 decimals
        transfers.append({
            "network": "tron",
            "tx_hash": tx_hash,
            "from_addr": from_addr,
            "to_addr": to_addr,
            "amount": round(amount, 2),
            "block_number": tx.get("block", 0),
            "ts": block_ts,
        })
        # update last scanned timestamp
        if block_ts:
            await r.set("usdt:tron:last_ts", block_ts)
    return transfers


# ============================================================ BEP20 (BSC)
async def _bsc_block_number(session: aiohttp.ClientSession) -> int:
    payload = {"jsonrpc": "2.0", "method": "eth_blockNumber", "params": [], "id": 1}
    async with session.post(settings.bsc_rpc, json=payload) as resp:
        data = await resp.json()
    return int(data.get("result", "0x0"), 16)


async def scan_bep20() -> list[dict]:
    """Fetch recent BEP20 USDT Transfer events to the platform wallet via eth_getLogs."""
    wallet = settings.usdt_bep20_wallet
    if not wallet:
        return []
    wallet_padded = "0x" + wallet[2:].lower().zfill(64) if wallet.startswith("0x") else "0x" + wallet.lower().zfill(64)

    r = get_redis()
    from_block = await r.get("usdt:bsc:last_block")
    if not from_block:
        from_block = "0x0"
    # scan in chunks of 5000 blocks
    session = await proxy_router.aiohttp_session()
    try:
        latest = await _bsc_block_number(session)
        from_dec = int(from_block, 16)
        to_block = min(from_dec + 5000, latest)
        if to_block <= from_dec:
            return []
        payload = {
            "jsonrpc": "2.0",
            "method": "eth_getLogs",
            "params": [{
                "address": settings.usdt_bep20_contract,
                "topics": [TRANSFER_TOPIC, None, wallet_padded],
                "fromBlock": hex(from_dec),
                "toBlock": hex(to_block),
            }],
            "id": 1,
        }
        async with session.post(settings.bsc_rpc, json=payload) as resp:
            data = await resp.json()
    finally:
        await session.close()

    logs = data.get("result", [])
    transfers = []
    for log_entry in logs:
        tx_hash = log_entry.get("transactionHash", "")
        from_addr = "0x" + log_entry["topics"][1][26:] if len(log_entry.get("topics", [])) > 1 else ""
        value_raw = int(log_entry.get("data", "0x0"), 16)
        amount = value_raw / 1_000_000
        block_number = int(log_entry.get("blockNumber", "0x0"), 16)
        transfers.append({
            "network": "bsc",
            "tx_hash": tx_hash,
            "from_addr": from_addr,
            "to_addr": wallet,
            "amount": round(amount, 2),
            "block_number": block_number,
            "ts": 0,
        })
    await r.set("usdt:bsc:last_block", hex(to_block))
    return transfers


# ============================================================ match engine
async def match_transfer(transfer: dict) -> bool:
    """Try to match a transfer to a pending order. Returns True if matched."""
    async with async_session() as db:
        # check for duplicate tx_hash
        existing = await db.execute(
            select(UsdtTransfer).where(UsdtTransfer.tx_hash == transfer["tx_hash"])
        )
        if existing.scalar_one_or_none():
            return False  # already processed

        # find matching pending order by exact amount + network
        result = await db.execute(
            select(PaymentOrder).where(
                PaymentOrder.method == f"usdt_{transfer['network']}",
                PaymentOrder.amount == transfer["amount"],
                PaymentOrder.status == "pending",
                PaymentOrder.expires_at > datetime.now(timezone.utc),
            )
        )
        order = result.scalar_one_or_none()

        # record the transfer
        ut = UsdtTransfer(
            network=transfer["network"],
            tx_hash=transfer["tx_hash"],
            from_addr=transfer["from_addr"],
            to_addr=transfer["to_addr"],
            amount=transfer["amount"],
            block_number=transfer["block_number"],
            confirmations=1,
            status="matched" if order else "unmatched",
            matched_order_id=order.id if order else None,
        )
        db.add(ut)

        if order:
            await confirm_order(db, order.id, tx_hash=transfer["tx_hash"])
            await db.commit()
            log.info("usdt.matched", tx_hash=transfer["tx_hash"], order_id=order.id,
                     amount=transfer["amount"], network=transfer["network"])
            return True
        await db.commit()
        log.info("usdt.unmatched", tx_hash=transfer["tx_hash"], amount=transfer["amount"],
                 network=transfer["network"])
        return False


# ============================================================ scanner loop
async def usdt_scanner_loop() -> None:
    """Background loop: scan both networks and match transfers."""
    log.info("usdt.scanner.started", interval_s=settings.usdt_scan_interval_s)
    while True:
        try:
            trc20 = await scan_trc20()
            bep20 = await scan_bep20()
            for t in trc20 + bep20:
                try:
                    await match_transfer(t)
                except Exception as e:  # noqa: BLE001
                    log.error("usdt.match.error", tx_hash=t["tx_hash"], error=str(e))
        except Exception as e:  # noqa: BLE001
            log.error("usdt.scan.error", error=str(e))
        await asyncio.sleep(settings.usdt_scan_interval_s)


async def start_usdt_scanner() -> asyncio.Task:
    return asyncio.create_task(usdt_scanner_loop())
