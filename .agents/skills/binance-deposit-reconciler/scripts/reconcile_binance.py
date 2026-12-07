#!/usr/bin/env python3.12
"""Binance deposit pre-flight validator & TXID reconciler (stdlib only, supports --mock)."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

SOL_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
EVM_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")
DELISTED = frozenset({"XMR"})

FORBIDDEN_PERMS = (
    "enableWithdrawals",
    "enableSpotAndMarginTrading",
    "enableFutures",
    "enableMargin",
    "enableInternalTransfer",
    "permitsUniversalTransfer",
    "enableVanillaOptions",
)

PAYOUT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS payout_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    txid TEXT NOT NULL UNIQUE,
    pool_provider TEXT NOT NULL,
    coin TEXT NOT NULL,
    network TEXT NOT NULL,
    amount REAL NOT NULL,
    status TEXT NOT NULL,
    exchange_status_code INTEGER,
    pool_seen_at REAL NOT NULL,
    exchange_seen_at REAL,
    credited_at REAL,
    notes TEXT,
    worker_name TEXT
);
"""


def validate_address_regex(network: str, address: str) -> None:
    net = network.strip().upper()
    if net in {"SOL", "SOLANA"} and not SOL_RE.match(address):
        raise ValueError(f"Invalid Solana Base58 address format: {address!r}")
    if net in {"BSC", "BEP20", "MATIC", "POLYGON", "ETH", "ERC20"} and not EVM_RE.match(address):
        raise ValueError(f"Invalid EVM 0x address format for {net}: {address!r}")


