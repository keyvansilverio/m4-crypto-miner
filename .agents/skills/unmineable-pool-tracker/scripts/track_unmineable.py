#!/usr/bin/env python3.12
"""unMineable v4 pool tracker CLI (stdlib only, supports --mock & --worker)."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

API_HOST = "https://api.unmineable.com"


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _aggregate_workers(
    raw_workers: list[dict[str, Any]],
    worker_filter: str | None,
) -> dict[str, dict[str, Any]]:
    """Aggregate reported/effective hashrates across algorithms per worker name."""
    target = worker_filter.strip() if worker_filter else None
    grouped: dict[str, dict[str, Any]] = {}
    for entry in raw_workers:
        name = str(entry.get("name") or "worker")
        if target and name != target:
            continue
        bucket = grouped.setdefault(
            name,
            {
                "worker": name,
                "online": False,
                "algorithms": [],
                "reported_hashrate_hs": 0.0,
                "effective_hashrate_hs": 0.0,
                "by_algorithm": {},
            },
        )
        algo = str(entry.get("algorithm") or "unknown")
        is_online = bool(entry.get("online", True))
        rep = _to_float(entry.get("reported_hs"))
        eff = _to_float(entry.get("calculated_hs"))
        if algo not in bucket["algorithms"]:
            bucket["algorithms"].append(algo)
        if is_online:
            bucket["online"] = True
            bucket["reported_hashrate_hs"] = round(bucket["reported_hashrate_hs"] + rep, 2)
            bucket["effective_hashrate_hs"] = round(bucket["effective_hashrate_hs"] + eff, 2)
        bucket["by_algorithm"][algo] = {
            "online": is_online,
            "reported_hs": rep,
            "calculated_hs": eff,
            "last_seen_ms": entry.get("last_seen_ms"),
        }
    return grouped


def _mock_payload(coin: str, address: str, worker_filter: str | None) -> dict[str, Any]:
    threshold = 0.05 if coin == "SOL" else 1.5
    balance = 0.0325 if coin == "SOL" else 0.96
    raw_workers = [
        {
            "name": "mac_mini_m4",
            "algorithm": "randomx",
            "online": True,
            "reported_hs": 4180.0,
            "calculated_hs": 4090.0,
            "last_seen_ms": 1765000000000,
        },
        {
            "name": "aokzoe_a1_pro",
            "algorithm": "randomx",
            "online": True,
            "reported_hs": 5940.0,
            "calculated_hs": 5810.0,
            "last_seen_ms": 1765000000000,
        },
        {
            "name": "aokzoe_a1_pro",
            "algorithm": "autolykos",
            "online": True,
            "reported_hs": 28.4,
            "calculated_hs": 27.9,
            "last_seen_ms": 1765000000000,
        },
    ]
    filtered = [
        w for w in raw_workers if not worker_filter or w["name"] == worker_filter.strip()
    ]
    aggs = _aggregate_workers(raw_workers, worker_filter)
    rep_sum = round(sum(a["reported_hashrate_hs"] for a in aggs.values()), 2)
    eff_sum = round(sum(a["effective_hashrate_hs"] for a in aggs.values()), 2)
    online_count = sum(1 for a in aggs.values() if a["online"])

    return {
        "coin": coin,
        "address": address,
        "uuid": "mock-uuid-001",
        "worker_filter": worker_filter,
        "reported_hashrate_hs": rep_sum,
        "effective_hashrate_hs": eff_sum,
        "workers_online": online_count,
        "balance": balance,
        "payment_threshold": threshold,
        "payout_progress_pct": round(min(100.0, (balance / threshold) * 100.0), 2),
        "total_paid": 0.15 if coin == "SOL" else 3.0,
        "rewarded": {
            "past_24h": 0.0085 if coin == "SOL" else 0.34,
            "past_7d": 0.059 if coin == "SOL" else 2.38,
            "past_30d": 0.245 if coin == "SOL" else 9.8,
        },
        "worker_aggregates": aggs,
        "workers": filtered,
        "payments": [
            {
                "txid": f"mock_tx_{coin.lower()}_001",
                "amount": threshold,
                "status": "sent",
            }
        ],
    }


def _get_json(url: str, timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "m4-crypto-miner/0.2"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_unmineable(
    coin: str,
    address: str,
    worker_filter: str | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    norm_coin = coin.strip().upper()
    qs = urllib.parse.urlencode({"coin": norm_coin})
    addr_url = f"{API_HOST}/v4/address/{urllib.parse.quote(address)}?{qs}"
    payload = _get_json(addr_url, timeout)

    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    uuid = data.get("uuid")
    balance = _to_float(data.get("balance"))
    threshold = _to_float(data.get("payment_threshold") or data.get("threshold"))
    reported = _to_float(data.get("reported_hashrate"))
    effective = _to_float(data.get("calculated_hashrate") or data.get("hashrate"))
    paid_total = _to_float(data.get("total_paid") or data.get("paid"))
    workers_online = 0
    rewarded = {"past_24h": 0.0, "past_7d": 0.0, "past_30d": 0.0}
    raw_workers: list[dict[str, Any]] = []
    payments: list[dict[str, Any]] = []

    if uuid:
        try:
            sdata = _get_json(f"{API_HOST}/v4/account/{uuid}/stats", timeout).get("data") or {}
            rx = sdata.get("randomx") or sdata.get("rx") or sdata
            reported = _to_float(rx.get("reported_hashrate") or rx.get("reported"), reported)
            effective = _to_float(
                rx.get("calculated_hashrate") or rx.get("calculated"), effective
            )
            rew = sdata.get("rewarded") or {}
            if isinstance(rew, dict):
                rewarded = {
                    "past_24h": _to_float(rew.get("past_24h")),
                    "past_7d": _to_float(rew.get("past_7d")),
                    "past_30d": _to_float(rew.get("past_30d")),
                }
        except urllib.error.URLError:
            pass

        try:
            wdata = _get_json(f"{API_HOST}/v4/account/{uuid}/workers", timeout).get("data") or {}
            if isinstance(wdata, dict):
                for algo_name, algo_block in wdata.items():
                    if not isinstance(algo_block, dict):
                        continue
                    for item in algo_block.get("workers") or []:
                        if not isinstance(item, dict):
                            continue
                        raw_workers.append(
                            {
                                "name": str(item.get("name") or "worker"),
                                "algorithm": str(algo_name),
                                "online": bool(item.get("online", True)),
                                "reported_hs": _to_float(
                                    item.get("rhr") or item.get("reported_hashrate")
                                ),
                                "calculated_hs": _to_float(
                                    item.get("chr") or item.get("calculated_hashrate")
                                ),
                                "last_seen_ms": item.get("last"),
                            }
                        )
        except urllib.error.URLError:
            pass

        try:
            pdata = _get_json(f"{API_HOST}/v4/account/{uuid}/payments", timeout).get("data") or {}
            raw_list = pdata.get("list") if isinstance(pdata, dict) else pdata
            for item in raw_list or []:
                if isinstance(item, dict):
                    payments.append(
                        {
                            "txid": item.get("tx") or item.get("txid") or item.get("hash"),
                            "amount": _to_float(item.get("amount")),
                            "status": item.get("status") or "sent",
                        }
                    )
        except urllib.error.URLError:
            pass

    aggs = _aggregate_workers(raw_workers, worker_filter)
    if aggs:
        workers_online = sum(1 for a in aggs.values() if a["online"])
        reported = round(sum(a["reported_hashrate_hs"] for a in aggs.values()), 2)
        effective = round(sum(a["effective_hashrate_hs"] for a in aggs.values()), 2)
    filtered_workers = [
        w for w in raw_workers if not worker_filter or w["name"] == worker_filter.strip()
    ]

    progress = min(100.0, round((balance / threshold) * 100.0, 2)) if threshold > 0 else 0.0
    return {
        "coin": norm_coin,
        "address": address,
        "uuid": uuid,
        "worker_filter": worker_filter,
        "reported_hashrate_hs": reported,
        "effective_hashrate_hs": effective,
        "workers_online": workers_online,
        "balance": balance,
        "payment_threshold": threshold,
        "payout_progress_pct": progress,
        "total_paid": paid_total,
        "rewarded": rewarded,
        "worker_aggregates": aggs,
        "workers": filtered_workers,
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
    parser.add_argument(
        "--worker",
        default=None,
        help="Optional worker name filter (e.g. aokzoe_a1_pro or mac_mini_m4)",
    )
    parser.add_argument("--mock", action="store_true", help="Return deterministic mock data")
    args = parser.parse_args(argv)

    result = (
        _mock_payload(args.coin.upper(), args.address, args.worker)
        if args.mock
        else fetch_unmineable(args.coin, args.address, worker_filter=args.worker)
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
