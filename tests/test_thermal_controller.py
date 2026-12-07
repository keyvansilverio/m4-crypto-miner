"""Tests for thermal hysteresis, power/pmset throttling, null M4 sensors, and schedules."""

from __future__ import annotations

from datetime import datetime

from m4miner.adapters.telemetry.macos import (
    CompositeTelemetryProvider,
    HardwareMetrics,
    MacmonTelemetryProvider,
    PmsetThermalProvider,
    parse_macmon_sample,
    parse_pmset_therm,
)
from m4miner.config import ScheduleConfig, ScheduleWindow, ThermalConfig
from m4miner.core.thermal import Scheduler, ThermalController, ThermalState


def test_parse_macmon_null_m4_sensors_fallback() -> None:
    # Some M4 firmware/rootless environments return null temperature sensors
    sample = {
        "temp": {"cpu_temp_avg": None, "gpu_temp_avg": 0.0},
        "cpu_power": 14.5,
        "gpu_power": 2.5,
        "all_power": None,
    }
    metrics = parse_macmon_sample(sample)
    assert metrics.cpu_temp_c is None
    assert metrics.gpu_temp_c is None
    assert metrics.soc_temp_c is None
    assert metrics.cpu_power_watts == 14.5
    assert metrics.package_power_watts == 17.0
    assert metrics.source == "macmon"


def test_parse_pmset_therm_throttling_and_normal() -> None:
    throttled_out = "Note: No thermal warning level has been recorded\nCPU_Speed_Limit = 75\n"
    limit, is_throttled = parse_pmset_therm(throttled_out)
    assert limit == 75
    assert is_throttled is True

    ok_out = "No thermal warning level has been recorded\n"
    limit_ok, is_throttled_ok = parse_pmset_therm(ok_out)
    assert limit_ok == 100
    assert is_throttled_ok is False


async def test_composite_telemetry_handles_unavailable_macmon() -> None:
    class _UnavailableMacmon(MacmonTelemetryProvider):
        async def read(self) -> HardwareMetrics:
            return HardwareMetrics(source="macmon-unavailable")

    class _ThrottledPmset(PmsetThermalProvider):
        async def read(self) -> HardwareMetrics:
            return HardwareMetrics(
                cpu_speed_limit_pct=80,
                thermal_throttling=True,
                source="pmset",
            )

    provider = CompositeTelemetryProvider(
        macmon=_UnavailableMacmon(),
        pmset=_ThrottledPmset(),
    )
    metrics = await provider.read()
    assert metrics.soc_temp_c is None
    assert metrics.cpu_speed_limit_pct == 80
    assert metrics.thermal_throttling is True
    assert "pmset" in metrics.source


def test_thermal_controller_temp_power_pmset_and_hysteresis() -> None:
    cfg = ThermalConfig(
        max_temp_c=82.0,
        critical_temp_c=90.0,
        resume_temp_c=72.0,
        max_power_watts=35.0,
        throttled_threads=2,
        cooldown_seconds=60.0,
    )
    ctrl = ThermalController(cfg, normal_threads=4)

    # Normal operation
    d1 = ctrl.evaluate(HardwareMetrics(cpu_temp_c=65.0, package_power_watts=20.0), now=0.0)
    assert d1.state == ThermalState.NORMAL
    assert d1.target_threads == 4
    assert d1.should_pause is False

    # High power with null temp sensors still triggers throttling
    d2 = ctrl.evaluate(HardwareMetrics(cpu_temp_c=None, package_power_watts=36.0), now=5.0)
    assert d2.state == ThermalState.THROTTLED
    assert d2.target_threads == 2

    # Hysteresis: dropping slightly below max_power_watts (34W >= 31.5W) keeps THROTTLED
    d3 = ctrl.evaluate(HardwareMetrics(cpu_temp_c=None, package_power_watts=34.0), now=10.0)
    assert d3.state == ThermalState.THROTTLED

    # Dropping below 90% of max_power_watts returns to NORMAL
    d4 = ctrl.evaluate(HardwareMetrics(cpu_temp_c=None, package_power_watts=28.0), now=15.0)
    assert d4.state == ThermalState.NORMAL
    assert d4.target_threads == 4

    # pmset throttling forces THROTTLED even with null macmon sensors
    d5 = ctrl.evaluate(
        HardwareMetrics(cpu_temp_c=None, package_power_watts=None, thermal_throttling=True),
        now=20.0,
    )
    assert d5.state == ThermalState.THROTTLED
    assert d5.target_threads == 2

    # Clear pmset flag -> returns to NORMAL
    d6 = ctrl.evaluate(
        HardwareMetrics(cpu_temp_c=70.0, package_power_watts=20.0, thermal_throttling=False),
        now=25.0,
    )
    assert d6.state == ThermalState.NORMAL

    # Hysteresis band on temperature (83 -> 78 stays throttled -> 72 normal)
    d7 = ctrl.evaluate(HardwareMetrics(cpu_temp_c=83.0, package_power_watts=22.0), now=30.0)
    assert d7.state == ThermalState.THROTTLED
    d8 = ctrl.evaluate(HardwareMetrics(cpu_temp_c=78.0, package_power_watts=22.0), now=35.0)
    assert d8.state == ThermalState.THROTTLED
    d9 = ctrl.evaluate(HardwareMetrics(cpu_temp_c=72.0, package_power_watts=22.0), now=40.0)
    assert d9.state == ThermalState.NORMAL


