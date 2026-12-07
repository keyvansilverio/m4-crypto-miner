#!/usr/bin/env python3.12
"""Query mining pool REST APIs (or offline mock fixtures) and normalize stats.

Supports: unmineable, zergpool, moneroocean, 2miners, herominers.
Uses Python 3.12+ standard library only (`urllib.request`, `json`).
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from typing import Any


SUPPORTED_POOLS = ("unmineable", "zergpool", "moneroocean", "2miners", "herominers")
USER_AGENT = "m4-crypto-miner-pool-check/1.0"


@dataclass
class NormalizedPoolStats:
    pool: str
    coin: str
    address: str
    effective_hashrate_hs: float
    shares_accepted: int
    shares_rejected: int
    rejection_rate_pct: float
    balance_pending: float
    payout_threshold: float
    payout_progress_pct: float
    ready_for_payout: bool
    mode: str
    raw_source: str


def http_get_json(url: str, timeout: float) -> dict[str, Any]:
    """Perform an HTTPS GET request and decode JSON safely."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status >= 400:
                raise RuntimeError(f"HTTP {status} from {url}")
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} from {url}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Network error querying {url}: {exc.reason}") from exc

    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON from {url}: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"Unexpected non-object JSON payload from {url}")
    return data


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(float(val)) if val is not None else default
    except (TypeError, ValueError):
        return default


def _finalize_stats(
    pool: str,
    coin: str,
    address: str,
    hashrate: float,
    accepted: int,
    rejected: int,
    pending: float,
    threshold: float,
    mode: str,
    raw_source: str,
) -> NormalizedPoolStats:
    total_shares = accepted + rejected
    rej_pct = round((rejected / total_shares) * 100.0, 2) if total_shares > 0 else 0.0
    progress = round(min(100.0, (pending / threshold) * 100.0), 2) if threshold > 0 else 0.0
    ready = threshold > 0 and pending >= threshold
    return NormalizedPoolStats(
        pool=pool,
        coin=coin.upper(),
        address=address,
        effective_hashrate_hs=round(hashrate, 2),
        shares_accepted=accepted,
        shares_rejected=rejected,
        rejection_rate_pct=rej_pct,
        balance_pending=round(pending, 8),
        payout_threshold=round(threshold, 8),
        payout_progress_pct=progress,
        ready_for_payout=ready,
        mode=mode,
        raw_source=raw_source,
    )


def mock_payload(pool: str, coin: str, address: str) -> NormalizedPoolStats:
    """Return deterministic offline mock telemetry for each supported pool."""
    fixtures: dict[str, tuple[str, float, int, int, float, float]] = {
        "unmineable": (coin or "LTC", 4120.5, 412, 3, 0.00048, 0.00075),
        "zergpool": (coin or "LTC", 3985.0, 380, 4, 0.00120, 0.00500),
        "moneroocean": (coin or "XMR", 4290.0, 520, 2, 0.00215, 0.00300),
        "2miners": (coin or "RVN", 2_650_000.0, 295, 3, 7.45, 10.0),
        "herominers": (coin or "XMR", 4150.0, 440, 1, 0.00420, 0.00500),
    }
    resolved_coin, hr, acc, rej, pend, thresh = fixtures[pool]
    return _finalize_stats(
        pool=pool,
        coin=resolved_coin,
        address=address,
        hashrate=hr,
        accepted=acc,
        rejected=rej,
        pending=pend,
        threshold=thresh,
        mode="mock",
        raw_source=f"mock://{pool}/{resolved_coin.lower()}",
    )


def query_unmineable(coin: str, address: str, timeout: float) -> NormalizedPoolStats:
    coin_u = coin.upper()
    addr_q = urllib.parse.quote(address, safe="")
    coin_q = urllib.parse.quote(coin_u, safe="")
    url = f"https://api.unmineable.com/v4/address/{addr_q}?coin={coin_q}"
    payload = http_get_json(url, timeout)
    data = payload.get("data") or {}
    pending = _safe_float(data.get("balance"))
    threshold = _safe_float(data.get("payment_threshold"), 0.00075 if coin_u == "LTC" else 0.0)
    hashrate = 0.0
    accepted = 0
    rejected = 0

    uuid = data.get("uuid")
    if uuid:
        workers_url = f"https://api.unmineable.com/v4/account/{urllib.parse.quote(str(uuid), safe='')}/workers"
        try:
            w_payload = http_get_json(workers_url, timeout)
            w_data = w_payload.get("data") or {}
            for algo_group in ("randomx", "ethash", "etchash", "kawpow", "autolykos", "sha256"):
                group = w_data.get(algo_group)
                if isinstance(group, dict):
                    for w in group.get("workers") or []:
                        if isinstance(w, dict):
                            hashrate += _safe_float(w.get("chr") or w.get("rhr"))
        except RuntimeError:
            pass

    return _finalize_stats("unmineable", coin_u, address, hashrate, accepted, rejected, pending, threshold, "live", url)


