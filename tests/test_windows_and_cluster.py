"""Tests for Windows 11 AOKZOE A1 Pro support, Hub & Satellite cluster, and battery guard."""

from __future__ import annotations

import json
import logging
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from m4miner.adapters.miner.srbminer import SimulatedIGPUMinerAdapter, SRBMinerAdapter
from m4miner.adapters.miner.xmrig import SimulatedMinerAdapter, XMRigAdapter
from m4miner.adapters.pool.base import PoolAdapter, PoolPayout, PoolStats
from m4miner.adapters.telemetry.base import HardwareMetrics, TelemetryProvider
from m4miner.adapters.telemetry.windows import WindowsTelemetryProvider
from m4miner.cli import app as cli_app
from m4miner.cluster.hub import SatellitePoller
from m4miner.cluster.satellite import create_satellite_app
from m4miner.config import (
    AppSettings,
    ClusterConfig,
    ExchangeConfig,
    MinerConfig,
    PoolConfig,
    ThermalConfig,
    WindowsHardwareConfig,
    load_settings,
)
from m4miner.core.ledger import Ledger
from m4miner.core.orchestrator import Orchestrator
from m4miner.core.thermal import ThermalController, ThermalState
from m4miner.observability.dashboard import create_app
from m4miner.observability.notifiers import WindowsToastNotifier
from m4miner.security.secrets import SecretManager, SecretRedactingFilter, install_log_redaction
from m4miner.windows.display import (
    ES_CONTINUOUS,
    ES_SYSTEM_REQUIRED,
    HWND_BROADCAST,
    MONITOR_OFF,
    SC_MONITORPOWER,
    WM_SYSCOMMAND,
    WindowsDisplayController,
)
from m4miner.windows.preflight import run_windows_preflight
from m4miner.windows.ryzenadj import RyzenAdjController


class _FixedTelemetry(TelemetryProvider):
    def __init__(self, metrics: HardwareMetrics) -> None:
        self.metrics = metrics

    async def read(self) -> HardwareMetrics:
        return self.metrics


class _FailIfCalledPool(PoolAdapter):
    async def fetch_stats(self, coin: str, address: str) -> PoolStats:
        raise AssertionError("Satellite must NEVER poll pool stats directly")

    async def fetch_payouts(self, coin: str, address: str) -> list[PoolPayout]:
        raise AssertionError("Satellite must NEVER poll pool payouts directly")


class _StubPool(PoolAdapter):
    async def fetch_stats(self, coin: str, address: str) -> PoolStats:
        return PoolStats(
            provider="unmineable",
            coin=coin,
            network="SOL",
            address=address,
            unpaid_balance=0.025,
            payout_threshold=0.05,
            rewarded_24h=0.004,
            rewarded_7d=0.028,
            rewarded_30d=0.12,
        )

    async def fetch_payouts(self, coin: str, address: str) -> list[PoolPayout]:
        return []


def test_cluster_and_windows_config_defaults_and_templates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    defaults = AppSettings()
    assert defaults.cluster.role == "hub"
    assert defaults.cluster.hub_port == 8787
    assert defaults.cluster.satellite_port == 8788
    assert defaults.dashboard.port == 8765
    assert defaults.miner.worker_name == "mac_mini_m4"
    assert MinerConfig(worker_name="mac-mini-m4").worker_name == "mac-mini-m4"
    assert defaults.notifications.windows_enabled is True
    assert defaults.windows.mining_mode == "cpu_only"
    assert defaults.windows.pause_on_battery is True

    aokzoe_cfg = load_settings(Path("config/settings.aokzoe.example.yaml"))
    assert aokzoe_cfg.cluster.role == "satellite"
    assert aokzoe_cfg.miner.worker_name == "aokzoe_a1_pro"
    assert aokzoe_cfg.miner.threads == 8
    assert aokzoe_cfg.thermal.throttled_threads == 4
    assert aokzoe_cfg.windows.stapm_limit_mw == 25000
    assert aokzoe_cfg.windows.pause_on_battery is True

    mac_cfg = load_settings(Path("config/settings.example.yaml"))
    assert mac_cfg.cluster.role == "hub"
    assert mac_cfg.miner.worker_name == "mac_mini_m4"

    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "ROLE=hub",
                "WORKER_NAME=mac_hub_custom",
                "HUB_PORT=8787",
                "SATELLITE_PORT=8788",
                "SATELLITE_NODES=http://192.168.1.50:8788, http://192.168.1.51:8788",
            ]
        ),
        encoding="utf-8",
    )
    empty_yaml = tmp_path / "empty.yaml"
    empty_yaml.write_text("profile:\n  name: env-test\n", encoding="utf-8")
    loaded = load_settings(config_path=empty_yaml, env_file=env_file)
    assert loaded.cluster.role == "hub"
    assert loaded.miner.worker_name == "mac_hub_custom"
    assert loaded.cluster.satellite_nodes == [
        "http://192.168.1.50:8788",
        "http://192.168.1.51:8788",
    ]

    with pytest.raises(ValueError, match="http://"):
        ClusterConfig(satellite_nodes=["192.168.1.50:8788"])


