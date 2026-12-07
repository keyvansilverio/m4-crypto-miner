"""MoneroOcean REST API adapter (Option B self-custody wallet pools)."""

from __future__ import annotations

from typing import Any

import httpx

from m4miner.adapters.pool.base import PoolAdapter, PoolPayout, PoolStats

_XMR_ATOMIC_UNITS = 1e12


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


class MoneroOceanAdapter(PoolAdapter):
    """Client for MoneroOcean public miner statistics and payment endpoints."""

    BASE_URL = "https://api.moneroocean.stream"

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

    async def fetch_stats(self, coin: str, address: str) -> PoolStats:
        resp = await self._client.get(f"/miner/{address}/stats")
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            data = {}

        amt_due = _to_float(data.get("amtDue")) / _XMR_ATOMIC_UNITS
        amt_paid = _to_float(data.get("amtPaid")) / _XMR_ATOMIC_UNITS

        return PoolStats(
            provider="moneroocean",
            coin=coin.upper(),
            address=address,
            reported_hashrate_hs=_to_float(data.get("hash")),
            effective_hashrate_hs=_to_float(data.get("hash2") or data.get("hash")),
            unpaid_balance=amt_due,
            paid_total=amt_paid,
            payout_threshold=_to_float(data.get("payout_threshold"), default=0.003),
            workers_online=int(_to_float(data.get("activeWorkers"), default=0.0)),
            raw=data,
        )

    async def fetch_payouts(self, coin: str, address: str) -> list[PoolPayout]:
        resp = await self._client.get(f"/miner/{address}/payments")
        resp.raise_for_status()
        items = resp.json()
        if not isinstance(items, list):
            return []

        payouts: list[PoolPayout] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            txid = str(item.get("txnHash") or item.get("txHash") or item.get("txid") or "").strip()
            if not txid:
                continue
            payouts.append(
                PoolPayout(
                    txid=txid,
                    amount=_to_float(item.get("amount")) / _XMR_ATOMIC_UNITS,
                    coin=coin.upper(),
                    timestamp=_to_float(item.get("ts")) or None,
                    status="sent",
                )
            )
        return payouts

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
