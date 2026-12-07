"""Tests for Binance Wallet SAPI HMAC signing, guardrails, and SQLite TXID reconciliation."""

from __future__ import annotations

import hashlib
import hmac
from pathlib import Path
from urllib.parse import urlencode

import httpx
import pytest
import respx

from m4miner.adapters.exchange.binance import BinanceClient, BinanceValidationError
from m4miner.adapters.miner.xmrig import SimulatedMinerAdapter
from m4miner.adapters.pool.base import PoolAdapter, PoolPayout, PoolStats
from m4miner.adapters.telemetry.macos import HardwareMetrics, TelemetryProvider
from m4miner.config import AppSettings, ExchangeConfig, MinerConfig, PoolConfig
from m4miner.core.ledger import Ledger
from m4miner.core.orchestrator import Orchestrator


def _mock_binance_happy_path(
    *,
    enable_withdrawals: bool = False,
    deposit_enable: bool = True,
    deposit_dust: str = "0.0001",
    address: str = "ltc1qbinancevalid",
    tag: str = "",
) -> None:
    respx.get("https://api.binance.com/sapi/v1/account/apiRestrictions").mock(
        return_value=httpx.Response(
            200,
            json={"enableReading": True, "enableWithdrawals": enable_withdrawals},
        )
    )
    respx.get("https://api.binance.com/sapi/v1/capital/config/getall").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "coin": "LTC",
                    "depositAllEnable": True,
                    "networkList": [
                        {
                            "network": "LTC",
                            "depositEnable": deposit_enable,
                            "depositDust": deposit_dust,
                            "depositDesc": "Maintenance" if not deposit_enable else "",
                        }
                    ],
                }
            ],
        )
    )
    respx.get("https://api.binance.com/sapi/v1/capital/deposit/address").mock(
        return_value=httpx.Response(
            200,
            json={"address": address, "coin": "LTC", "tag": tag, "url": ""},
        )
    )