def test_x_node_token_redaction_and_windows_keyring_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    logger = logging.getLogger("m4miner.test.win_redaction")
    logger.handlers.clear()
    logger.propagate = False
    records: list[str] = []

    class _CapHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(self.format(record))

    logger.addHandler(_CapHandler())
    logger.setLevel(logging.INFO)
    install_log_redaction(logger)
    logger.info("Header X-Node-Token: super_secret_node_token_123")
    assert "super_secret_node_token_123" not in records[0]
    assert SecretRedactingFilter.REDACTED in records[0]

    monkeypatch.setattr(sys, "platform", "win32")
    redactor = SecretRedactingFilter()
    mgr = SecretManager(env_file=tmp_path / ".env", redacting_filter=redactor)

    fake_keyring = SimpleNamespace(
        get_password=MagicMock(return_value="win_cred_token_xyz"),
        set_password=MagicMock(),
    )
    monkeypatch.setattr(mgr, "_load_keyring", lambda: fake_keyring)
    assert mgr.get("NODE_TOKEN") == "win_cred_token_xyz"
    assert redactor.redact("tok=win_cred_token_xyz") == f"tok={redactor.REDACTED}"

    mgr.set_windows_credential("NODE_TOKEN", "new_node_secret_val")
    fake_keyring.set_password.assert_called_once()

    # Session 0 / unavailable keyring degrades gracefully to None
    broken_keyring = SimpleNamespace(
        get_password=MagicMock(side_effect=RuntimeError("DPAPI Session 0 unavailable"))
    )
    monkeypatch.setattr(mgr, "_load_keyring", lambda: broken_keyring)
    assert mgr.get_windows_credential("NODE_TOKEN") is None
    monkeypatch.setattr(mgr, "_load_keyring", lambda: None)
    assert mgr.get_windows_credential("NODE_TOKEN") is None


async def test_windows_telemetry_provider_lhm_and_fallback() -> None:
    sensors = [
        {"SensorType": "Temperature", "Name": "Core (Tctl/Tdie)", "Value": 74.5},
        {"SensorType": "Temperature", "Name": "GPU Core", "Value": 62.0},
        {"SensorType": "Power", "Name": "Package", "Value": 24.8},
        {"SensorType": "Power", "Name": "GPU Power", "Value": 8.2},
    ]
    provider = WindowsTelemetryProvider(
        wmi_reader=lambda: sensors,
        power_status_reader=lambda: (True, 98),
        tdp_limit_watts=25.0,
    )
    metrics = await provider.read()
    assert metrics.cpu_temp_c == 74.5
    assert metrics.igpu_temp_c == 62.0
    assert metrics.package_power_watts == 24.8
    assert metrics.ac_connected is True
    assert metrics.battery_pct == 98
    assert metrics.tdp_limit_watts == 25.0
    assert "lhm" in metrics.source

    # Graceful degradation when LHM fails / absent
    degraded = WindowsTelemetryProvider(
        wmi_reader=lambda: (_ for _ in ()).throw(RuntimeError("WMI unavailable")),
        power_status_reader=lambda: (False, 45),
    )
    m2 = await degraded.read()
    assert m2.cpu_temp_c is None
    assert m2.ac_connected is False
    assert m2.battery_pct == 45
    assert "win32-power" in m2.source


