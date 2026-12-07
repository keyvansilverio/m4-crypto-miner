"""Chaos and watchdog simulations: network outage, >20% reject ratio, overheat, HTTP 503."""

from __future__ import annotations

from pathlib import Path

import httpx
import respx

from m4miner.adapters.miner.xmrig import SimulatedMinerAdapter
from m4miner.adapters.pool.base import PoolAdapter, PoolPayout, PoolStats
from m4miner.adapters.pool.unmineable import UnmineableAdapter
from m4miner.adapters.telemetry.macos import HardwareMetrics, TelemetryProvider
from m4miner.config import (
    AppSettings,
    ExchangeConfig,
    MinerConfig,
    OciPushConfig,
    PoolConfig,
    ThermalConfig,
    WatchdogConfig,
)
from m4miner.core.ledger import Ledger
from m4miner.core.orchestrator import Orchestrator
from m4miner.core.thermal import ThermalState
from m4miner.observability.notifiers import CompositeNotifier, Notifier


class _RecordingNotifier(Notifier):
    def __init__(self) -> None:
        self.events: list[tuple[str, str, str]] = []

    async def send(self, title: str, message: str, severity: str = "info") -> None:
        self.events.append((severity, title, message))


class _ScriptedTelemetry(TelemetryProvider):
    def __init__(self, seq: list[HardwareMetrics]) -> None:
        self._seq = list(seq)
        self._last = seq[-1]

    async def read(self) -> HardwareMetrics:
        if self._seq:
            self._last = self._seq.pop(0)
        return self._last


class _OutagePool(PoolAdapter):
    async def fetch_stats(self, coin: str, address: str) -> PoolStats:
        raise httpx.ConnectError("DNS/network unreachable")

    async def fetch_payouts(self, coin: str, address: str) -> list[PoolPayout]:
        raise httpx.ConnectError("DNS/network unreachable")


async def test_network_outage_does_not_crash_orchestrator(tmp_path: Path) -> None:
    settings = AppSettings(
        miner=MinerConfig(threads=4),
        exchange=ExchangeConfig(enabled=False),
        oci_push=OciPushConfig(enabled=True, url="https://control.example.com"),
    )
    ledger = Ledger(tmp_path / "outage.db")
    miner = SimulatedMinerAdapter(threads=4)
    telemetry = _ScriptedTelemetry([HardwareMetrics(cpu_temp_c=65.0, package_power_watts=18.0)])

    transport = httpx.MockTransport(lambda req: (_ for _ in ()).throw(httpx.ConnectTimeout("down")))
    async with httpx.AsyncClient(transport=transport) as client:
        orch = Orchestrator(
            settings=settings,
            miner=miner,
            telemetry=telemetry,
            pool=_OutagePool(),
            ledger=ledger,
            oci_token="tok-outage",  # noqa: S106
            http_client=client,
        )
        await orch.step(now_monotonic=10.0)

    assert await miner.is_running() is True
    assert orch.state.last_error is not None
    assert "DNS/network" in orch.state.last_error
    assert ledger.get_summary()["telemetry_samples"] == 1


async def test_high_share_rejection_triggers_alert_and_restart(tmp_path: Path) -> None:
    recorder = _RecordingNotifier()
    notifier = CompositeNotifier(channels=[recorder], cooldown_seconds=10.0)
    settings = AppSettings(
        miner=MinerConfig(threads=4),
        exchange=ExchangeConfig(enabled=False),
        watchdog=WatchdogConfig(max_reject_ratio=0.20, min_shares_for_ratio=10),
    )
    miner = SimulatedMinerAdapter(threads=4)
    await miner.start()
    miner._accepted_shares = 5
    miner._rejected_shares = 5  # 50% > 20%
    miner.simulate_reject_spike = True

    ledger = Ledger(tmp_path / "rejects.db")
    orch = Orchestrator(
        settings=settings,
        miner=miner,
        telemetry=_ScriptedTelemetry([HardwareMetrics(cpu_temp_c=65.0, package_power_watts=18.0)]),
        pool=_OutagePool(),
        ledger=ledger,
        notifier=notifier,
    )

    await orch.step(now_monotonic=20.0)

    audits = ledger.get_audit_events()
    assert any(a["event_type"] == "high_reject_ratio" for a in audits)
    assert any("High Share Rejection" in title for _, title, _ in recorder.events)


async def test_overheat_pause_and_post_cooldown_recovery(tmp_path: Path) -> None:
    recorder = _RecordingNotifier()
    notifier = CompositeNotifier(channels=[recorder], cooldown_seconds=10.0)
    settings = AppSettings(
        miner=MinerConfig(threads=4),
        thermal=ThermalConfig(
            max_temp_c=82.0,
            critical_temp_c=90.0,
            resume_temp_c=72.0,
            throttled_threads=2,
            cooldown_seconds=60.0,
        ),
        exchange=ExchangeConfig(enabled=False),
    )
    miner = SimulatedMinerAdapter(threads=4)
    telemetry = _ScriptedTelemetry(
        [
            HardwareMetrics(cpu_temp_c=65.0, package_power_watts=18.0),
            HardwareMetrics(cpu_temp_c=92.0, package_power_watts=38.0),
            HardwareMetrics(cpu_temp_c=70.0, package_power_watts=8.0),
            HardwareMetrics(cpu_temp_c=70.0, package_power_watts=14.0),
        ]
    )
    ledger = Ledger(tmp_path / "overheat.db")
    orch = Orchestrator(
        settings=settings,
        miner=miner,
        telemetry=telemetry,
        pool=_OutagePool(),
        ledger=ledger,
        notifier=notifier,
    )

    # Tick 1: Normal at 4 threads
    await orch.step(now_monotonic=100.0)
    assert orch.state.thermal_state == ThermalState.NORMAL.value
    assert miner.threads == 4

    # Tick 2: Overheat >= 90C -> PAUSED
    await orch.step(now_monotonic=105.0)
    assert orch.state.thermal_state == ThermalState.PAUSED.value
    assert miner._paused is True
    assert any("Thermal PAUSED" in title for _, title, _ in recorder.events)

    # Tick 3: Cooled after 65s -> COOLDOWN, resumed at 2 threads
    await orch.step(now_monotonic=170.0)
    assert orch.state.thermal_state == ThermalState.COOLDOWN.value
    assert miner._paused is False
    assert miner.threads == 2

    # Tick 4: Cooldown window elapsed -> NORMAL, restored to 4 threads
    await orch.step(now_monotonic=235.0)
    assert orch.state.thermal_state == ThermalState.NORMAL.value
    assert miner.threads == 4


