"""unMineable v4 REST API adapter."""

from __future__ import annotations

from typing import Any

import httpx

from m4miner.adapters.pool.base import PoolAdapter, PoolPayout, PoolStats


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


class UnmineableAdapter(PoolAdapter):
    """Client for unMineable v4 public account endpoints."""

    BASE_URL = "https://api.unmineable.com"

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

    async def _fetch_account_data(self, coin: str, address: str) -> dict[str, Any]:
        resp = await self._client.get(
            f"/v4/address/{address}",
            params={"coin": coin.upper()},
        )
        resp.raise_for_status()
        payload = resp.json()
        return payload.get("data") if isinstance(payload.get("data"), dict) else payload

    async def fetch_stats(self, coin: str, address: str) -> PoolStats:
        data = await self._fetch_account_data(coin, address)
        uuid = data.get("uuid")

        reported_hs = _to_float(data.get("reported_hashrate"))
        effective_hs = _to_float(data.get("calculated_hashrate") or data.get("hashrate"))
        workers_online = 0

        if uuid:
            try:
                stats_resp = await self._client.get(f"/v4/account/{uuid}/stats")
                if stats_resp.status_code == 200:
                    sdata = stats_resp.json().get("data") or {}
                    rx_stats = sdata.get("randomx") or sdata.get("rx") or sdata
                    reported_hs = _to_float(
                        rx_stats.get("reported_hashrate") or rx_stats.get("reported"),
                        default=reported_hs,
                    )
                    effective_hs = _to_float(
                        rx_stats.get("calculated_hashrate") or rx_stats.get("calculated"),
                        default=effective_hs,
                    )
                    workers = sdata.get("workers")
                    if isinstance(workers, list):
                        workers_online = sum(1 for w in workers if w.get("online", True))
                    elif isinstance(workers, int):
                        workers_online = workers
            except httpx.HTTPError:
                pass

        return PoolStats(
            provider="unmineable",
            coin=coin.upper(),
            address=address,
            reported_hashrate_hs=reported_hs,
            effective_hashrate_hs=effective_hs,
            unpaid_balance=_to_float(data.get("balance")),
            paid_total=_to_float(data.get("total_paid") or data.get("paid")),
            payout_threshold=_to_float(data.get("payment_threshold") or data.get("threshold")),
            workers_online=workers_online,
            raw=data,
        )

    async def fetch_payouts(self, coin: str, address: str) -> list[PoolPayout]:
        data = await self._fetch_account_data(coin, address)
        uuid = data.get("uuid")
        raw_payments = data.get("payments")

        if raw_payments is None and uuid:
            resp = await self._client.get(f"/v4/account/{uuid}/payments")
            resp.raise_for_status()
            body = resp.json()
            inner = body.get("data")
            if isinstance(inner, dict):
                raw_payments = inner.get("list") or inner.get("payments") or []
            elif isinstance(inner, list):
                raw_payments = inner

        payouts: list[PoolPayout] = []
        for item in raw_payments or []:
            if not isinstance(item, dict):
                continue
            txid = str(item.get("tx") or item.get("txid") or item.get("hash") or "").strip()
            if not txid:
                continue
            payouts.append(
                PoolPayout(
                    txid=txid,
                    amount=_to_float(item.get("amount")),
                    coin=coin.upper(),
                    timestamp=_to_float(item.get("timestamp")) or None,
                    status=str(item.get("status") or "sent"),
                )
            )
        return payouts

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