async def test_ryzenadj_display_and_windows_preflight() -> None:
    executed: list[list[str]] = []

    async def fake_runner(cmd: list[str]) -> tuple[int, str, str]:
        executed.append(cmd)
        return 0, "ok", ""

    ryzen = RyzenAdjController(
        binary_path="ryzenadj.exe",
        stapm_limit_mw=25000,
        fast_limit_mw=30000,
        slow_limit_mw=28000,
        tctl_temp_c=85,
        throttled_stapm_limit_mw=18000,
        runner=fake_runner,
    )
    assert await ryzen.apply_normal() is True
    assert executed[0] == [
        "ryzenadj.exe",
        "--stapm-limit=25000",
        "--fast-limit=30000",
        "--slow-limit=28000",
        "--tctl-temp=85",
    ]
    assert await ryzen.apply_throttled() is True
    assert "--stapm-limit=18000" in executed[1]

    with pytest.raises(ValueError):
        ryzen.build_command(5000, 30000, 28000, 85)
    with pytest.raises(TypeError):
        ryzen.build_command(True, 30000, 28000, 85)  # type: ignore[arg-type]

    pm_calls: list[tuple[int, int, int, int]] = []
    es_calls: list[int] = []
    disp = WindowsDisplayController(
        post_message_fn=lambda h, m, w, lp: pm_calls.append((h, m, w, lp)) or 1,
        set_execution_state_fn=lambda flags: es_calls.append(flags) or 1,
    )
    assert disp.turn_off_display() is True
    assert pm_calls == [(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, MONITOR_OFF)]
    assert disp.set_prevent_sleep(True) is True
    assert disp.set_prevent_sleep(False) is True
    assert es_calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS]

    cfg = AppSettings(
        cluster=ClusterConfig(role="satellite"),
        windows=WindowsHardwareConfig(require_admin=True),
    )
    pf_non_admin = run_windows_preflight(
        cfg,
        is_admin_fn=lambda: False,
        power_status_fn=lambda: (False, 72),
        huge_pages_fn=lambda: False,
        hvci_fn=lambda: True,
    )
    assert pf_non_admin.passed is False
    assert pf_non_admin.msr_recommended is False
    assert any("IsUserAnAdmin" in e for e in pf_non_admin.errors)
    assert any("HVCI" in w for w in pf_non_admin.warnings)

    pf_ok = run_windows_preflight(
        cfg,
        is_admin_fn=lambda: True,
        power_status_fn=lambda: (True, 100),
        huge_pages_fn=lambda: True,
        hvci_fn=lambda: True,
    )
    assert pf_ok.passed is True
    assert pf_ok.msr_recommended is False  # non-fatal advisory -> --no-msr


@respx.mock
async def test_xmrig_windows_flags_and_srbminer_adapter() -> None:
    miner_cfg = MinerConfig(
        threads=8,
        no_msr=True,
        cpu_affinity="0x5555",
        worker_name="aokzoe_a1_pro",
    )
    pool_cfg = PoolConfig(
        provider="unmineable",
        coin="SOL",
        network="SOL",
        address="7xKp4n2mQwR9tYv8zLp3cVb6nMk2jHg4fDs8aPq1wXyZ",
        referral_code="ref-win",
    )
    xmrig = XMRigAdapter(miner_cfg, pool_cfg, api_token="tok-123")  # noqa: S106
    cmd = xmrig._build_command()
    assert "--no-msr" in cmd
    assert "--cpu-affinity" in cmd
    assert "0x5555" in cmd
    await xmrig.aclose()

    srb = SRBMinerAdapter(
        pool_config=pool_cfg,
        worker_name="aokzoe_a1_pro",
        algorithm="autolykos2",
        pool_url="stratum+ssl://autolykos.unmineable.com:4444",
        api_port=21550,
    )
    srb_cmd = srb._build_command()
    assert "--disable-cpu" in srb_cmd
    assert "--algorithm" in srb_cmd and "autolykos2" in srb_cmd
    assert "--api-port" in srb_cmd and "21550" in srb_cmd
    assert "SOL:7xKp4n2mQwR9tYv8zLp3cVb6nMk2jHg4fDs8aPq1wXyZ.aokzoe_a1_pro#ref-win" in srb_cmd

    fake_proc = MagicMock()
    fake_proc.returncode = None
    fake_proc.pid = 777
    srb._process = fake_proc
    respx.get("http://127.0.0.1:21550/").mock(
        return_value=httpx.Response(
            200,
            json={
                "mining_time": 95,
                "algorithms": [
                    {
                        "name": "autolykos2",
                        "hashrate": {"gpu": {"total": 29_500_000.0}},
                        "shares": {"accepted": 12, "rejected": 1},
                    }
                ],
            },
        )
    )
    st = await srb.get_status()
    assert st.running is True
    assert st.hashrate_hs == 29_500_000.0
    assert st.accepted_shares == 12
    assert st.rejected_shares == 1
    srb._process = None
    await srb.aclose()


