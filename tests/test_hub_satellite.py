"""End-to-end Hub & Satellite cluster, OCI multi-worker ingestion, and SQLite v2 tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from m4miner.adapters.miner.srbminer import SimulatedIGPUMinerAdapter
from m4miner.adapters.miner.xmrig import SimulatedMinerAdapter
from m4miner.adapters.pool.base import PoolAdapter, PoolPayout, PoolStats
from m4miner.adapters.telemetry.base import HardwareMetrics, TelemetryProvider
from m4miner.cluster.hub import SatellitePoller
from m4miner.cluster.models import NodeTelemetryPayload
from m4miner.cluster.satellite import create_satellite_app
from m4miner.config import (
    AppSettings,
    ClusterConfig,
    ExchangeConfig,
    MinerConfig,
    PoolConfig,
    WindowsHardwareConfig,
)
from m4miner.core.ledger import Ledger
from m4miner.core.orchestrator import Orchestrator
from m4miner.observability.dashboard import create_app


class _FixedTelemetry(TelemetryProvider):
    def __init__(self, metrics: HardwareMetrics) -> None:
        self._metrics = metrics

    async def read(self) -> HardwareMetrics:
        return self._metrics


class _ForbiddenPool(PoolAdapter):
    async def fetch_stats(self, coin: str, address: str) -> PoolStats:
        raise AssertionError("Satellite must NEVER call PoolAdapter.fetch_stats")

    async def fetch_payouts(self, coin: str, address: str) -> list[PoolPayout]:
        raise AssertionError("Satellite must NEVER call PoolAdapter.fetch_payouts")


class _StubHubPool(PoolAdapter):
    async def fetch_stats(self, coin: str, address: str) -> PoolStats:
        return PoolStats(
            provider="unmineable",
            coin=coin,
            network="SOL",
            address=address,
            unpaid_balance=0.032,
            payout_threshold=0.05,
            paid_total=0.25,
            rewarded_24h=0.006,
            rewarded_7d=0.042,
            rewarded_30d=0.18,
            workers_online=2,
            workers=[
                {
                    "name": "mac_mini_m4",
                    "algorithm": "rx/0",
                    "online": True,
                    "reported_hs": 3800.0,
                    "calculated_hs": 3750.0,
                },
                {
                    "name": "aokzoe_a1_pro",
                    "algorithm": "rx/0",
                    "online": True,
                    "reported_hs": 4200.0,
                    "calculated_hs": 4150.0,
                },
            ],
        )

    async def fetch_payouts(self, coin: str, address: str) -> list[PoolPayout]:
        return []


def test_satellite_api_token_enforcement_and_no_binance_in_satellite_role(
    tmp_path: Path,
) -> None:
    # Unconfigured token returns 503
    unconfigured = TestClient(
        create_satellite_app(
            telemetry_provider=lambda: {
                "worker_name": "aokzoe_a1_pro",
                "platform": "win32",
                "role": "satellite",
                "status": "healthy",
            },
            node_token=None,
            app_env="production",
        )
    )
    assert unconfigured.get("/telemetry").status_code == 503

    # Configured token enforces 401/403 on missing/wrong X-Node-Token and 200 on valid
    sat_app = create_satellite_app(
        telemetry_provider=lambda: NodeTelemetryPayload(
            worker_name="aokzoe_a1_pro",
            platform="win32",
            role="satellite",
            status="healthy",
            online=True,
            cpu_temp_c=73.5,
            igpu_temp_c=64.0,
            package_power_watts=26.2,
            tdp_limit_watts=25.0,
            ac_connected=True,
            battery_pct=100,
            cpu_hashrate_hs=4200.0,
            igpu_hashrate_hs=28_500_000.0,
            combined_hashrate_hs=28_504_200.0,
            threads=8,
            mining_mode="dual_hybrid",
            thermal_state="NORMAL",
            accepted_shares=15,
            rejected_shares=0,
            recorded_at=1700000000.0,
        ),
        node_token="sat-node-token-987654",  # noqa: S106
        app_env="production",
    )
    client = TestClient(sat_app)
    assert client.get("/health/live").status_code == 200
    assert client.get("/telemetry").status_code in (401, 403)
    assert (
        client.get("/telemetry", headers={"X-Node-Token": "wrong-token"}).status_code
        in (401, 403)
    )

    ok_resp = client.get("/telemetry", headers={"X-Node-Token": "sat-node-token-987654"})
    assert ok_resp.status_code == 200
    data = ok_resp.json()
    assert data["worker_name"] == "aokzoe_a1_pro"
    assert data["role"] == "satellite"
    assert data["cpu_hashrate_hs"] == 4200.0
    assert data["igpu_hashrate_hs"] == 28_500_000.0
    assert data["ac_connected"] is True
    assert "script-src 'self'" in ok_resp.headers["Content-Security-Policy"]


async def test_satellite_orchestrator_makes_zero_binance_or_pool_calls(tmp_path: Path) -> None:
    forbidden_binance = MagicMock()
    forbidden_binance.validate_deposit_target.side_effect = AssertionError(
        "Satellite must NEVER call Binance"
    )
    forbidden_binance.fetch_recent_deposits.side_effect = AssertionError(
        "Satellite must NEVER call Binance"
    )

    sat_settings = AppSettings(
        cluster=ClusterConfig(role="satellite"),
        miner=MinerConfig(threads=8, worker_name="aokzoe_a1_pro"),
        windows=WindowsHardwareConfig(mining_mode="dual_hybrid", pause_on_battery=True),
        exchange=ExchangeConfig(enabled=True, destination="binance"),
    )
    orch = Orchestrator(
        settings=sat_settings,
        miner=SimulatedMinerAdapter(threads=8),
        igpu_miner=SimulatedIGPUMinerAdapter(),
        telemetry=_FixedTelemetry(
            HardwareMetrics(cpu_temp_c=71.0, ac_connected=True, battery_pct=100)
        ),
        pool=_ForbiddenPool(),
        ledger=Ledger(tmp_path / "sat_zero_binance.db"),
        binance=forbidden_binance,
    )
    await orch.preflight()
    await orch.step(now_monotonic=10.0)
    await orch.reconcile_payouts(now=20.0)

    forbidden_binance.validate_deposit_target.assert_not_called()
    forbidden_binance.fetch_recent_deposits.assert_not_called()


@respx.mock
async def test_satellite_poller_timeout_and_http_500_preserve_last_seen_at() -> None:
    url_ok_then_timeout = "http://192.168.1.77:8788"
    url_500 = "http://192.168.1.78:8788"

    route1 = respx.get(f"{url_ok_then_timeout}/telemetry").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "worker_name": "aokzoe_a1_pro",
                    "platform": "win32",
                    "role": "satellite",
                    "status": "healthy",
                    "cpu_temp_c": 72.0,
                    "cpu_hashrate_hs": 4100.0,
                    "igpu_hashrate_hs": 27_000_000.0,
                    "combined_hashrate_hs": 27_004_100.0,
                    "threads": 8,
                    "recorded_at": 55555.0,
                },
            ),
            httpx.ReadTimeout("timed out after 2.0s"),
        ]
    )
    respx.get(f"{url_500}/telemetry").mock(
        return_value=httpx.Response(500, json={"detail": "Internal error"})
    )

    poller = SatellitePoller(
        [url_ok_then_timeout, url_500],
        node_token="hub-shared-token",  # noqa: S106
        timeout_seconds=2.0,
    )
    try:
        states1 = await poller.poll_all()
        assert len(states1) == 2
        assert states1[0].online is True
        assert states1[0].worker_name == "aokzoe_a1_pro"
        assert states1[0].last_seen_at == 55555.0
        assert states1[1].online is False
        assert states1[1].status == "offline"
        assert states1[1].last_error == "HTTPStatusError"

        # Verify X-Node-Token header was sent
        assert route1.calls[0].request.headers["X-Node-Token"] == "hub-shared-token"

        # Second poll times out -> goes offline while preserving last_seen_at & worker_name
        states2 = await poller.poll_all()
        assert states2[0].online is False
        assert states2[0].status == "offline"
        assert states2[0].worker_name == "aokzoe_a1_pro"
        assert states2[0].last_seen_at == 55555.0
        assert states2[0].last_error == "ReadTimeout"
        assert states2[0].telemetry is None
    finally:
        await poller.aclose()


async def test_hub_dashboard_and_cluster_endpoint_with_strict_csp(tmp_path: Path) -> None:
    hub_settings = AppSettings(
        cluster=ClusterConfig(role="hub", hub_port=8787, satellite_nodes=["http://192.168.1.77:8788"]),
        miner=MinerConfig(threads=6, worker_name="mac_mini_m4"),
        pool=PoolConfig(
            provider="unmineable",
            coin="SOL",
            network="SOL",
            address="7xKp4n2mQwR9tYv8zLp3cVb6nMk2jHg4fDs8aPq1wXyZ",
            payout_threshold=0.05,
        ),
        exchange=ExchangeConfig(enabled=False),
    )

    sat_payload = NodeTelemetryPayload(
        worker_name="aokzoe_a1_pro",
        platform="win32",
        role="satellite",
        status="healthy",
        online=True,
        cpu_temp_c=74.0,
        igpu_temp_c=63.0,
        package_power_watts=25.5,
        tdp_limit_watts=25.0,
        ac_connected=True,
        battery_pct=99,
        cpu_hashrate_hs=4200.0,
        igpu_hashrate_hs=28_000_000.0,
        combined_hashrate_hs=28_004_200.0,
        threads=8,
        mining_mode="dual_hybrid",
        thermal_state="NORMAL",
        recorded_at=99999.0,
    )
    ledger = Ledger(tmp_path / "hub_cluster.db")
    ledger.upsert_payout_event(
        txid="5Kabc123soltx",
        pool_provider="unmineable",
        coin="SOL",
        network="SOL",
        amount=0.052,
        status="credited",
        exchange_status_code=1,
        now=99900.0,
    )

    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json=sat_payload.model_dump())
    )
    async with httpx.AsyncClient(transport=transport) as client:
        poller = SatellitePoller(
            ["http://192.168.1.77:8788"],
            node_token="hub-tok",  # noqa: S106
            http_client=client,
        )
        hub_orch = Orchestrator(
            settings=hub_settings,
            miner=SimulatedMinerAdapter(threads=6),
            telemetry=_FixedTelemetry(HardwareMetrics(cpu_temp_c=65.0, package_power_watts=21.0)),
            pool=_StubHubPool(),
            ledger=ledger,
            satellite_poller=poller,
        )
        await hub_orch.step(now_monotonic=30.0)

    app = create_app(
        ledger=ledger,
        orchestrator=hub_orch,
        control_plane_token="ctrl-tok-123456",  # noqa: S106
        app_env="production",
    )
    tc = TestClient(app)

    home = tc.get("/")
    assert home.status_code == 200
    assert "mac_mini_m4" in home.text
    assert "Cluster Hub &amp; Satellite Fleet" in home.text
    assert "script-src 'self'" in home.headers["Content-Security-Policy"]
    assert "default-src 'self'" in home.headers["Content-Security-Policy"]
    assert home.headers["X-Frame-Options"] == "DENY"

    cluster_res = tc.get("/api/cluster")
    assert cluster_res.status_code == 200
    body = cluster_res.json()
    assert body["role"] == "hub"
    by_name = {n["worker_name"]: n for n in body["nodes"]}
    assert set(by_name.keys()) == {"mac_mini_m4", "aokzoe_a1_pro"}
    assert by_name["aokzoe_a1_pro"]["telemetry"]["igpu_hashrate_hs"] == 28_000_000.0

    fin = body["financial"]
    assert fin["unpaid_balance"] == pytest.approx(0.032)
    assert fin["payout_progress_pct"] == pytest.approx(64.0)
    assert fin["estimated_daily_coin"] == pytest.approx(0.006)
    assert fin["estimated_monthly_coin"] == pytest.approx(0.18)
    assert fin["combined_cpu_hashrate_hs"] > 4200.0
    assert fin["combined_igpu_hashrate_hs"] == pytest.approx(28_000_000.0)
    assert fin["recent_payouts"][0]["txid"] == "5Kabc123soltx"


def test_oci_control_plane_multi_worker_ingestion_without_overwrite(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "oci_multi.db")
    app = create_app(
        ledger=ledger,
        control_plane_token="oci-bearer-token-32chars-valid",  # noqa: S106
        app_env="production",
    )
    tc = TestClient(app)
    headers = {"Authorization": "Bearer oci-bearer-token-32chars-valid"}

    mac_payload = {
        "worker": "mac_mini_m4",
        "profile": "mac-mini-m4-balanced",
        "snapshot": {
            "role": "hub",
            "platform": "darwin",
            "thermal_state": "NORMAL",
            "mining_mode": "cpu_only",
            "miner": {"running": True, "paused": False, "hashrate_hs": 3850.0, "threads": 6},
            "hardware": {"cpu_temp_c": 63.0, "package_power_watts": 20.5},
            "pool": {
                "provider": "unmineable",
                "coin": "SOL",
                "network": "SOL",
                "unpaid_balance": 0.04,
                "payout_threshold": 0.05,
                "rewarded_24h": 0.007,
            },
        },
    }
    win_payload = {
        "worker": "aokzoe_a1_pro",
        "profile": "aokzoe-a1-pro-satellite",
        "snapshot": {
            "role": "satellite",
            "platform": "win32",
            "thermal_state": "NORMAL",
            "mining_mode": "dual_hybrid",
            "miner": {"running": True, "paused": False, "hashrate_hs": 4150.0, "threads": 8},
            "igpu_miner": {"running": True, "paused": False, "hashrate_hs": 28_200_000.0},
            "hardware": {
                "cpu_temp_c": 74.0,
                "igpu_temp_c": 64.0,
                "package_power_watts": 25.0,
                "tdp_limit_watts": 25.0,
                "ac_connected": True,
                "battery_pct": 99,
            },
        },
    }

    assert tc.post("/api/v1/telemetry/ingest", json=mac_payload, headers=headers).status_code == 200
    assert tc.post("/api/v1/telemetry/ingest", json=win_payload, headers=headers).status_code == 200

    cluster = tc.get("/api/cluster").json()
    nodes = {n["worker_name"]: n for n in cluster["nodes"]}
    assert set(nodes.keys()) == {"mac_mini_m4", "aokzoe_a1_pro"}
    assert nodes["mac_mini_m4"]["telemetry"]["cpu_hashrate_hs"] == pytest.approx(3850.0)
    assert nodes["aokzoe_a1_pro"]["telemetry"]["cpu_hashrate_hs"] == pytest.approx(4150.0)
    assert nodes["aokzoe_a1_pro"]["telemetry"]["igpu_hashrate_hs"] == pytest.approx(28_200_000.0)
    assert cluster["financial"]["combined_cpu_hashrate_hs"] == pytest.approx(8000.0)
    assert cluster["financial"]["combined_igpu_hashrate_hs"] == pytest.approx(28_200_000.0)
    assert cluster["financial"]["payout_progress_pct"] == pytest.approx(80.0)


def test_sqlite_legacy_to_v2_migration_preserves_mac_mini_history(tmp_path: Path) -> None:
    db_path = tmp_path / "mac_legacy_v1.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE telemetry_samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recorded_at REAL NOT NULL,
            hashrate_hs REAL NOT NULL,
            threads INTEGER NOT NULL,
            cpu_temp_c REAL,
            gpu_temp_c REAL,
            package_power_watts REAL,
            thermal_state TEXT NOT NULL,
            cpu_speed_limit_pct INTEGER,
            thermal_throttling INTEGER NOT NULL DEFAULT 0,
            accepted_shares INTEGER NOT NULL DEFAULT 0,
            rejected_shares INTEGER NOT NULL DEFAULT 0,
            unpaid_balance REAL NOT NULL DEFAULT 0.0,
            efficiency_hs_per_watt REAL
        );
        CREATE TABLE payout_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            txid TEXT NOT NULL UNIQUE,
            pool_provider TEXT NOT NULL,
            coin TEXT NOT NULL,
            network TEXT NOT NULL,
            amount REAL NOT NULL,
            status TEXT NOT NULL,
            exchange_status_code INTEGER,
            pool_seen_at REAL NOT NULL,
            exchange_seen_at REAL,
            credited_at REAL,
            notes TEXT
        );
        INSERT INTO telemetry_samples (
            recorded_at, hashrate_hs, threads, cpu_temp_c, package_power_watts,
            thermal_state, accepted_shares, unpaid_balance, efficiency_hs_per_watt
        ) VALUES (1700000001.0, 3920.5, 6, 62.5, 20.1, 'NORMAL', 42, 0.025, 195.0);
        INSERT INTO payout_events (
            txid, pool_provider, coin, network, amount, status, exchange_status_code, pool_seen_at
        ) VALUES ('legacy-tx-001', 'unmineable', 'SOL', 'SOL', 0.051, 'credited', 1, 1700000002.0);
        """
    )
    conn.commit()
    conn.close()

    ledger = Ledger(db_path)
    # Historical Mac Mini sample & payout preserved intact
    history = ledger.get_recent_telemetry(limit=10)
    assert len(history) == 1
    assert history[0]["hashrate_hs"] == pytest.approx(3920.5)
    assert history[0]["worker_name"] == "mac-mini-m4"
    assert history[0]["device_role"] == "hub"
    assert history[0]["igpu_hashrate_hs"] == 0.0
    assert history[0]["mining_mode"] == "cpu_only"
    assert ledger.get_payout_events()[0]["txid"] == "legacy-tx-001"

    # Subsequent Windows Satellite writes coexist cleanly
    ledger.record_telemetry(
        hashrate_hs=4250.0,
        threads=8,
        cpu_temp_c=74.2,
        gpu_temp_c=63.1,
        package_power_watts=25.4,
        thermal_state="NORMAL",
        worker_name="aokzoe_a1_pro",
        device_role="satellite",
        igpu_hashrate_hs=28_100_000.0,
        tdp_watts=25.0,
        ac_connected=True,
        battery_pct=98,
        mining_mode="dual_hybrid",
        recorded_at=1700000100.0,
    )
    by_worker = {r["worker_name"]: r for r in ledger.get_latest_by_worker()}
    assert set(by_worker.keys()) == {"mac-mini-m4", "aokzoe_a1_pro"}
    assert by_worker["mac-mini-m4"]["hashrate_hs"] == pytest.approx(3920.5)
    assert by_worker["aokzoe_a1_pro"]["igpu_hashrate_hs"] == pytest.approx(28_100_000.0)
