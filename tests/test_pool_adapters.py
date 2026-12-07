"""Tests for mining pool adapters (unMineable, MoneroOcean, 2Miners, Zergpool) via respx."""

from __future__ import annotations

import httpx
import pytest
import respx

from m4miner.adapters.pool.moneroocean import MoneroOceanAdapter
from m4miner.adapters.pool.twominers import TwoMinersAdapter, ZergpoolAdapter
from m4miner.adapters.pool.unmineable import UnmineableAdapter


@respx.mock
async def test_unmineable_stats_and_payouts() -> None:
    addr = "ltc1qunmtest"
    respx.get(f"https://api.unmineable.com/v4/address/{addr}", params={"coin": "LTC"}).mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "uuid": "uuid-123",
                    "balance": "0.0045",
                    "total_paid": "0.025",
                    "payment_threshold": "0.001",
                    "reported_hashrate": 4100,
                    "calculated_hashrate": 3950,
                },
            },
        )
    )
    respx.get("https://api.unmineable.com/v4/account/uuid-123/stats").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "balance": "0.0045",
                    "paid": "0.025",
                    "mining_fee": "0.75",
                    "rewarded": {
                        "past_24h": "0.0012",
                        "past_7d": "0.0084",
                        "past_30d": "0.0295",
                    },
                    "randomx": {"reported_hashrate": 4200, "calculated_hashrate": 4050},
                    "workers": [{"name": "m4", "online": True}],
                },
            },
        )
    )
    respx.get("https://api.unmineable.com/v4/account/uuid-123/workers").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "randomx": {
                        "workers": [
                            {
                                "name": "mac-mini-m4",
                                "online": True,
                                "rhr": "4200",
                                "chr": "4050",
                                "last": 1700000100000,
                            }
                        ]
                    }
                },
            },
        )
    )
    respx.get("https://api.unmineable.com/v4/account/uuid-123/payments").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "list": [
                        {
                            "tx": "tx_unm_001",
                            "amount": "0.015",
                            "timestamp": 1700000100,
                            "status": "paid",
                        }
                    ]
                },
            },
        )
    )

    adapter = UnmineableAdapter()
    try:
        stats = await adapter.fetch_stats("LTC", addr)
        assert stats.provider == "unmineable"
        assert stats.reported_hashrate_hs == 4200.0
        assert stats.effective_hashrate_hs == 4050.0
        assert stats.unpaid_balance == pytest.approx(0.0045)
        assert stats.payout_threshold == pytest.approx(0.001)
        assert stats.workers_online == 1
        assert stats.mining_fee_pct == pytest.approx(0.75)
        assert stats.rewarded_24h == pytest.approx(0.0012)
        assert stats.rewarded_7d == pytest.approx(0.0084)
        assert stats.rewarded_30d == pytest.approx(0.0295)
        assert stats.workers[0]["name"] == "mac-mini-m4"
        assert stats.workers[0]["algorithm"] == "randomx"
        assert stats.dashboard_url == f"https://unmineable.com/address/{addr}?coin=LTC"

        payouts = await adapter.fetch_payouts("LTC", addr)
        assert len(payouts) == 1
        assert payouts[0].txid == "tx_unm_001"
        assert payouts[0].amount == pytest.approx(0.015)
    finally:
        await adapter.aclose()


@respx.mock
async def test_moneroocean_stats_and_payouts() -> None:
    addr = "44tLjmXrmo"
    respx.get(f"https://api.moneroocean.stream/miner/{addr}/stats").mock(
        return_value=httpx.Response(
            200,
            json={
                "hash": 4100,
                "hash2": 4300,
                "amtDue": 2500000000,  # 0.0025 XMR
                "amtPaid": 15000000000,  # 0.015 XMR
                "activeWorkers": 1,
            },
        )
    )
    respx.get(f"https://api.moneroocean.stream/miner/{addr}/payments").mock(
        return_value=httpx.Response(
            200,
            json=[
                {"txnHash": "tx_mo_001", "amount": 5000000000, "ts": 1700000200},
            ],
        )
    )

    adapter = MoneroOceanAdapter()
    try:
        stats = await adapter.fetch_stats("XMR", addr)
        assert stats.provider == "moneroocean"
        assert stats.unpaid_balance == pytest.approx(0.0025)
        assert stats.paid_total == pytest.approx(0.015)
        assert stats.effective_hashrate_hs == 4300.0

        payouts = await adapter.fetch_payouts("XMR", addr)
        assert len(payouts) == 1
        assert payouts[0].txid == "tx_mo_001"
        assert payouts[0].amount == pytest.approx(0.005)
    finally:
        await adapter.aclose()