def test_satellite_fastapi_auth_and_security() -> None:
    app = create_satellite_app(
        telemetry_provider=lambda: {
            "worker_name": "aokzoe_a1_pro",
            "platform": "win32",
            "role": "satellite",
            "status": "healthy",
            "cpu_temp_c": 72.0,
            "ac_connected": True,
            "battery_pct": 100,
            "cpu_hashrate_hs": 4100.0,
            "igpu_hashrate_hs": 0.0,
            "combined_hashrate_hs": 4100.0,
            "threads": 8,
            "recorded_at": 1000.0,
        },
        node_token="sat-secret-token-123456",  # noqa: S106
        app_env="production",
    )
    client = TestClient(app)

    assert client.get("/docs").status_code == 404
    assert client.get("/health/live").status_code == 200
    assert client.get("/telemetry").status_code == 401
    assert client.get("/telemetry", headers={"X-Node-Token": "wrong"}).status_code == 401

    ok = client.get("/telemetry", headers={"X-Node-Token": "sat-secret-token-123456"})
    assert ok.status_code == 200
    body = ok.json()
    assert body["worker_name"] == "aokzoe_a1_pro"
    assert body["cpu_hashrate_hs"] == 4100.0
    assert ok.headers["X-Content-Type-Options"] == "nosniff"


@respx.mock
async def test_satellite_poller_online_and_offline_fallback() -> None:
    url = "http://192.168.1.77:8788"
    respx.get(f"{url}/telemetry").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "worker_name": "aokzoe_a1_pro",
                    "platform": "win32",
                    "role": "satellite",
                    "status": "healthy",
                    "cpu_temp_c": 73.0,
                    "cpu_hashrate_hs": 3950.0,
                    "combined_hashrate_hs": 3950.0,
                    "threads": 8,
                    "recorded_at": 12345.0,
                },
            ),
            httpx.ConnectTimeout("timed out"),
        ]
    )

    poller = SatellitePoller([url], node_token="sat-tok", timeout_seconds=1.0)  # noqa: S106
    try:
        states1 = await poller.poll_all()
        assert len(states1) == 1
        assert states1[0].online is True
        assert states1[0].worker_name == "aokzoe_a1_pro"
        assert states1[0].last_seen_at == 12345.0

        # Offline fallback preserves worker_name and last_seen_at
        states2 = await poller.poll_all()
        assert states2[0].online is False
        assert states2[0].status == "offline"
        assert states2[0].worker_name == "aokzoe_a1_pro"
        assert states2[0].last_seen_at == 12345.0
    finally:
        await poller.aclose()


