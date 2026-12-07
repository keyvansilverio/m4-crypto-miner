#!/usr/bin/env python3.12
"""Validate Binance deposit eligibility, network, memo/tag, depositDust, and API key permissions.

Uses Python 3.12+ standard library only (`hmac`, `hashlib`, `urllib.request`).
Never hardcodes or logs API keys or secrets.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from typing import Any


BINANCE_BASE_URL = "https://api.binance.com"
DELISTED_COINS: dict[str, str] = {
    "XMR": "Monero (XMR) was delisted by Binance in February 2024; direct deposits are rejected.",
}
USER_AGENT = "m4-crypto-miner-binance-validator/1.0"


@dataclass
class ValidationReport:
    ok: bool
    mode: str
    coin: str
    network: str
    checks: list[dict[str, Any]]
    errors: list[str]
    warnings: list[str]
    recent_deposits: list[dict[str, Any]]


def mask_address(addr: str) -> str:
    """Partially redact long addresses in logs if needed while preserving verification context."""
    if len(addr) <= 12:
        return addr
    return f"{addr[:6]}...{addr[-6:]}"


def sign_query(params: dict[str, Any], api_secret: str) -> str:
    """Build HMAC-SHA256 signed query string (secret is never logged)."""
    query_items = [(k, str(v)) for k, v in params.items() if v is not None]
    query_string = urllib.parse.urlencode(query_items)
    signature = hmac.new(
        api_secret.encode("utf-8"),
        query_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{query_string}&signature={signature}"


def binance_signed_get(
    path: str,
    params: dict[str, Any],
    api_key: str,
    api_secret: str,
    base_url: str = BINANCE_BASE_URL,
    timeout: float = 12.0,
) -> Any:
    """Execute a signed GET request against Binance SAPI without leaking secrets in errors."""
    signed_params = dict(params)
    signed_params.setdefault("recvWindow", 5000)
    signed_params["timestamp"] = int(time.time() * 1000)
    signed_qs = sign_query(signed_params, api_secret)
    url = f"{base_url.rstrip('/')}{path}?{signed_qs}"

    req = urllib.request.Request(
        url,
        headers={
            "X-MBX-APIKEY": api_key,
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return json.loads(body)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        # Never echo URL/signature/key in error messages
        raise RuntimeError(f"Binance SAPI {path} returned HTTP {exc.code}: {err_body[:300]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Network error calling Binance SAPI {path}: {exc.reason}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON returned by Binance SAPI {path}: {exc}") from exc


def mock_sapi_responses(coin: str, network: str, address: str, memo: str) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    """Return realistic mock payloads for all four Binance SAPI endpoints."""
    restrictions = {
        "ipRestrict": True,
        "createTime": 1700000000000,
        "enableReading": True,
        "enableWithdrawals": False,
        "enableInternalTransfer": False,
        "enableSpotAndMarginTrading": False,
    }
    capital_config = [
        {
            "coin": "LTC",
            "name": "Litecoin",
            "depositAllEnable": True,
            "networkList": [
                {
                    "network": "LTC",
                    "coin": "LTC",
                    "depositEnable": True,
                    "depositDust": "0.00010000",
                    "minConfirm": 3,
                    "memoRegex": "",
                }
            ],
        },
        {
            "coin": "TRX",
            "name": "TRON",
            "depositAllEnable": True,
            "networkList": [
                {
                    "network": "TRX",
                    "coin": "TRX",
                    "depositEnable": True,
                    "depositDust": "1.00000000",
                    "minConfirm": 1,
                    "memoRegex": "",
                }
            ],
        },
        {
            "coin": "USDT",
            "name": "TetherUS",
            "depositAllEnable": True,
            "networkList": [
                {
                    "network": "BSC",
                    "coin": "USDT",
                    "depositEnable": True,
                    "depositDust": "0.01000000",
                    "minConfirm": 15,
                    "memoRegex": "",
                }
            ],
        },
    ]
    resolved_addr = address or f"mock_{coin.lower()}_{network.lower()}_deposit_address"
    deposit_addr = {
        "address": resolved_addr,
        "coin": coin,
        "tag": memo,
        "url": f"https://mock.binance.local/deposit/{coin}",
    }
    history = [
        {
            "id": "mock-dep-001",
            "amount": "0.00150000",
            "coin": coin,
            "network": network,
            "status": 1,
            "address": resolved_addr,
            "addressTag": memo,
            "txId": "mocktxid000000000000000000000001",
            "insertTime": 1733560000000,
        }
    ]
    return restrictions, capital_config, deposit_addr, history


def validate_deposit(
    coin: str,
    network: str,
    expected_address: str,
    expected_memo: str,
    pool_threshold: float | None,
    check_history: bool,
    mock: bool,
    base_url: str,
    timeout: float,
) -> ValidationReport:
    coin_u = coin.strip().upper()
    network_u = network.strip().upper()
    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []
    recent_deposits: list[dict[str, Any]] = []

    # 1. Mandatory delisted coin guardrail (runs before any API calls)
    if coin_u in DELISTED_COINS:
        errors.append(DELISTED_COINS[coin_u])
        checks.append({"check": "delisted_coin_guardrail", "passed": False, "detail": DELISTED_COINS[coin_u]})
        return ValidationReport(
            ok=False,
            mode="mock" if mock else "live",
            coin=coin_u,
            network=network_u,
            checks=checks,
            errors=errors,
            warnings=warnings,
            recent_deposits=recent_deposits,
        )
    checks.append({"check": "delisted_coin_guardrail", "passed": True, "detail": f"{coin_u} not on blocklist"})

    # 2. Fetch SAPI data (mock or live)
    if mock:
        restrictions, capital_config, deposit_addr, history = mock_sapi_responses(
            coin_u, network_u, expected_address, expected_memo
        )
    else:
        api_key = os.environ.get("BINANCE_API_KEY", "").strip()
        api_secret = os.environ.get("BINANCE_API_SECRET", "").strip()
        if not api_key or not api_secret:
            errors.append("Missing BINANCE_API_KEY or BINANCE_API_SECRET in environment (use --mock for offline mode).")
            return ValidationReport(
                ok=False,
                mode="live",
                coin=coin_u,
                network=network_u,
                checks=checks,
                errors=errors,
                warnings=warnings,
                recent_deposits=[],
            )
        restrictions = binance_signed_get("/sapi/v1/account/apiRestrictions", {}, api_key, api_secret, base_url, timeout)
        capital_config = binance_signed_get("/sapi/v1/capital/config/getall", {}, api_key, api_secret, base_url, timeout)
        deposit_addr = binance_signed_get(
            "/sapi/v1/capital/deposit/address",
            {"coin": coin_u, "network": network_u},
            api_key,
            api_secret,
            base_url,
            timeout,
        )
        history = (
            binance_signed_get(
                "/sapi/v1/capital/deposit/hisrec",
                {"coin": coin_u},
                api_key,
                api_secret,
                base_url,
                timeout,
            )
            if check_history
            else []
        )

    # 3. API Key least-privilege check (enableWithdrawals MUST be False)
    withdraw_enabled = bool(restrictions.get("enableWithdrawals", True))
    ip_restrict = bool(restrictions.get("ipRestrict", False))
    if withdraw_enabled:
        msg = "API key has enableWithdrawals=True; strictly forbidden for mining automation."
        errors.append(msg)
        checks.append({"check": "api_least_privilege", "passed": False, "detail": msg})
    else:
        checks.append({"check": "api_least_privilege", "passed": True, "detail": "enableWithdrawals=False"})
    if not ip_restrict:
        warnings.append("API key does not have IP restriction enabled (ipRestrict=False).")

    # 4. Capital config & network depositEnable + depositDust check
    coin_entry = next((c for c in capital_config if isinstance(c, dict) and str(c.get("coin", "")).upper() == coin_u), None)
    if coin_entry is None:
        msg = f"Coin {coin_u} not found in Binance /sapi/v1/capital/config/getall."
        errors.append(msg)
        checks.append({"check": "coin_network_config", "passed": False, "detail": msg})
    else:
        net_list = coin_entry.get("networkList") or []
        net_entry = next((n for n in net_list if isinstance(n, dict) and str(n.get("network", "")).upper() == network_u), None)
        if net_entry is None:
            available = [str(n.get("network")) for n in net_list if isinstance(n, dict)]
            msg = f"Network {network_u} unavailable for {coin_u} (available: {available})."
            errors.append(msg)
            checks.append({"check": "coin_network_config", "passed": False, "detail": msg})
        else:
            dep_enabled = bool(net_entry.get("depositEnable", False))
            dust = float(net_entry.get("depositDust") or 0.0)
            min_confirm = net_entry.get("minConfirm")
            if not dep_enabled:
                msg = f"Deposits are disabled on Binance for {coin_u} ({network_u})."
                errors.append(msg)
                checks.append({"check": "coin_network_config", "passed": False, "detail": msg})
            else:
                checks.append(
                    {
                        "check": "coin_network_config",
                        "passed": True,
                        "detail": f"depositEnable=True, depositDust={dust}, minConfirm={min_confirm}",
                    }
                )

            if pool_threshold is not None:
                if pool_threshold < dust:
                    msg = f"Pool payout threshold ({pool_threshold}) is below Binance depositDust ({dust}) for {coin_u}/{network_u}."
                    errors.append(msg)
                    checks.append({"check": "dust_vs_pool_threshold", "passed": False, "detail": msg})
                else:
                    checks.append(
                        {
                            "check": "dust_vs_pool_threshold",
                            "passed": True,
                            "detail": f"pool_threshold={pool_threshold} >= depositDust={dust}",
                        }
                    )

    # 5. Deposit address & memo/tag verification
    official_addr = str(deposit_addr.get("address") or "").strip()
    official_tag = str(deposit_addr.get("tag") or "").strip()
    if not official_addr:
        msg = f"Binance returned an empty deposit address for {coin_u}/{network_u}."
        errors.append(msg)
        checks.append({"check": "deposit_address_match", "passed": False, "detail": msg})
    elif expected_address and expected_address.strip() != official_addr:
        msg = f"Configured address ({mask_address(expected_address)}) does not match Binance official address ({mask_address(official_addr)})."
        errors.append(msg)
        checks.append({"check": "deposit_address_match", "passed": False, "detail": msg})
    else:
        checks.append(
            {
                "check": "deposit_address_match",
                "passed": True,
                "detail": f"address verified ({mask_address(official_addr)})",
            }
        )

    if official_tag and expected_memo.strip() != official_tag:
        msg = f"Memo/tag mismatch: network requires tag '{official_tag}', received '{expected_memo.strip()}'."
        errors.append(msg)
        checks.append({"check": "memo_tag_match", "passed": False, "detail": msg})
    elif not official_tag and expected_memo.strip():
        warnings.append(f"Expected memo '{expected_memo}' provided, but Binance returned no tag for {coin_u}/{network_u}.")
        checks.append({"check": "memo_tag_match", "passed": True, "detail": "no tag required by Binance"})
    else:
        checks.append({"check": "memo_tag_match", "passed": True, "detail": "memo/tag verified"})

    # 6. History reconciliation (optional)
    if check_history and isinstance(history, list):
        for item in history[:5]:
            if isinstance(item, dict):
                recent_deposits.append(
                    {
                        "coin": item.get("coin"),
                        "network": item.get("network"),
                        "amount": item.get("amount"),
                        "status": item.get("status"),
                        "txId": item.get("txId"),
                    }
                )

    return ValidationReport(
        ok=len(errors) == 0,
        mode="mock" if mock else "live",
        coin=coin_u,
        network=network_u,
        checks=checks,
        errors=errors,
        warnings=warnings,
        recent_deposits=recent_deposits,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate Binance deposit eligibility and API key safety via Wallet SAPI."
    )
    parser.add_argument("--coin", required=True, help="Target deposit coin (e.g., LTC, TRX, USDT).")
    parser.add_argument("--network", required=True, help="Target deposit network (e.g., LTC, TRX, BSC).")
    parser.add_argument("--address", default="", help="Expected pool payout deposit address.")
    parser.add_argument("--memo", default="", help="Expected deposit memo/tag if required.")
    parser.add_argument(
        "--pool-threshold",
        type=float,
        default=None,
        help="Pool minimum payout threshold to validate against Binance depositDust.",
    )
    parser.add_argument("--check-history", action="store_true", help="Include recent deposits from deposit/hisrec.")
    parser.add_argument("--base-url", default=BINANCE_BASE_URL, help="Binance API base URL.")
    parser.add_argument("--timeout", type=float, default=12.0, help="HTTP timeout in seconds.")
    parser.add_argument("--mock", action="store_true", help="Run offline validation against mock SAPI payloads.")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Output JSON report.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = validate_deposit(
            coin=args.coin,
            network=args.network,
            expected_address=args.address,
            expected_memo=args.memo,
            pool_threshold=args.pool_threshold,
            check_history=args.check_history,
            mock=args.mock,
            base_url=args.base_url,
            timeout=args.timeout,
        )
    except RuntimeError as exc:
        print(f"Binance validation error: {exc}", file=sys.stderr)
        return 1

    if args.as_json:
        print(json.dumps(asdict(report), indent=2))
    else:
        status = "PASS" if report.ok else "FAIL"
        print(f"Binance Deposit Validation [{status}] ({report.mode}) — {report.coin}/{report.network}")
        for c in report.checks:
            mark = "OK" if c["passed"] else "FAIL"
            print(f"  [{mark}] {c['check']}: {c['detail']}")
        for w in report.warnings:
            print(f"  [WARN] {w}")
        for e in report.errors:
            print(f"  [ERR]  {e}")
        if report.recent_deposits:
            print(f"  Recent deposits ({len(report.recent_deposits)}):")
            for d in report.recent_deposits:
                print(f"    - {d.get('amount')} {d.get('coin')} ({d.get('network')}) status={d.get('status')} txId={d.get('txId')}")

    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
