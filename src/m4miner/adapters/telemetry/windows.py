"""Windows 11 / AMD Ryzen 7 7840U telemetry provider (LibreHardwareMonitor WMI + AC/Battery)."""

from __future__ import annotations

import asyncio
import ctypes
import importlib
import logging
import sys
import time
from collections.abc import Callable
from typing import Any

from m4miner.adapters.telemetry.base import HardwareMetrics, TelemetryProvider

logger = logging.getLogger(__name__)


class _SystemPowerStatus(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_uint32),
        ("BatteryFullLifeTime", ctypes.c_uint32),
    ]


def _opt_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed <= 0.0 or parsed != parsed:
        return None
    return parsed


def _sensor_field(sensor: Any, key: str) -> Any:
    if isinstance(sensor, dict):
        return sensor.get(key)
    return getattr(sensor, key, None)


def parse_lhm_sensors(sensors: list[Any]) -> dict[str, float | None]:
    """Extract normalized temperatures and powers from LibreHardwareMonitor Sensor rows."""
    cpu_temp: float | None = None
    igpu_temp: float | None = None
    pkg_power: float | None = None
    cpu_power: float | None = None
    gpu_power: float | None = None
    battery_temp: float | None = None

    for sensor in sensors:
        s_type = str(_sensor_field(sensor, "SensorType") or "").strip().lower()
        name = str(_sensor_field(sensor, "Name") or "").strip().lower()
        val = _opt_float(_sensor_field(sensor, "Value"))
        if val is None:
            continue

        if s_type == "temperature":
            if "tctl/tdie" in name or "core (tctl/tdie)" in name:
                cpu_temp = val
            elif cpu_temp is None and ("cpu package" in name or name == "cpu"):
                cpu_temp = val
            elif "gpu hot spot" in name:
                igpu_temp = val if igpu_temp is None else max(igpu_temp, val)
            elif "gpu core" in name or name == "gpu":
                igpu_temp = val if igpu_temp is None else max(igpu_temp, val)
            elif "battery" in name:
                battery_temp = val
        elif s_type == "power":
            if "package" in name or "ppt" in name:
                pkg_power = val
            elif "cpu" in name and cpu_power is None:
                cpu_power = val
            elif "gpu" in name and gpu_power is None:
                gpu_power = val

    if pkg_power is None and (cpu_power is not None or gpu_power is not None):
        pkg_power = (cpu_power or 0.0) + (gpu_power or 0.0)

    return {
        "cpu_temp_c": cpu_temp,
        "igpu_temp_c": igpu_temp,
        "package_power_watts": pkg_power,
        "cpu_power_watts": cpu_power,
        "gpu_power_watts": gpu_power,
        "battery_temp_c": battery_temp,
    }


def read_windows_power_status() -> tuple[bool | None, int | None]:
    """Read AC connection and battery percentage via Win32 GetSystemPowerStatus with fallbacks."""
    if sys.platform == "win32":
        try:
            kernel32 = getattr(ctypes, "windll", None)
            if kernel32 is not None:
                status = _SystemPowerStatus()
                if kernel32.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
                    ac: bool | None = None
                    if status.ACLineStatus == 1:
                        ac = True
                    elif status.ACLineStatus == 0:
                        ac = False
                    pct: int | None = None
                    if 0 <= status.BatteryLifePercent <= 100:
                        pct = int(status.BatteryLifePercent)
                    return ac, pct
        except Exception as exc:
            logger.debug("GetSystemPowerStatus failed: %s", exc)

    try:
        psutil = importlib.import_module("psutil")
        bat = psutil.sensors_battery()
        if bat is not None:
            ac_plugged = bool(bat.power_plugged) if bat.power_plugged is not None else None
            pct_val = int(round(bat.percent)) if bat.percent is not None else None
            return ac_plugged, pct_val
    except Exception as exc:
        logger.debug("psutil battery probe failed: %s", exc)

    return None, None


def _default_wmi_lhm_reader() -> list[Any]:
    if sys.platform != "win32":
        return []
    try:
        wmi_mod = importlib.import_module("wmi")
    except ImportError:
        return []

    for namespace in (r"root\LibreHardwareMonitor", r"root\OpenHardwareMonitor"):
        try:
            client = wmi_mod.WMI(namespace=namespace)
            sensors = client.Sensor()
            if sensors:
                return list(sensors)
        except Exception as exc:
            logger.debug("WMI namespace %s unavailable: %s", namespace, exc)
    return []


class WindowsTelemetryProvider(TelemetryProvider):
    """Windows 11 telemetry provider using LibreHardwareMonitor WMI and Win32 power API."""

    def __init__(
        self,
        *,
        wmi_reader: Callable[[], list[Any]] | None = None,
        power_status_reader: Callable[[], tuple[bool | None, int | None]] | None = None,
        tdp_limit_watts: float | None = None,
        thermal_throttle_temp_c: float = 95.0,
    ) -> None:
        self._wmi_reader = wmi_reader or _default_wmi_lhm_reader
        self._power_status_reader = power_status_reader or read_windows_power_status
        self.tdp_limit_watts = tdp_limit_watts
        self.thermal_throttle_temp_c = thermal_throttle_temp_c

    def _read_sync(self) -> HardwareMetrics:
        sensors: list[Any] = []
        lhm_ok = False
        try:
            sensors = self._wmi_reader() or []
            lhm_ok = bool(sensors)
        except Exception as exc:
            logger.debug("Windows WMI telemetry read failed: %s", exc)

        parsed = parse_lhm_sensors(sensors)
        ac_connected, battery_pct = self._power_status_reader()

        load_1m: float | None = None
        try:
            psutil = importlib.import_module("psutil")
            load_1m = float(psutil.cpu_percent(interval=None)) / 10.0
        except Exception:
            load_1m = None

        cpu_temp = parsed["cpu_temp_c"]
        igpu_temp = parsed["igpu_temp_c"]
        throttled = cpu_temp is not None and cpu_temp >= self.thermal_throttle_temp_c

        sources: list[str] = []
        if lhm_ok:
            sources.append("lhm")
        if ac_connected is not None or battery_pct is not None:
            sources.append("win32-power")

        return HardwareMetrics(
            cpu_temp_c=cpu_temp,
            gpu_temp_c=igpu_temp,
            igpu_temp_c=igpu_temp,
            cpu_power_watts=parsed["cpu_power_watts"],
            gpu_power_watts=parsed["gpu_power_watts"],
            package_power_watts=parsed["package_power_watts"],
            thermal_throttling=throttled,
            load_avg_1m=load_1m,
            ac_connected=ac_connected,
            battery_pct=battery_pct,
            battery_temp_c=parsed["battery_temp_c"],
            tdp_limit_watts=self.tdp_limit_watts,
            source="+".join(sources) if sources else "windows-fallback",
            timestamp=time.time(),
        )

    async def read(self) -> HardwareMetrics:
        return await asyncio.to_thread(self._read_sync)
