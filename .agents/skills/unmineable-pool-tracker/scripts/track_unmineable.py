#!/usr/bin/env python3
"""unMineable v4 pool tracker CLI (stdlib only, supports --mock)."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


def _mock_payload(coin: str, address: str) -> dict[str, Any]:
    threshold = 0.05 if coin == "SOL" else 1.5
    balance = 0.0325 if coin == "SOL" else 0.96
    return {
        "coin": coin,
        "address": address,
        "uuid": "mock-uuid-001",
        "reported_hashrate_hs": 3950.0,
        "effective_hashrate_hs": 3880.0,
        "workers_online": 1,
        "balance": balance,
        "payment_threshold": threshold,
        "payout_progress_pct": round(min(100.0, (balance / threshold) * 100.0), 2),
        "total_paid": 0.15 if coin == "SOL" else 3.0,
        "payments": [
            {
                "txid": f"mock_tx_{coin.lower()}_001",
                "amount": threshold,
                "status": "sent",
            }
        ],
    }


def fetch_unmineable(coin: str, address: str, timeout: float = 10.0) -> dict[str, Any]:
    norm_coin = coin.strip().upper()
    qs = urllib.parse.urlencode({"coin": norm_coin})
    url = f"https://api.unmineable.com/v4/address/{urllib.parse.quote(address)}?{qs}"
    req = urllib.request.Request(url, headers={"User-Agent": "m4-crypto-miner/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    uuid = data.get("uuid")
    balance = float(data.get("balance") or 0.0)
    threshold = float(data.get("payment_threshold") or data.get("threshold") or 0.0)
    reported = float(data.get("reported_hashrate") or 0.0)
    effective = float(data.get("calculated_hashrate") or data.get("hashrate") or 0.0)
    workers_online = 0
    payments: list[dict[str, Any]] = []

    if uuid:
        try:
            with urllib.request.urlopen(
                f"https://api.unmineable.com/v4/account/{uuid}/stats", timeout=timeout
            ) as sresp:
                sdata = json.loads(sresp.read().decode("utf-8")).get("data") or {}
                rx = sdata.get("randomx") or sdata.get("rx") or sdata
                reported = float(rx.get("reported_hashrate") or reported)
                effective = float(rx.get("calculated_hashrate") or effective)
                workers = sdata.get("workers")
                if isinstance(workers, list):
                    workers_online = sum(1 for w in workers if w.get("online", True))
        except urllib.error.URLError:
            pass

        try:
            with urllib.request.urlopen(
                f"https://api.unmineable.com/v4/account/{uuid}/payments", timeout=timeout
            ) as presp:
                pdata = json.loads(presp.read().decode("utf-8")).get("data") or {}
                raw_list = pdata.get("list") if isinstance(pdata, dict) else pdata
                for item in raw_list or []:
                    if isinstance(item, dict):
                        payments.append(
                            {
                                "txid": item.get("tx") or item.get("txid") or item.get("hash"),
                                "amount": float(item.get("amount") or 0.0),
                                "status": item.get("status") or "sent",
                            }
                        )
        except urllib.error.URLError:
            pass

    progress = min(100.0, round((balance / threshold) * 100.0, 2)) if threshold > 0 else 0.0
    return {
        "coin": norm_coin,
        "address": address,
        "uuid": uuid,
        "reported_hashrate_hs": reported,
        "effective_hashrate_hs": effective,
        "workers_online": workers_online,
        "balance": balance,
        "payment_threshold": threshold,
        "payout_progress_pct": progress,
        "total_paid": float(data.get("total_paid") or data.get("paid") or 0.0),
        "payments": payments,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Track unMineable v4 account & payout progress.")
    parser.add_argument("--coin", default="SOL", help="Payout coin (e.g. SOL, USDT, LTC)")
    parser.add_argument(
        "--address",
        default="11111111111111111111111111111111",
        help="Payout wallet address",
    )
    parser.add_argument("--mock", action="store_true", help="Return deterministic mock data")
    args = parser.parse_args(argv)

    result = (
        _mock_payload(args.coin.upper(), args.address)
        if args.mock
        else fetch_unmineable(args.coin, args.address)
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
