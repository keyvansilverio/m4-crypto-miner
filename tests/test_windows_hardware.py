"""Comprehensive mocked hardware tests for Windows 11 / AOKZOE A1 Pro components."""

from __future__ import annotations

import ctypes
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import respx

from m4miner.adapters.miner.srbminer import (
    SimulatedIGPUMinerAdapter,
    SRBMinerAdapter,
    _extract_srbminer_metrics,
)
from m4miner.adapters.miner.xmrig import SimulatedMinerAdapter
from m4miner.adapters.pool.base import PoolAdapter, PoolPayout, PoolStats
from m4miner.adapters.telemetry.base import HardwareMetrics, TelemetryProvider
from m4miner.adapters.telemetry.windows import (
    WindowsTelemetryProvider,
    parse_lhm_sensors,
    read_windows_power_status,
)
from m4miner.config import (
    AppSettings,
    ClusterConfig,
    ExchangeConfig,
    MinerConfig,
    PoolConfig,
    ThermalConfig,
    WindowsHardwareConfig,
)
from m4miner.core.ledger import Ledger
from m4miner.core.orchestrator import Orchestrator
from m4miner.core.thermal import ThermalState
from m4miner.observability.notifiers import WindowsToastNotifier
from m4miner.security.secrets import SecretManager, SecretRedactingFilter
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


class _SeqTelemetry(TelemetryProvider):
    def __init__(self, items: list[HardwareMetrics]) -> None:
        self._items = list(items)
        self._idx = 0

    async def read(self) -> HardwareMetrics:
        item = self._items[min(self._idx, len(self._items) - 1)]
        self._idx += 1
        return item


class _NoopPool(PoolAdapter):
    async def fetch_stats(self, coin: str, address: str) -> PoolStats:
        return PoolStats(provider="unmineable", coin=coin, network="SOL", address=address)

    async def fetch_payouts(self, coin: str, address: str) -> list[PoolPayout]:
        return []


def test_parse_lhm_sensors_and_wmi_namespaces(monkeypatch: pytest.MonkeyPatch) -> None:
    sensors = [
        SimpleNamespace(SensorType="Temperature", Name="CPU Package", Value=69.0),
        SimpleNamespace(SensorType="Temperature", Name="Core (Tctl/Tdie)", Value=77.4),
        SimpleNamespace(SensorType="Temperature", Name="GPU Core", Value=61.5),
        SimpleNamespace(SensorType="Temperature", Name="GPU Hot Spot", Value=65.2),
        SimpleNamespace(SensorType="Temperature", Name="Battery", Value=34.0),
        SimpleNamespace(SensorType="Power", Name="CPU Cores", Value=18.5),
        SimpleNamespace(SensorType="Power", Name="GPU Power", Value=6.5),
    ]
    parsed = parse_lhm_sensors(sensors)
    assert parsed["cpu_temp_c"] == 77.4
    assert parsed["igpu_temp_c"] == 65.2
    assert parsed["battery_temp_c"] == 34.0
    assert parsed["cpu_power_watts"] == 18.5
    assert parsed["gpu_power_watts"] == 6.5
    assert parsed["package_power_watts"] == pytest.approx(25.0)

    # Verify WMI query against root\LibreHardwareMonitor when running on win32
    seen_namespaces: list[str] = []

    class _FakeWmiClient:
        def Sensor(self) -> list[object]:  # noqa: N802
            return [
                SimpleNamespace(SensorType="Temperature", Name="Core (Tctl/Tdie)", Value=96.0),
                SimpleNamespace(SensorType="Power", Name="Package PPT", Value=28.0),
            ]

    def _fake_wmi(*, namespace: str) -> _FakeWmiClient:
        seen_namespaces.append(namespace)
        return _FakeWmiClient()

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "wmi", SimpleNamespace(WMI=_fake_wmi))

    provider = WindowsTelemetryProvider(
        power_status_reader=lambda: (True, 100),
        tdp_limit_watts=25.0,
        thermal_throttle_temp_c=95.0,
    )
    metrics = provider._read_sync()
    assert seen_namespaces == [r"root\LibreHardwareMonitor"]
    assert metrics.cpu_temp_c == 96.0
    assert metrics.package_power_watts == 28.0
    assert metrics.thermal_throttling is True
    assert "lhm" in metrics.source