def _signed_get(
    path: str, api_key: str, api_secret: str, params: dict[str, Any] | None = None
) -> Any:
    query = {k: v for k, v in (params or {}).items() if v is not None}
    query["timestamp"] = int(time.time() * 1000)
    query["recvWindow"] = 5000
    qs = urllib.parse.urlencode(query)
    sig = hmac.new(api_secret.encode("utf-8"), qs.encode("utf-8"), hashlib.sha256).hexdigest()
    url = f"https://api.binance.com{path}?{qs}&signature={sig}"
    req = urllib.request.Request(url, headers={"X-MBX-APIKEY": api_key})
    with urllib.request.urlopen(req, timeout=15.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _map_status(code: int) -> str:
    if code in {1, 6}:
        return "credited"
    if code == 0:
        return "exchange_pending"
    return f"exchange_status_{code}"


def persist_deposits_sqlite(
    db_path: str,
    deposits: list[dict[str, Any]],
    *,
    coin: str,
    network: str,
    worker: str,
) -> int:
    """Upsert reconciled Binance deposits into SQLite payout_events safely."""
    target = Path(db_path)
    if str(target) != ":memory:":
        target.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    written = 0
    conn = sqlite3.connect(str(target), timeout=10.0)
    try:
        conn.executescript(PAYOUT_SCHEMA_SQL)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(payout_events)").fetchall()}
        if "worker_name" not in cols:
            conn.execute("ALTER TABLE payout_events ADD COLUMN worker_name TEXT")

        for item in deposits:
            txid = str(item.get("txId") or item.get("txid") or "").strip()
            if not txid:
                continue
            code = int(item.get("status", 0))
            status = _map_status(code)
            amount = float(item.get("amount") or 0.0)
            credited_at = now if status == "credited" else None
            notes = f"reconciled worker={worker}"
            conn.execute(
                """
                INSERT INTO payout_events (
                    txid, pool_provider, coin, network, amount, status,
                    exchange_status_code, pool_seen_at, exchange_seen_at,
                    credited_at, notes, worker_name
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(txid) DO UPDATE SET
                    status = excluded.status,
                    exchange_status_code = excluded.exchange_status_code,
                    exchange_seen_at = COALESCE(
                        payout_events.exchange_seen_at, excluded.exchange_seen_at
                    ),
                    credited_at = COALESCE(payout_events.credited_at, excluded.credited_at),
                    notes = excluded.notes,
                    worker_name = COALESCE(excluded.worker_name, payout_events.worker_name)
                """,
                (
                    txid,
                    "unmineable",
                    coin,
                    str(item.get("network") or network).upper(),
                    amount,
                    status,
                    code,
                    now,
                    now,
                    credited_at,
                    notes,
                    worker,
                ),
            )
            written += 1
        conn.commit()
    finally:
        conn.close()
    return written


def run_check(
    *,
    coin: str,
    network: str,
    address: str,
    pool_threshold: float,
    worker: str,
    sqlite_db: str | None,
    mock: bool,
) -> dict[str, Any]:
    norm_coin = coin.strip().upper()
    norm_net = network.strip().upper()
    if norm_coin in DELISTED:
        raise ValueError(f"{norm_coin} is delisted on Binance")
    validate_address_regex(norm_net, address.strip())

    if mock:
        deposits = [
            {
                "txId": f"mock_tx_credited_{worker}_01",
                "amount": pool_threshold,
                "network": norm_net,
                "status": 1,
            }
        ]
        reconciled = (
            persist_deposits_sqlite(
                sqlite_db, deposits, coin=norm_coin, network=norm_net, worker=worker
            )
            if sqlite_db
            else 0
        )
        return {
            "valid": True,
            "mode": "mock",
            "worker": worker,
            "coin": norm_coin,
            "network": norm_net,
            "address": address,
            "read_only_verified": True,
            "checked_forbidden_perms": list(FORBIDDEN_PERMS),
            "deposit_enable": True,
            "deposit_dust": 0.001,
            "pool_threshold": pool_threshold,
            "sqlite_db": sqlite_db,
            "sqlite_reconciled": reconciled,
            "recent_deposits": deposits,
        }

    api_key = os.environ.get("BINANCE_API_KEY", "")
    api_secret = os.environ.get("BINANCE_API_SECRET", "")
    if not api_key or not api_secret:
        raise RuntimeError("BINANCE_API_KEY and BINANCE_API_SECRET must be set in environment")

    restr = _signed_get("/sapi/v1/account/apiRestrictions", api_key, api_secret)
    if restr.get("enableReading") is False:
        raise ValueError("Binance API key must have enableReading=True")
    for perm in FORBIDDEN_PERMS:
        if bool(restr.get(perm, False)):
            raise ValueError(f"Binance API key must be strictly Read-Only ({perm}=True)")

    configs = _signed_get("/sapi/v1/capital/config/getall", api_key, api_secret)
    coin_entry = next((c for c in configs if str(c.get("coin", "")).upper() == norm_coin), None)
    if not coin_entry:
        raise ValueError(f"Coin {norm_coin} not found in Binance capital config")
    net_entry = next(
        (
            n
            for n in coin_entry.get("networkList", [])
            if str(n.get("network", "")).upper() == norm_net
        ),
        None,
    )
    if not net_entry or not net_entry.get("depositEnable"):
        raise ValueError(f"Deposits disabled or network {norm_net} missing for {norm_coin}")
    dust = float(net_entry.get("depositDust") or 0.0)
    if dust > 0 and pool_threshold < dust:
        raise ValueError(f"Pool threshold {pool_threshold} < Binance depositDust {dust}")

    hisrec = _signed_get(
        "/sapi/v1/capital/deposit/hisrec", api_key, api_secret, {"coin": norm_coin}
    )
    deposits = hisrec[:10] if isinstance(hisrec, list) else []
    reconciled = (
        persist_deposits_sqlite(
            sqlite_db, deposits, coin=norm_coin, network=norm_net, worker=worker
        )
        if sqlite_db
        else 0
    )
    return {
        "valid": True,
        "mode": "live",
        "worker": worker,
        "coin": norm_coin,
        "network": norm_net,
        "address": address,
        "read_only_verified": True,
        "checked_forbidden_perms": list(FORBIDDEN_PERMS),
        "deposit_enable": True,
        "deposit_dust": dust,
        "pool_threshold": pool_threshold,
        "sqlite_db": sqlite_db,
        "sqlite_reconciled": reconciled,
        "recent_deposits": deposits,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Binance deposit & reconcile TXIDs.")
    parser.add_argument("--coin", default="SOL")
    parser.add_argument("--network", default="SOL")
    parser.add_argument("--address", default="11111111111111111111111111111111")
    parser.add_argument("--pool-threshold", type=float, default=0.05)
    parser.add_argument("--worker", default="aokzoe_a1_pro")
    parser.add_argument("--sqlite-db", default=None, help="Optional SQLite ledger DB path")
    parser.add_argument("--mock", action="store_true")
    args = parser.parse_args(argv)

    try:
        out = run_check(
            coin=args.coin,
            network=args.network,
            address=args.address,
            pool_threshold=args.pool_threshold,
            worker=args.worker,
            sqlite_db=args.sqlite_db,
            mock=args.mock,
        )
        print(json.dumps(out, indent=2))
        return 0
    except (ValueError, RuntimeError, OSError, sqlite3.Error, urllib.error.URLError) as exc:
        print(json.dumps({"valid": False, "error": str(exc)}, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