def test_ledger_idempotent_migration_and_latest_by_worker(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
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
        INSERT INTO telemetry_samples (
            recorded_at, hashrate_hs, threads, thermal_state
        ) VALUES (100.0, 3900.0, 6, 'NORMAL');
        """
    )
    conn.commit()
    conn.close()

    ledger = Ledger(db_path)
    # Second init is idempotent
    ledger2 = Ledger(db_path)
    ledger2.record_telemetry(
        hashrate_hs=4100.0,
        threads=8,
        cpu_temp_c=74.0,
        gpu_temp_c=61.0,
        package_power_watts=25.0,
        thermal_state="NORMAL",
        worker_name="aokzoe_a1_pro",
        device_role="satellite",
        igpu_hashrate_hs=28_000_000.0,
        tdp_watts=25.0,
        ac_connected=True,
        battery_pct=99,
        mining_mode="dual_hybrid",
        recorded_at=200.0,
    )
    latest = ledger.get_latest_by_worker()
    by_worker = {row["worker_name"]: row for row in latest}
    assert "mac-mini-m4" in by_worker
    assert "aokzoe_a1_pro" in by_worker
    assert by_worker["aokzoe_a1_pro"]["igpu_hashrate_hs"] == 28_000_000.0
    assert by_worker["aokzoe_a1_pro"]["ac_connected"] == 1


def test_thermal_controller_battery_pause_and_ac_recovery() -> None:
    cfg = ThermalConfig(
        max_temp_c=88.0,
        critical_temp_c=93.0,
        resume_temp_c=75.0,
        throttled_threads=4,
    )
    ctrl = ThermalController(cfg, normal_threads=8, pause_on_battery=True)

    d_ac = ctrl.evaluate(HardwareMetrics(cpu_temp_c=70.0, ac_connected=True), now=1.0)
    assert d_ac.state == ThermalState.NORMAL
    assert d_ac.should_pause is False

    d_bat = ctrl.evaluate(
        HardwareMetrics(cpu_temp_c=70.0, ac_connected=False, battery_pct=85), now=2.0
    )
    assert d_bat.state == ThermalState.PAUSED_BATTERY
    assert d_bat.should_pause is True

    d_resumed = ctrl.evaluate(
        HardwareMetrics(cpu_temp_c=72.0, ac_connected=True, battery_pct=86), now=3.0
    )
    assert d_resumed.state == ThermalState.NORMAL
    assert d_resumed.should_pause is False
    assert d_resumed.target_threads == 8


async def test_orchestrator_satellite_isolation_and_hub_cluster(tmp_path: Path) -> None:
    sat_settings = AppSettings(
        cluster=ClusterConfig(role="satellite"),
        miner=MinerConfig(threads=8, worker_name="aokzoe_a1_pro"),
        thermal=ThermalConfig(
            max_temp_c=88.0, critical_temp_c=93.0, resume_temp_c=75.0, throttled_threads=4
        ),
        windows=WindowsHardwareConfig(mining_mode="dual_hybrid", pause_on_battery=True),
        exchange=ExchangeConfig(enabled=True, destination="binance"),
    )
    cpu = SimulatedMinerAdapter(threads=8)
    igpu = SimulatedIGPUMinerAdapter()
    sat_orch = Orchestrator(
        settings=sat_settings,
        miner=cpu,
        igpu_miner=igpu,
        telemetry=_FixedTelemetry(
            HardwareMetrics(
                cpu_temp_c=71.0,
                igpu_temp_c=63.0,
                package_power_watts=26.0,
                ac_connected=True,
                battery_pct=100,
                tdp_limit_watts=25.0,
            )
        ),
        pool=_FailIfCalledPool(),
        ledger=Ledger(tmp_path / "sat.db"),
        binance=MagicMock(),
    )
    await sat_orch.preflight()  # must NOT call binance
    await sat_orch.step(now_monotonic=10.0)
    payload = sat_orch.get_node_telemetry_payload()
    assert payload.worker_name == "aokzoe_a1_pro"
    assert payload.cpu_hashrate_hs > 0
    assert payload.igpu_hashrate_hs == 28_000_000.0

    # Hub orchestrator + /api/cluster
    hub_settings = AppSettings(
        cluster=ClusterConfig(role="hub", satellite_nodes=["http://192.168.1.77:8788"]),
        miner=MinerConfig(threads=6, worker_name="mac_mini_m4"),
        exchange=ExchangeConfig(enabled=False),
    )
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json=payload.model_dump())
    )
    async with httpx.AsyncClient(transport=transport) as client:
        poller = SatellitePoller(
            ["http://192.168.1.77:8788"],
            node_token="tok",  # noqa: S106
            http_client=client,
        )
        hub_orch = Orchestrator(
            settings=hub_settings,
            miner=SimulatedMinerAdapter(threads=6),
            telemetry=_FixedTelemetry(HardwareMetrics(cpu_temp_c=64.0, package_power_watts=20.0)),
            pool=_StubPool(),
            ledger=Ledger(tmp_path / "hub.db"),
            satellite_poller=poller,
        )
        await hub_orch.step(now_monotonic=20.0)

    app = create_app(
        ledger=hub_orch.ledger,
        orchestrator=hub_orch,
        control_plane_token="ctrl-tok-123456",  # noqa: S106
    )
    test_client = TestClient(app)
    res = test_client.get("/api/cluster")
    assert res.status_code == 200
    cluster = res.json()
    assert len(cluster["nodes"]) == 2
    names = {n["worker_name"] for n in cluster["nodes"]}
    assert names == {"mac_mini_m4", "aokzoe_a1_pro"}
    assert cluster["financial"]["estimated_daily_coin"] == 0.004
    assert cluster["financial"]["estimated_monthly_coin"] == pytest.approx(0.12)
    assert "Cluster Hub" in test_client.get("/").text
    assert "updateClusterPanel" in test_client.get("/static/dashboard.js").text


async def test_windows_toast_notifier() -> None:
    notifier = WindowsToastNotifier()
    # Safe no-op on macOS/Linux
    await notifier.send("Test", "Body", severity="info")


def test_cli_windows_commands() -> None:
    runner = CliRunner()
    pf_res = runner.invoke(
        cli_app,
        ["preflight-windows", "--config", "config/settings.aokzoe.example.yaml", "--json"],
    )
    payload = json.loads(pf_res.stdout)
    assert payload["passed"] is (pf_res.exit_code == 0)
    if sys.platform != "win32":
        assert pf_res.exit_code == 1
        assert payload["is_admin"] is False
    else:
        assert isinstance(payload["is_admin"], bool)

    bench_res = runner.invoke(
        cli_app,
        ["benchmark-7840u", "--threads", "4,8", "--tdp-watts", "25", "--dry-run", "--json"],
    )
    assert bench_res.exit_code == 0
    assert '"tdp_watts": 25' in bench_res.stdout