def test_win32_get_system_power_status_and_psutil_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fake_get_power_status(ptr: object) -> int:
        # ctypes.byref(status) wraps _obj
        obj = getattr(ptr, "_obj", ptr)
        obj.ACLineStatus = 0
        obj.BatteryLifePercent = 58
        return 1

    fake_windll = SimpleNamespace(
        kernel32=SimpleNamespace(GetSystemPowerStatus=_fake_get_power_status)
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", fake_windll, raising=False)

    ac, pct = read_windows_power_status()
    assert ac is False
    assert pct == 58

    # AC connected case
    def _fake_ac_power(ptr: object) -> int:
        obj = getattr(ptr, "_obj", ptr)
        obj.ACLineStatus = 1
        obj.BatteryLifePercent = 100
        return 1

    fake_windll.kernel32.GetSystemPowerStatus = _fake_ac_power
    assert read_windows_power_status() == (True, 100)

    # Failure falls back to psutil.sensors_battery
    fake_windll.kernel32.GetSystemPowerStatus = MagicMock(side_effect=OSError("win32 error"))
    fake_psutil = SimpleNamespace(
        sensors_battery=lambda: SimpleNamespace(power_plugged=False, percent=37.6)
    )
    monkeypatch.setitem(sys.modules, "psutil", fake_psutil)
    assert read_windows_power_status() == (False, 38)


async def test_orchestrator_battery_drop_triggers_paused_battery_and_recovers(
    tmp_path: Path,
) -> None:
    settings = AppSettings(
        cluster=ClusterConfig(role="satellite"),
        miner=MinerConfig(threads=8, worker_name="aokzoe_a1_pro"),
        thermal=ThermalConfig(
            max_temp_c=88.0, critical_temp_c=93.0, resume_temp_c=75.0, throttled_threads=4
        ),
        windows=WindowsHardwareConfig(mining_mode="dual_hybrid", pause_on_battery=True),
        exchange=ExchangeConfig(enabled=False),
    )
    cpu = SimulatedMinerAdapter(threads=8)
    igpu = SimulatedIGPUMinerAdapter()
    telem = _SeqTelemetry(
        [
            HardwareMetrics(cpu_temp_c=70.0, ac_connected=True, battery_pct=99),
            HardwareMetrics(cpu_temp_c=70.0, ac_connected=False, battery_pct=94),
            HardwareMetrics(cpu_temp_c=68.0, ac_connected=True, battery_pct=95),
        ]
    )
    orch = Orchestrator(
        settings=settings,
        miner=cpu,
        igpu_miner=igpu,
        telemetry=telem,
        pool=_NoopPool(),
        ledger=Ledger(tmp_path / "battery.db"),
    )

    await orch.step(now_monotonic=1.0)
    assert orch.state.thermal_state == ThermalState.NORMAL.value
    assert (await cpu.get_status()).paused is False
    assert (await igpu.get_status()).paused is False

    # AC unplugged -> PAUSED_BATTERY pauses both CPU and iGPU miners
    await orch.step(now_monotonic=2.0)
    assert orch.state.thermal_state == ThermalState.PAUSED_BATTERY.value
    assert (await cpu.get_status()).paused is True
    assert (await igpu.get_status()).paused is True

    # AC reconnected -> resumes automatically
    await orch.step(now_monotonic=3.0)
    assert orch.state.thermal_state == ThermalState.NORMAL.value
    assert (await cpu.get_status()).paused is False
    assert (await igpu.get_status()).paused is False


async def test_ryzenadj_controller_bounds_and_error_handling() -> None:
    calls: list[list[str]] = []

    async def ok_runner(cmd: list[str]) -> tuple[int, str, str]:
        calls.append(cmd)
        return 0, "done", ""

    ctrl = RyzenAdjController(
        binary_path=r"C:\CryptoMiner\bin\ryzenadj.exe",
        stapm_limit_mw=25000,
        fast_limit_mw=30000,
        slow_limit_mw=28000,
        tctl_temp_c=85,
        throttled_stapm_limit_mw=18000,
        runner=ok_runner,
    )
    assert await ctrl.apply_normal() is True
    assert calls[0] == [
        r"C:\CryptoMiner\bin\ryzenadj.exe",
        "--stapm-limit=25000",
        "--fast-limit=30000",
        "--slow-limit=28000",
        "--tctl-temp=85",
    ]
    assert await ctrl.apply_throttled() is True
    assert calls[1] == [
        r"C:\CryptoMiner\bin\ryzenadj.exe",
        "--stapm-limit=18000",
        "--fast-limit=22000",
        "--slow-limit=20000",
        "--tctl-temp=80",
    ]

    for bad_args in (
        (7999, 30000, 28000, 85),
        (54001, 30000, 28000, 85),
        (25000, 30000, 28000, 59),
        (25000, 30000, 28000, 101),
    ):
        with pytest.raises(ValueError):
            ctrl.build_command(*bad_args)

    with pytest.raises(TypeError):
        ctrl.build_command(25000, 30000, 28000, False)  # type: ignore[arg-type]

    async def fail_rc_runner(cmd: list[str]) -> tuple[int, str, str]:
        return 1, "", "WinRing0 blocked"

    async def missing_runner(cmd: list[str]) -> tuple[int, str, str]:
        raise FileNotFoundError("ryzenadj.exe not found")

    assert await RyzenAdjController(runner=fail_rc_runner).apply_normal() is False
    assert await RyzenAdjController(runner=missing_runner).apply_normal() is False


def test_windows_display_controller_win32_apis(monkeypatch: pytest.MonkeyPatch) -> None:
    post_mock = MagicMock(return_value=1)
    exec_mock = MagicMock(return_value=1)
    fake_windll = SimpleNamespace(
        user32=SimpleNamespace(PostMessageW=post_mock),
        kernel32=SimpleNamespace(SetThreadExecutionState=exec_mock),
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", fake_windll, raising=False)

    disp = WindowsDisplayController()
    assert disp.turn_off_display() is True
    post_mock.assert_called_once_with(
        HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, MONITOR_OFF
    )
    assert disp.set_prevent_sleep(True) is True
    exec_mock.assert_called_with(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    assert disp.set_prevent_sleep(False) is True
    exec_mock.assert_called_with(ES_CONTINUOUS)

    # Exception resilience returns False
    broken = WindowsDisplayController(
        post_message_fn=MagicMock(side_effect=RuntimeError("denied")),
        set_execution_state_fn=MagicMock(side_effect=RuntimeError("denied")),
    )
    assert broken.turn_off_display() is False
    assert broken.set_prevent_sleep(True) is False


def test_windows_preflight_hvci_huge_pages_ac_and_delisted_coin() -> None:
    cfg = AppSettings(
        cluster=ClusterConfig(role="satellite"),
        windows=WindowsHardwareConfig(
            require_admin=True, enable_huge_pages=True, enable_msr_mod=True
        ),
        pool=PoolConfig(
            provider="unmineable",
            coin="SOL",
            network="SOL",
            address="7xKp4n2mQwR9tYv8zLp3cVb6nMk2jHg4fDs8aPq1wXyZ",
        ),
    )

    # Admin OK, AC disconnected with require_ac=True -> fail
    res_bat = run_windows_preflight(
        cfg,
        is_admin_fn=lambda: True,
        power_status_fn=lambda: (False, 40),
        huge_pages_fn=lambda: False,
        hvci_fn=lambda: True,
        require_ac=True,
    )
    assert res_bat.passed is False
    assert any("battery" in err.lower() for err in res_bat.errors)
    assert any("SeLockMemoryPrivilege" in w for w in res_bat.warnings)
    assert res_bat.msr_recommended is False

    # HVCI disabled, Admin OK, AC OK, Huge Pages OK -> MSR recommended
    res_ok = run_windows_preflight(
        cfg,
        is_admin_fn=lambda: True,
        power_status_fn=lambda: (True, 100),
        huge_pages_fn=lambda: True,
        hvci_fn=lambda: False,
        require_ac=True,
    )
    assert res_ok.passed is True
    assert res_ok.msr_recommended is True
    assert res_ok.errors == []
    assert res_ok.warnings == []

    # Delisted XMR blocked on Satellite even if exchange.destination='self_custody'
    xmr_addr = (
        "44AFFq5kSiGBoZ4NMDwYtN18obc8AemS33DBLWs3H7otXft3XjrpDtQGv7SqSsa"
        "BYBb98uNbr2VBBEt7f2wfn3RVGQBEP3A"
    )
    xmr_cfg = AppSettings(
        cluster=ClusterConfig(role="satellite"),
        exchange=ExchangeConfig(enabled=False, destination="self_custody"),
        pool=PoolConfig(
            provider="moneroocean",
            coin="XMR",
            network="XMR",
            address=xmr_addr,
        ),
    )
    res_xmr = run_windows_preflight(
        xmr_cfg,
        is_admin_fn=lambda: True,
        power_status_fn=lambda: (True, 100),
        huge_pages_fn=lambda: True,
        hvci_fn=lambda: False,
    )
    assert res_xmr.passed is False
    assert any("delisted" in e.lower() for e in res_xmr.errors)


@respx.mock
async def test_srbminer_adapter_flags_api_parsing_and_lifecycle() -> None:
    pool_cfg = PoolConfig(
        provider="unmineable",
        coin="SOL",
        network="SOL",
        address="7xKp4n2mQwR9tYv8zLp3cVb6nMk2jHg4fDs8aPq1wXyZ",
        referral_code="igpu-ref",
        tls=True,
    )
    with pytest.raises(ValueError, match="loopback"):
        SRBMinerAdapter(pool_cfg, api_host="0.0.0.0")  # noqa: S104

    adapter = SRBMinerAdapter(
        pool_cfg,
        binary_path="SRBMiner-MULTI.exe",
        worker_name="aokzoe_a1_pro",
        algorithm="autolykos2",
        pool_url="stratum+ssl://autolykos.unmineable.com:4444",
        api_port=21550,
        extra_args=["--gpu-intensity", "20"],
    )
    cmd = adapter._build_command()
    assert cmd[0] == "SRBMiner-MULTI.exe"
    assert "--algorithm" in cmd and "autolykos2" in cmd
    assert "--disable-cpu" in cmd
    assert "--api-enable" in cmd
    assert "--api-port" in cmd and "21550" in cmd
    assert "--tls" in cmd and "true" in cmd
    assert "--gpu-intensity" in cmd

    # Flat schema helper test
    assert _extract_srbminer_metrics(
        {"hashrate_total": 18_000_000.0, "shares": {"accepted": 4, "rejected": 1}, "uptime": 30},
        "kawpow",
    ) == (18_000_000.0, 4, 1, 30.0, "kawpow")

    proc = MagicMock()
    proc.returncode = None
    proc.pid = 888
    proc.terminate = MagicMock()
    proc.wait = AsyncMock(return_value=0)
    adapter._process = proc

    respx.get("http://127.0.0.1:21550/").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "mining_time": 120,
                    "algorithms": [
                        {
                            "name": "autolykos2",
                            "hashrate": {"gpu": {"total": 27_400_000.0}},
                            "shares": {"accepted": 20, "rejected": 2},
                        }
                    ],
                },
            ),
            httpx.ConnectError("connection refused"),
        ]
    )
    st1 = await adapter.get_status()
    assert st1.running is True
    assert st1.hashrate_hs == 27_400_000.0
    assert st1.accepted_shares == 20
    assert st1.rejected_shares == 2

    # HTTP unavailability does not crash get_status()
    st2 = await adapter.get_status()
    assert st2.running is True
    assert st2.hashrate_hs == 0.0

    await adapter.pause()
    assert adapter._paused is True
    proc.terminate.assert_called_once()
    await adapter.aclose()