@respx.mock
async def test_pool_http_503_resilience_and_recovery(tmp_path: Path) -> None:
    addr = "ltc1qchaos"
    route = respx.get(f"https://api.unmineable.com/v4/address/{addr}", params={"coin": "LTC"}).mock(
        side_effect=[
            httpx.Response(503, text="Upstream busy"),
            httpx.Response(503, text="Upstream busy"),
            httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "balance": "0.0012",
                        "payment_threshold": "0.001",
                        "reported_hashrate": 4000,
                        "calculated_hashrate": 3900,
                    },
                },
            ),
            httpx.Response(200, json={"success": True, "data": {"payments": []}}),
        ]
    )

    settings = AppSettings(
        miner=MinerConfig(threads=4),
        pool=PoolConfig(
            provider="unmineable",
            coin="LTC",
            network="LTC",
            address=addr,
            poll_interval_seconds=15.0,
        ),
        exchange=ExchangeConfig(enabled=False),
    )
    pool = UnmineableAdapter()
    ledger = Ledger(tmp_path / "pool503.db")
    orch = Orchestrator(
        settings=settings,
        miner=SimulatedMinerAdapter(threads=4),
        telemetry=_ScriptedTelemetry([HardwareMetrics(cpu_temp_c=64.0, package_power_watts=17.0)]),
        pool=pool,
        ledger=ledger,
    )

    try:
        # First step encounters 503 on stats and payouts, must not crash
        await orch.step(now_monotonic=100.0)
        assert orch.state.pool_stats is None
        assert orch.state.last_error is not None
        assert ledger.get_summary()["telemetry_samples"] == 1

        # Next poll recovers cleanly when pool returns 200
        await orch.step(now_monotonic=120.0)
        assert route.call_count >= 3
        assert orch.state.pool_stats is not None
        assert orch.state.pool_stats.unpaid_balance == 0.0012
    finally:
        await pool.aclose()


async def test_auto_payout_balance_drop_triggers_immediate_reconcile(tmp_path: Path) -> None:
    class _BalanceDropPool(PoolAdapter):
        def __init__(self) -> None:
            self.balances = [0.06, 0.005]
            self.reconcile_calls = 0

        async def fetch_stats(self, coin: str, address: str) -> PoolStats:
            bal = self.balances.pop(0) if self.balances else 0.005
            return PoolStats(
                provider="unmineable",
                coin=coin,
                address=address,
                unpaid_balance=bal,
                payout_threshold=0.05,
            )

        async def fetch_payouts(self, coin: str, address: str) -> list[PoolPayout]:
            self.reconcile_calls += 1
            if self.reconcile_calls >= 2:
                return [PoolPayout(txid="sol_tx_drop_01", amount=0.055, coin=coin)]
            return []

    recorder = _RecordingNotifier()
    notifier = CompositeNotifier(channels=[recorder], cooldown_seconds=1.0)
    settings = AppSettings(
        miner=MinerConfig(threads=6),
        pool=PoolConfig(
            provider="unmineable",
            coin="SOL",
            network="SOL",
            address="7xKp4n2mQwR9tYv8zLp3cVb6nMk2jHg4fDs8aPq1wXyZ",
            poll_interval_seconds=30.0,
        ),
        exchange=ExchangeConfig(enabled=False, reconcile_interval_seconds=3600.0),
    )
    pool = _BalanceDropPool()
    ledger = Ledger(tmp_path / "drop.db")
    orch = Orchestrator(
        settings=settings,
        miner=SimulatedMinerAdapter(threads=6),
        telemetry=_ScriptedTelemetry([HardwareMetrics(cpu_temp_c=64.0, package_power_watts=19.0)]),
        pool=pool,
        ledger=ledger,
        notifier=notifier,
    )

    # Tick 1: initial balance 0.06 SOL + initial reconcile
    await orch.step(now_monotonic=100.0)
    assert pool.reconcile_calls == 1

    # Tick 2 (40s later, before 3600s reconcile_interval): drop triggers reconcile
    await orch.step(now_monotonic=140.0)
    assert pool.reconcile_calls == 2
    audits = ledger.get_audit_events()
    assert any(a["event_type"] == "auto_payout_detected" for a in audits)
    assert any(p["txid"] == "sol_tx_drop_01" for p in ledger.get_payout_events())
    assert any("Auto-Payout Detected" in title for _, title, _ in recorder.events)
