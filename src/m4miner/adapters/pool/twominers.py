"""2Miners and Zergpool REST API adapters."""

from __future__ import annotations

from typing import Any

import httpx

from m4miner.adapters.pool.base import PoolAdapter, PoolPayout, PoolStats

_TWOMINERS_DIVISORS: dict[str, float] = {
    "RVN": 1e8,
    "BTC": 1e8,
    "LTC": 1e8,
    "ERG": 1e9,
    "ETC": 1e9,
    "KAS": 1e8,
    "ALPH": 1e18,
    "XMR": 1e12,
}


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


class TwoMinersAdapter(PoolAdapter):
    """Client for 2Miners public account API (`https://{coin}.2miners.com/api/accounts/{addr}`)."""

    def __init__(
        self,
        base_url: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/") if base_url else None
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(10.0))

    def _endpoint(self, coin: str, address: str) -> str:
        if self._base_url:
            return f"{self._base_url}/api/accounts/{address}"
        return f"https://{coin.lower()}.2miners.com/api/accounts/{address}"

    async def _get_account(self, coin: str, address: str) -> dict[str, Any]:
        resp = await self._client.get(self._endpoint(coin, address))
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}

    async def fetch_stats(self, coin: str, address: str) -> PoolStats:
        data = await self._get_account(coin, address)
        divisor = _TWOMINERS_DIVISORS.get(coin.upper(), 1e8)
        stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
        config = data.get("config") if isinstance(data.get("config"), dict) else {}

        return PoolStats(
            provider="2miners",
            coin=coin.upper(),
            address=address,
            reported_hashrate_hs=_to_float(data.get("currentHashrate")),
            effective_hashrate_hs=_to_float(data.get("hashrate") or data.get("currentHashrate")),
            unpaid_balance=_to_float(stats.get("balance")) / divisor,
            paid_total=_to_float(stats.get("paid")) / divisor,
            payout_threshold=_to_float(config.get("minPayout")) / divisor,
            workers_online=int(_to_float(data.get("workersOnline"), default=0.0)),
            raw=data,
        )

    async def fetch_payouts(self, coin: str, address: str) -> list[PoolPayout]:
        data = await self._get_account(coin, address)
        divisor = _TWOMINERS_DIVISORS.get(coin.upper(), 1e8)
        raw_payments = data.get("payments")
        if not isinstance(raw_payments, list):
            return []

        payouts: list[PoolPayout] = []
        for item in raw_payments:
            if not isinstance(item, dict):
                continue
            txid = str(item.get("tx") or item.get("txHash") or item.get("txid") or "").strip()
            if not txid:
                continue
            payouts.append(
                PoolPayout(
                    txid=txid,
                    amount=_to_float(item.get("amount")) / divisor,
                    coin=coin.upper(),
                    timestamp=_to_float(item.get("timestamp")) or None,
                    status="sent",
                )
            )
        return payouts

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class ZergpoolAdapter(PoolAdapter):
    """Client for Zergpool auto-exchange wallet API (`https://zergpool.com/api/wallet`)."""

    BASE_URL = "https://zergpool.com"

    def __init__(
        self,
        base_url: str = BASE_URL,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(10.0),
        )

    async def _get_wallet(self, address: str) -> dict[str, Any]:
        resp = await self._client.get("/api/wallet", params={"address": address})
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}

    async def fetch_stats(self, coin: str, address: str) -> PoolStats:
        data = await self._get_wallet(address)
        miners = data.get("miners")
        workers_online = len(miners) if isinstance(miners, list) else 0

        return PoolStats(
            provider="zergpool",
            coin=str(data.get("currency") or coin).upper(),
            address=address,
            reported_hashrate_hs=_to_float(data.get("hashrate")),
            effective_hashrate_hs=_to_float(data.get("hashrate")),
            unpaid_balance=_to_float(data.get("unpaid") or data.get("balance")),
            paid_total=_to_float(data.get("total")),
            payout_threshold=_to_float(data.get("minpay"), default=0.0),
            workers_online=workers_online,
            raw=data,
        )

    async def fetch_payouts(self, coin: str, address: str) -> list[PoolPayout]:
        data = await self._get_wallet(address)
        raw_payouts = data.get("payouts")
        if not isinstance(raw_payouts, list):
            return []

        payouts: list[PoolPayout] = []
        for item in raw_payouts:
            if not isinstance(item, dict):
                continue
            txid = str(item.get("tx") or item.get("txid") or "").strip()
            if not txid:
                continue
            payouts.append(
                PoolPayout(
                    txid=txid,
                    amount=_to_float(item.get("amount")),
                    coin=str(data.get("currency") or coin).upper(),
                    timestamp=_to_float(item.get("time")) or None,
                    status="sent",
                )
            )
        return payouts

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