async def test_windows_toast_notifier_win32_exec_and_error_handling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notifier = WindowsToastNotifier()
    fake_proc = MagicMock()
    fake_proc.returncode = 0
    fake_proc.communicate = AsyncMock(return_value=(b"", b""))
    exec_mock = AsyncMock(return_value=fake_proc)

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr("asyncio.create_subprocess_exec", exec_mock)

    await notifier.send("Thermal Guard", "Tctl reached 88 C", severity="warning")
    exec_mock.assert_awaited_once()
    args, kwargs = exec_mock.call_args
    assert args[0] == "powershell.exe"
    assert kwargs["env"]["M4_TOAST_TITLE"] == "[WARNING] Thermal Guard"
    assert kwargs["env"]["M4_TOAST_MSG"] == "Tctl reached 88 C"
    assert kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    # Subprocess missing fails silently
    monkeypatch.setattr(
        "asyncio.create_subprocess_exec",
        AsyncMock(side_effect=FileNotFoundError("powershell.exe missing")),
    )
    await notifier.send("Alert", "Safe no-op on error", severity="critical")


def test_windows_keyring_priority_and_session0_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("NODE_TOKEN=dotenv_fallback_token_999\n", encoding="utf-8")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("NODE_TOKEN", raising=False)
    redactor = SecretRedactingFilter()
    mgr = SecretManager(env_file=env_file, redacting_filter=redactor)

    # 1. Credential Manager wins over .env
    kr_ok = SimpleNamespace(
        get_password=MagicMock(return_value="cred_mgr_secret_abc"),
        set_password=MagicMock(),
    )
    monkeypatch.setattr(mgr, "_load_keyring", lambda: kr_ok)
    assert mgr.get("NODE_TOKEN") == "cred_mgr_secret_abc"
    assert redactor.redact("hdr=cred_mgr_secret_abc") == f"hdr={redactor.REDACTED}"

    # 2. Session 0 / DPAPI failure falls back cleanly to .env
    kr_session0 = SimpleNamespace(
        get_password=MagicMock(side_effect=RuntimeError("DPAPI Session 0 unavailable"))
    )
    monkeypatch.setattr(mgr, "_load_keyring", lambda: kr_session0)
    assert mgr.get("NODE_TOKEN") == "dotenv_fallback_token_999"

    # 3. Missing keyring raises explicit RuntimeError on set_windows_credential
    monkeypatch.setattr(mgr, "_load_keyring", lambda: None)
    with pytest.raises(RuntimeError, match="keyring"):
        mgr.set_windows_credential("NODE_TOKEN", "val_12345")
