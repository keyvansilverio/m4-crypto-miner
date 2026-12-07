"""Tests for XMRig HTTP/JSON-RPC adapter (respx mocks) and restart backoff."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import respx

from m4miner.adapters.miner.xmrig import XMRigAdapter, build_pool_credentials
from m4miner.adapters.pool.base import PoolAdapter, PoolPayout, PoolStats
from m4miner.adapters.telemetry.macos import HardwareMetrics, TelemetryProvider
from m4miner.config import AppSettings, ExchangeConfig, MinerConfig, PoolConfig, WatchdogConfig
from m4miner.core.ledger import Ledger
from m4miner.core.orchestrator import Orchestrator


def test_build_pool_credentials_variants() -> None:
    unm = PoolConfig(
        provider="unmineable",
        coin="LTC",
        network="LTC",
        address="ltc1qabc",
        memo="12345",
        referral_code="#abcd-1234",
    )
    user, pwd = build_pool_credentials(unm, "m4-node")
    assert user == "LTC:ltc1qabc:12345.m4-node#abcd-1234"
    assert pwd == "x"  # noqa: S105

    sol_unm = PoolConfig(
        provider="unmineable",
        coin="SOL",
        network="SOL",
        address="7xKp4n2mQwR9tYv8zLp3cVb6nMk2jHg4fDs8aPq1wXyZ",
        referral_code="m4ref",
    )
    s_user, _ = build_pool_credentials(sol_unm, "mac-mini-m4")
    assert s_user == "SOL:7xKp4n2mQwR9tYv8zLp3cVb6nMk2jHg4fDs8aPq1wXyZ.mac-mini-m4#m4ref"

    zerg = PoolConfig(provider="zergpool", coin="LTC", network="LTC", address="ltc1qzerg")
    z_user, z_pwd = build_pool_credentials(zerg, "m4-node")
    assert z_user == "ltc1qzerg"
    assert z_pwd == "c=LTC,ID=m4-node"  # noqa: S105


@respx.mock
async def test_xmrig_summary_and_json_rpc_pause_resume() -> None:
    miner_cfg = MinerConfig(threads=4, http_host="127.0.0.1", http_port=18088)
    pool_cfg = PoolConfig(provider="unmineable", coin="LTC", network="LTC", address="ltc1qtest")
    adapter = XMRigAdapter(miner_cfg, pool_cfg, api_token="local-token-123")  # noqa: S106

    fake_proc = MagicMock()
    fake_proc.returncode = None
    fake_proc.pid = 4242
    adapter._process = fake_proc

    summary_route = respx.get("http://127.0.0.1:18088/2/summary").mock(
        return_value=httpx.Response(
            200,
            json={
                "algo": "rx/0",
                "uptime": 120.5,
                "paused": False,
                "hashrate": {"total": [4210.5, 4190.0, 4150.0], "threads": [[1050.0]] * 4},
                "results": {"shares_good": 18, "shares_total": 20},
                "cpu": {"threads": 4},
            },
        )
    )
    rpc_route = respx.post("http://127.0.0.1:18088/json_rpc").mock(
        side_effect=[
            httpx.Response(200, json={"id": 1, "jsonrpc": "2.0", "result": {"status": "OK"}}),
            httpx.Response(200, json={"id": 1, "jsonrpc": "2.0", "result": {"status": "OK"}}),
        ]
    )

    try:
        status = await adapter.get_status()
        assert summary_route.called
        assert summary_route.calls[0].request.headers["Authorization"] == "Bearer local-token-123"
        assert status.running is True
        assert status.paused is False
        assert status.hashrate_hs == 4210.5
        assert status.accepted_shares == 18
        assert status.rejected_shares == 2
        assert status.reject_ratio == pytest.approx(0.10)
        assert status.threads == 4

        await adapter.pause()
        assert adapter._paused is True
        await adapter.resume()
        assert adapter._paused is False
        assert rpc_route.call_count == 2
        assert b'"method":"pause"' in rpc_route.calls[0].request.content
        assert b'"method":"resume"' in rpc_route.calls[1].request.content
    finally:
        adapter._process = None
        await adapter.aclose()


@respx.mock
async def test_xmrig_summary_http_error_and_rpc_error() -> None:
    miner_cfg = MinerConfig(threads=4, http_host="127.0.0.1", http_port=18088)
    pool_cfg = PoolConfig(provider="unmineable", coin="LTC", network="LTC", address="ltc1qtest")
    adapter = XMRigAdapter(miner_cfg, pool_cfg)

    fake_proc = MagicMock()
    fake_proc.returncode = None
    adapter._process = fake_proc

    respx.get("http://127.0.0.1:18088/2/summary").mock(
        return_value=httpx.Response(503, text="starting up")
    )
    respx.post("http://127.0.0.1:18088/json_rpc").mock(
        return_value=httpx.Response(
            200,
            json={"id": 1, "jsonrpc": "2.0", "error": {"code": -32601, "message": "Method error"}},
        )
    )
    assert adapter.api_token
    assert "--http-access-token" in adapter._build_command()

    try:
        status = await adapter.get_status()
        assert status.running is True
        assert status.hashrate_hs == 0.0
        with pytest.raises(RuntimeError, match="JSON-RPC error"):
            await adapter.pause()
    finally:
        adapter._process = None
        await adapter.aclose()


async def test_xmrig_set_threads_restarts_when_running(monkeypatch: pytest.MonkeyPatch) -> None:
    miner_cfg = MinerConfig(threads=4)
    pool_cfg = PoolConfig(provider="unmineable", coin="LTC", network="LTC", address="ltc1qtest")
    adapter = XMRigAdapter(miner_cfg, pool_cfg, api_token="tok")  # noqa: S106

    proc1 = MagicMock()
    proc1.returncode = None
    proc1.pid = 101
    proc1.wait = AsyncMock(return_value=0)
    proc2 = MagicMock()
    proc2.returncode = None
    proc2.pid = 102
    proc2.wait = AsyncMock(return_value=0)

    spawned = iter([proc1, proc2])

    async def fake_exec(*cmd: str, **kwargs: object) -> MagicMock:
        assert "--tls" in cmd
        assert "--cpu-max-threads-hint" in cmd
        assert "75" in cmd
        return next(spawned)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    try:
        await adapter.start()
        assert adapter._process is proc1
        await adapter.set_threads(2)
        assert adapter.threads == 2
        assert adapter._process is proc2
        proc1.terminate.assert_called_once()
        with pytest.raises(ValueError):
            await adapter.set_threads(11)
    finally:
        await adapter.aclose()


class _FixedTelemetry(TelemetryProvider):
    async def read(self) -> HardwareMetrics:
        return HardwareMetrics(cpu_temp_c=60.0, package_power_watts=18.0, load_avg_1m=1.0)


class _DummyPool(PoolAdapter):
    async def fetch_stats(self, coin: str, address: str) -> PoolStats:
        return PoolStats(provider="unmineable", coin=coin, address=address)

    async def fetch_payouts(self, coin: str, address: str) -> list[PoolPayout]:
        return []


async def test_orchestrator_restart_backoff_and_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    settings = AppSettings(
        miner=MinerConfig(threads=4),
        exchange=ExchangeConfig(enabled=False),
        watchdog=WatchdogConfig(
            restart_backoff_initial_seconds=5.0,
            restart_backoff_max_seconds=20.0,
            max_consecutive_failures=4,
        ),
    )

    failing_miner = MagicMock()
    failing_miner.is_running = AsyncMock(return_value=False)
    failing_miner.start = AsyncMock(side_effect=OSError("xmrig binary missing"))
    failing_miner.stop = AsyncMock()

    ledger = Ledger(tmp_path / "backoff.db")
    orch = Orchestrator(
        settings=settings,
        miner=failing_miner,
        telemetry=_FixedTelemetry(),
        pool=_DummyPool(),
        ledger=ledger,
    )

    await orch.step(now_monotonic=100.0)
    await orch.step(now_monotonic=110.0)
    await orch.step(now_monotonic=120.0)
    assert sleeps == [5.0, 10.0, 20.0]
    assert orch.state.consecutive_failures == 3
    assert orch._stop_event.is_set() is False

    # 4th failure hits max_consecutive_failures=4 and halts supervisor
    await orch.step(now_monotonic=130.0)
    assert orch.state.consecutive_failures == 4
    assert orch._stop_event.is_set() is True