def query_zergpool(coin: str, address: str, timeout: float) -> NormalizedPoolStats:
    addr_q = urllib.parse.quote(address, safe="")
    url = f"https://zergpool.com/api/walletEx?address={addr_q}"
    data = http_get_json(url, timeout)
    coin_u = (coin or str(data.get("currency") or "LTC")).upper()
    pending = _safe_float(data.get("unpaid") or data.get("balance"))
    threshold = _safe_float(data.get("minpay"), 0.005)
    hashrate = 0.0
    accepted = 0
    rejected = 0
    for miner in data.get("miners") or []:
        if isinstance(miner, dict):
            hashrate += _safe_float(miner.get("hashrate"))
            accepted += _safe_int(miner.get("accepted"))
            rejected += _safe_int(miner.get("rejected"))
    return _finalize_stats("zergpool", coin_u, address, hashrate, accepted, rejected, pending, threshold, "live", url)


def query_moneroocean(coin: str, address: str, timeout: float) -> NormalizedPoolStats:
    addr_q = urllib.parse.quote(address, safe="")
    url = f"https://api.moneroocean.stream/miner/{addr_q}/stats"
    data = http_get_json(url, timeout)
    hashrate = _safe_float(data.get("hash2") or data.get("hash"))
    accepted = _safe_int(data.get("validShares"))
    rejected = _safe_int(data.get("invalidShares"))
    pending = _safe_float(data.get("amtDue")) / 1e12
    threshold = _safe_float(data.get("payoutThreshold"), 0.003 * 1e12) / 1e12 if "payoutThreshold" in data else 0.003
    return _finalize_stats("moneroocean", (coin or "XMR").upper(), address, hashrate, accepted, rejected, pending, threshold, "live", url)


def query_2miners(coin: str, address: str, timeout: float) -> NormalizedPoolStats:
    coin_l = coin.lower()
    addr_q = urllib.parse.quote(address, safe="")
    url = f"https://{coin_l}.2miners.com/api/accounts/{addr_q}"
    data = http_get_json(url, timeout)
    stats = data.get("stats") or {}
    config = data.get("config") or {}
    divisor = 1e8 if coin_l in ("rvn", "btc", "ltc", "erg") else 1e12
    if coin_l == "erg":
        divisor = 1e9
    hashrate = _safe_float(data.get("hashrate") or data.get("currentHashrate"))
    accepted = _safe_int(data.get("sharesValid"))
    rejected = _safe_int(data.get("sharesInvalid")) + _safe_int(data.get("sharesStale"))
    pending = _safe_float(stats.get("balance")) / divisor
    raw_min = config.get("minPayout")
    threshold = (_safe_float(raw_min) / divisor) if raw_min is not None else 0.0
    return _finalize_stats("2miners", coin.upper(), address, hashrate, accepted, rejected, pending, threshold, "live", url)


def query_herominers(coin: str, address: str, timeout: float) -> NormalizedPoolStats:
    coin_l = coin.lower()
    addr_q = urllib.parse.quote(address, safe="")
    url = f"https://{coin_l}.herominers.com/api/stats_address?address={addr_q}"
    data = http_get_json(url, timeout)
    stats = data.get("stats") or {}
    divisor = 1e12 if coin_l in ("xmr", "zeph") else 1e8
    hashrate = _safe_float(stats.get("hashrate"))
    pending = _safe_float(stats.get("balance")) / divisor
    accepted = _safe_int(stats.get("shares_good") or stats.get("validShares"))
    rejected = _safe_int(stats.get("shares_bad") or stats.get("invalidShares"))
    threshold = _safe_float(stats.get("minPayoutLevel"), 0.005 * divisor) / divisor
    return _finalize_stats("herominers", coin.upper(), address, hashrate, accepted, rejected, pending, threshold, "live", url)


POOL_HANDLERS = {
    "unmineable": query_unmineable,
    "zergpool": query_zergpool,
    "moneroocean": query_moneroocean,
    "2miners": query_2miners,
    "herominers": query_herominers,
}


def format_human(stats: NormalizedPoolStats) -> str:
    lines = [
        f"Pool:             {stats.pool} ({stats.mode})",
        f"Coin / Address:   {stats.coin} / {stats.address}",
        f"Hashrate:         {stats.effective_hashrate_hs:,.2f} H/s",
        f"Shares (A/R):     {stats.shares_accepted} / {stats.shares_rejected} ({stats.rejection_rate_pct:.2f}% rejected)",
        f"Pending Balance:  {stats.balance_pending:.8f} {stats.coin}",
        f"Payout Threshold: {stats.payout_threshold:.8f} {stats.coin} ({stats.payout_progress_pct:.1f}%)",
        f"Ready for Payout: {'YES' if stats.ready_for_payout else 'NO'}",
        f"Source:           {stats.raw_source}",
    ]
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Inspect mining pool stats via REST API or --mock.")
    parser.add_argument("--pool", required=True, choices=SUPPORTED_POOLS, help="Target mining pool.")
    parser.add_argument("--coin", default="LTC", help="Payout/mined coin ticker (default: LTC).")
    parser.add_argument("--address", required=True, help="Wallet/deposit address configured on the pool.")
    parser.add_argument("--timeout", type=float, default=12.0, help="HTTP timeout in seconds (default: 12).")
    parser.add_argument("--mock", action="store_true", help="Return deterministic offline mock data.")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Print normalized JSON output.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.mock:
        stats = mock_payload(args.pool, args.coin, args.address)
    else:
        handler = POOL_HANDLERS[args.pool]
        try:
            stats = handler(args.coin, args.address, args.timeout)
        except RuntimeError as exc:
            print(f"Error querying {args.pool}: {exc}", file=sys.stderr)
            return 1

    if args.as_json:
        print(json.dumps(asdict(stats), indent=2))
    else:
        print(format_human(stats))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
