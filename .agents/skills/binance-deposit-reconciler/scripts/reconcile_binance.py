#!/usr/bin/env python3
"""Binance deposit pre-flight validator & TXID reconciler (stdlib only, supports --mock)."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from typing import Any

SOL_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
EVM_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")
DELISTED = frozenset({"XMR"})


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


def run_check(
    *,
    coin: str,
    network: str,
    address: str,
    pool_threshold: float,
    mock: bool,
) -> dict[str, Any]:
    norm_coin = coin.strip().upper()
    norm_net = network.strip().upper()
    if norm_coin in DELISTED:
        raise ValueError(f"{norm_coin} is delisted on Binance")
    validate_address_regex(norm_net, address.strip())

    if mock:
        return {
            "valid": True,
            "mode": "mock",
            "coin": norm_coin,
            "network": norm_net,
            "address": address,
            "read_only_verified": True,
            "deposit_enable": True,
            "deposit_dust": 0.001,
            "pool_threshold": pool_threshold,
            "recent_deposits": [
                {"txId": "mock_tx_credited_01", "amount": pool_threshold, "status": 1}
            ],
        }

    api_key = os.environ.get("BINANCE_API_KEY", "")
    api_secret = os.environ.get("BINANCE_API_SECRET", "")
    if not api_key or not api_secret:
        raise RuntimeError("BINANCE_API_KEY and BINANCE_API_SECRET must be set in environment")

    restr = _signed_get("/sapi/v1/account/apiRestrictions", api_key, api_secret)
    if restr.get("enableReading") is False:
        raise ValueError("Binance API key must have enableReading=True")
    for perm in ("enableWithdrawals", "enableSpotAndMarginTrading", "enableFutures", "enableMargin"):
        if restr.get(perm):
            raise ValueError(f"Binance API key must be strictly Read-Only ({perm}=True)")

    configs = _signed_get("/sapi/v1/capital/config/getall", api_key, api_secret)
    coin_entry = next((c for c in configs if str(c.get("coin", "")).upper() == norm_coin), None)
    if not coin_entry:
        raise ValueError(f"Coin {norm_coin} not found in Binance capital config")
    net_entry = next(
        (n for n in coin_entry.get("networkList", []) if str(n.get("network", "")).upper() == norm_net),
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
    return {
        "valid": True,
        "mode": "live",
        "coin": norm_coin,
        "network": norm_net,
        "address": address,
        "read_only_verified": True,
        "deposit_enable": True,
        "deposit_dust": dust,
        "pool_threshold": pool_threshold,
        "recent_deposits": hisrec[:10] if isinstance(hisrec, list) else [],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Binance deposit & reconcile TXIDs.")
    parser.add_argument("--coin", default="SOL")
    parser.add_argument("--network", default="SOL")
    parser.add_argument("--address", default="11111111111111111111111111111111")
    parser.add_argument("--pool-threshold", type=float, default=0.05)
    parser.add_argument("--mock", action="store_true")
    args = parser.parse_args(argv)

    try:
        out = run_check(
            coin=args.coin,
            network=args.network,
            address=args.address,
            pool_threshold=args.pool_threshold,
            mock=args.mock,
        )
        print(json.dumps(out, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"valid": False, "error": str(exc)}, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