@respx.mock
async def test_twominers_stats_and_payouts() -> None:
    addr = "RTestRvnAddr"
    respx.get(f"https://rvn.2miners.com/api/accounts/{addr}").mock(
        return_value=httpx.Response(
            200,
            json={
                "currentHashrate": 3800,
                "hashrate": 3900,
                "workersOnline": 1,
                "stats": {"balance": 150000000, "paid": 500000000},
                "config": {"minPayout": 1000000000},
                "payments": [
                    {"tx": "tx_2m_001", "amount": 500000000, "timestamp": 1700000300},
                ],
            },
        )
    )

    adapter = TwoMinersAdapter()
    try:
        stats = await adapter.fetch_stats("RVN", addr)
        assert stats.provider == "2miners"
        assert stats.unpaid_balance == pytest.approx(1.5)
        assert stats.paid_total == pytest.approx(5.0)
        assert stats.payout_threshold == pytest.approx(10.0)

        payouts = await adapter.fetch_payouts("RVN", addr)
        assert len(payouts) == 1
        assert payouts[0].txid == "tx_2m_001"
        assert payouts[0].amount == pytest.approx(5.0)
    finally:
        await adapter.aclose()


@respx.mock
async def test_zergpool_stats_and_payouts() -> None:
    addr = "ltc1qzerg"
    respx.get("https://zergpool.com/api/wallet", params={"address": addr}).mock(
        return_value=httpx.Response(
            200,
            json={
                "currency": "LTC",
                "hashrate": 4050,
                "unpaid": 0.002,
                "total": 0.01,
                "minpay": 0.001,
                "miners": [{"id": "m4"}],
                "payouts": [{"tx": "tx_zerg_001", "amount": 0.01, "time": 1700000400}],
            },
        )
    )

    adapter = ZergpoolAdapter()
    try:
        stats = await adapter.fetch_stats("LTC", addr)
        assert stats.provider == "zergpool"
        assert stats.coin == "LTC"
        assert stats.unpaid_balance == pytest.approx(0.002)
        assert stats.workers_online == 1

        payouts = await adapter.fetch_payouts("LTC", addr)
        assert len(payouts) == 1
        assert payouts[0].txid == "tx_zerg_001"
    finally:
        await adapter.aclose()


@respx.mock
async def test_pool_adapters_timeout_and_http_error_handling() -> None:
    respx.get("https://api.unmineable.com/v4/address/addr1", params={"coin": "LTC"}).mock(
        side_effect=httpx.ReadTimeout("pool timeout")
    )
    respx.get("https://api.moneroocean.stream/miner/addr2/stats").mock(
        return_value=httpx.Response(503, text="Service Unavailable")
    )
    respx.get("https://ltc.2miners.com/api/accounts/addr3").mock(
        return_value=httpx.Response(429, text="Rate limited")
    )
    respx.get("https://zergpool.com/api/wallet", params={"address": "addr4"}).mock(
        return_value=httpx.Response(500, text="Internal Error")
    )

    unm = UnmineableAdapter()
    mo = MoneroOceanAdapter()
    tm = TwoMinersAdapter()
    zp = ZergpoolAdapter()
    try:
        with pytest.raises(httpx.TimeoutException):
            await unm.fetch_stats("LTC", "addr1")
        with pytest.raises(httpx.HTTPStatusError):
            await mo.fetch_stats("XMR", "addr2")
        with pytest.raises(httpx.HTTPStatusError):
            await tm.fetch_stats("LTC", "addr3")
        with pytest.raises(httpx.HTTPStatusError):
            await zp.fetch_stats("LTC", "addr4")
    finally:
        await unm.aclose()
        await mo.aclose()
        await tm.aclose()
        await zp.aclose()