def test_binance_hmac_sha256_signature() -> None:
    client = BinanceClient(api_key="pub_key_123", api_secret="secret_key_abc")  # noqa: S106
    signed = client.sign_params({"coin": "LTC", "timestamp": 1700000000000, "recvWindow": 5000})
    expected_qs = urlencode(
        {"coin": "LTC", "timestamp": 1700000000000, "recvWindow": 5000}
    )
    expected_sig = hmac.new(
        b"secret_key_abc",
        expected_qs.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    assert signed["signature"] == expected_sig


@respx.mock
async def test_binance_validate_deposit_target_happy_path() -> None:
    _mock_binance_happy_path(address="ltc1qbinancevalid", tag="9988")
    client = BinanceClient(api_key="pub_key_123", api_secret="secret_key_abc")  # noqa: S106
    try:
        res = await client.validate_deposit_target(
            coin="LTC",
            network="LTC",
            expected_address="ltc1qbinancevalid",
            expected_memo="9988",
            pool_payout_threshold=0.001,
            require_withdrawals_disabled=True,
        )
        assert res.valid is True
        assert res.withdrawals_disabled is True
        assert res.deposit_dust == pytest.approx(0.0001)
        first_req = respx.calls[0].request
        assert first_req.headers["X-MBX-APIKEY"] == "pub_key_123"
        assert "signature=" in str(first_req.url)
    finally:
        await client.aclose()


@respx.mock
async def test_binance_refuses_withdrawals_enabled() -> None:
    _mock_binance_happy_path(enable_withdrawals=True)
    client = BinanceClient(api_key="pub_key_123", api_secret="secret_key_abc")  # noqa: S106
    try:
        with pytest.raises(BinanceValidationError, match="enableWithdrawals=True"):
            await client.validate_deposit_target(
                coin="LTC",
                network="LTC",
                expected_address="ltc1qbinancevalid",
                pool_payout_threshold=0.001,
                require_withdrawals_disabled=True,
            )
    finally:
        await client.aclose()


@respx.mock
async def test_binance_refuses_non_read_only_trade_permissions() -> None:
    respx.get("https://api.binance.com/sapi/v1/account/apiRestrictions").mock(
        return_value=httpx.Response(
            200,
            json={
                "enableReading": True,
                "enableWithdrawals": False,
                "enableSpotAndMarginTrading": True,
                "enableFutures": False,
            },
        )
    )
    client = BinanceClient(api_key="pub_key_123", api_secret="secret_key_abc")  # noqa: S106
    try:
        with pytest.raises(BinanceValidationError, match="strictly Read-Only"):
            await client.validate_deposit_target(
                coin="LTC",
                network="LTC",
                expected_address="ltc1qbinancevalid",
                pool_payout_threshold=0.001,
                require_read_only=True,
            )
    finally:
        await client.aclose()


@respx.mock
async def test_binance_refuses_deposit_disabled_and_dust_exceeding_threshold() -> None:
    _mock_binance_happy_path(deposit_enable=False)
    client = BinanceClient(api_key="pub_key_123", api_secret="secret_key_abc")  # noqa: S106
    try:
        with pytest.raises(BinanceValidationError, match="Deposits disabled"):
            await client.validate_deposit_target(
                coin="LTC",
                network="LTC",
                expected_address="ltc1qbinancevalid",
                pool_payout_threshold=0.001,
            )
    finally:
        await client.aclose()

    respx.reset()
    _mock_binance_happy_path(deposit_enable=True, deposit_dust="0.01")
    client2 = BinanceClient(api_key="pub_key_123", api_secret="secret_key_abc")  # noqa: S106
    try:
        with pytest.raises(BinanceValidationError, match="depositDust"):
            await client2.validate_deposit_target(
                coin="LTC",
                network="LTC",
                expected_address="ltc1qbinancevalid",
                pool_payout_threshold=0.001,
            )
    finally:
        await client2.aclose()


@respx.mock
async def test_binance_refuses_address_and_memo_mismatch() -> None:
    _mock_binance_happy_path(address="ltc1qactualbinance", tag="memo-1")
    client = BinanceClient(api_key="pub_key_123", api_secret="secret_key_abc")  # noqa: S106
    try:
        with pytest.raises(BinanceValidationError, match="does not match Binance deposit address"):
            await client.validate_deposit_target(
                coin="LTC",
                network="LTC",
                expected_address="ltc1qdifferent",
                expected_memo="memo-1",
                pool_payout_threshold=0.001,
            )
        with pytest.raises(BinanceValidationError, match="memo/tag"):
            await client.validate_deposit_target(
                coin="LTC",
                network="LTC",
                expected_address="ltc1qactualbinance",
                expected_memo="wrong-memo",
                pool_payout_threshold=0.001,
            )
    finally:
        await client.aclose()


class _StaticTelemetry(TelemetryProvider):
    async def read(self) -> HardwareMetrics:
        return HardwareMetrics(cpu_temp_c=62.0, package_power_watts=16.0)


class _ReconcilePool(PoolAdapter):
    async def fetch_stats(self, coin: str, address: str) -> PoolStats:
        return PoolStats(provider="unmineable", coin=coin, address=address)

    async def fetch_payouts(self, coin: str, address: str) -> list[PoolPayout]:
        return [
            PoolPayout(txid="tx_credited_01", amount=0.005, coin="LTC"),
            PoolPayout(txid="tx_pending_02", amount=0.003, coin="LTC"),
            PoolPayout(txid="tx_in_transit_03", amount=0.002, coin="LTC"),
        ]


@respx.mock
async def test_txid_reconciliation_in_sqlite_ledger(tmp_path: Path) -> None:
    respx.get("https://api.binance.com/sapi/v1/capital/deposit/hisrec").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "txId": "tx_credited_01",
                    "coin": "LTC",
                    "network": "LTC",
                    "amount": "0.005",
                    "status": 1,
                    "address": "ltc1qbinancevalid",
                    "insertTime": 1700000100000,
                },
                {
                    "txId": "tx_pending_02",
                    "coin": "LTC",
                    "network": "LTC",
                    "amount": "0.003",
                    "status": 0,
                    "address": "ltc1qbinancevalid",
                    "insertTime": 1700000200000,
                },
            ],
        )
    )

    settings = AppSettings(
        miner=MinerConfig(threads=4),
        pool=PoolConfig(
            provider="unmineable",
            coin="LTC",
            network="LTC",
            address="ltc1qbinancevalid",
        ),
        exchange=ExchangeConfig(enabled=True, destination="binance"),
    )
    ledger = Ledger(tmp_path / "reconcile.db")
    binance = BinanceClient(api_key="k", api_secret="s")  # noqa: S106
    orch = Orchestrator(
        settings=settings,
        miner=SimulatedMinerAdapter(threads=4),
        telemetry=_StaticTelemetry(),
        pool=_ReconcilePool(),
        ledger=ledger,
        binance=binance,
    )

    try:
        await orch.reconcile_payouts(now=100.0)
        events = {row["txid"]: row for row in ledger.get_payout_events()}
        assert events["tx_credited_01"]["status"] == "credited"
        assert events["tx_credited_01"]["exchange_status_code"] == 1
        assert events["tx_credited_01"]["credited_at"] is not None

        assert events["tx_pending_02"]["status"] == "exchange_pending"
        assert events["tx_pending_02"]["exchange_status_code"] == 0
        assert events["tx_pending_02"]["credited_at"] is None

        assert events["tx_in_transit_03"]["status"] == "pool_sent"
        assert events["tx_in_transit_03"]["exchange_seen_at"] is None
    finally:
        await binance.aclose()