def test_thermal_controller_critical_pause_and_cooldown_recovery() -> None:
    cfg = ThermalConfig(
        max_temp_c=82.0,
        critical_temp_c=90.0,
        resume_temp_c=72.0,
        max_power_watts=35.0,
        throttled_threads=2,
        cooldown_seconds=60.0,
    )
    ctrl = ThermalController(cfg, normal_threads=4)

    p1 = ctrl.evaluate(HardwareMetrics(cpu_temp_c=91.5, package_power_watts=38.0), now=100.0)
    assert p1.state == ThermalState.PAUSED
    assert p1.should_pause is True

    # Cooled down, but cooldown_seconds not elapsed yet -> remain PAUSED
    p2 = ctrl.evaluate(HardwareMetrics(cpu_temp_c=68.0, package_power_watts=10.0), now=130.0)
    assert p2.state == ThermalState.PAUSED
    assert p2.should_pause is True

    # After 60s at <= 72C -> enters COOLDOWN at throttled threads
    p3 = ctrl.evaluate(HardwareMetrics(cpu_temp_c=68.0, package_power_watts=10.0), now=161.0)
    assert p3.state == ThermalState.COOLDOWN
    assert p3.should_pause is False
    assert p3.target_threads == 2

    # Still in COOLDOWN before 60s window expires
    p4 = ctrl.evaluate(HardwareMetrics(cpu_temp_c=70.0, package_power_watts=15.0), now=190.0)
    assert p4.state == ThermalState.COOLDOWN

    # After cooldown window completes -> restored to NORMAL (4 threads)
    p5 = ctrl.evaluate(HardwareMetrics(cpu_temp_c=70.0, package_power_watts=15.0), now=222.0)
    assert p5.state == ThermalState.NORMAL
    assert p5.target_threads == 4


def test_scheduler_windows_and_system_load() -> None:
    sched = Scheduler(
        ScheduleConfig(
            enabled=True,
            windows=[ScheduleWindow(start="22:00", end="06:00")],
            pause_on_high_system_load=True,
            max_system_load_1m=6.0,
        )
    )

    assert sched.in_allowed_window(datetime(2026, 1, 1, 23, 30)) is True
    assert sched.in_allowed_window(datetime(2026, 1, 2, 2, 15)) is True
    assert sched.in_allowed_window(datetime(2026, 1, 2, 14, 0)) is False

    ok, _ = sched.should_mine(now=datetime(2026, 1, 2, 1, 0), load_avg_1m=2.5)
    assert ok is True

    high_load_ok, reason = sched.should_mine(
        now=datetime(2026, 1, 2, 1, 0), load_avg_1m=7.2
    )
    assert high_load_ok is False
    assert "load" in reason.lower()
