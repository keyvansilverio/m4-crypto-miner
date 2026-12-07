"""macOS Apple Silicon telemetry providers (macmon, pmset, optional powermetrics)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

_CPU_SPEED_RE = re.compile(r"CPU_Speed_Limit\s*=\s*(\d+)")


@dataclass(slots=True)
class HardwareMetrics:
    """Normalized Apple Silicon thermal, power, and load telemetry."""

    cpu_temp_c: float | None = None
    gpu_temp_c: float | None = None
    cpu_power_watts: float | None = None
    gpu_power_watts: float | None = None
    package_power_watts: float | None = None
    cpu_speed_limit_pct: int | None = None
    thermal_throttling: bool = False
    load_avg_1m: float | None = None
    source: str = "unknown"
    timestamp: float = 0.0

    @property
    def soc_temp_c(self) -> float | None:
        """Highest available SoC temperature sensor in Celsius."""
        temps = [t for t in (self.cpu_temp_c, self.gpu_temp_c) if t is not None]
        return max(temps) if temps else None


def _opt_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed <= 0.0 or parsed != parsed:  # filter NaN / non-positive sensor stubs
        return None
    return parsed


def parse_macmon_sample(payload: dict[str, Any]) -> HardwareMetrics:
    """Parse a JSON object produced by `macmon pipe -s 1` null-safely for Apple M4."""
    temp_block = payload.get("temp") if isinstance(payload.get("temp"), dict) else {}
    power_block = payload.get("power") if isinstance(payload.get("power"), dict) else {}

    cpu_temp = _opt_float(
        temp_block.get("cpu_temp_avg")
        or temp_block.get("cpu")
        or payload.get("cpu_temp_avg")
        or payload.get("cpu_temp")
    )
    gpu_temp = _opt_float(
        temp_block.get("gpu_temp_avg")
        or temp_block.get("gpu")
        or payload.get("gpu_temp_avg")
        or payload.get("gpu_temp")
    )

    cpu_power = _opt_float(
        payload.get("cpu_power") or power_block.get("cpu") or power_block.get("cpu_power")
    )
    gpu_power = _opt_float(
        payload.get("gpu_power") or power_block.get("gpu") or power_block.get("gpu_power")
    )
    pkg_power = _opt_float(
        payload.get("all_power")
        or payload.get("sys_power")
        or payload.get("package_power")
        or power_block.get("all")
        or power_block.get("package")
        or power_block.get("total")
    )
    if pkg_power is None and (cpu_power is not None or gpu_power is not None):
        pkg_power = (cpu_power or 0.0) + (gpu_power or 0.0)

    return HardwareMetrics(
        cpu_temp_c=cpu_temp,
        gpu_temp_c=gpu_temp,
        cpu_power_watts=cpu_power,
        gpu_power_watts=gpu_power,
        package_power_watts=pkg_power,
        source="macmon",
        timestamp=time.time(),
    )


def parse_pmset_therm(output: str) -> tuple[int | None, bool]:
    """Parse `pmset -g therm` output and return (CPU_Speed_Limit, thermal_throttling)."""
    match = _CPU_SPEED_RE.search(output)
    if match:
        limit = int(match.group(1))
        return limit, limit < 100
    lowered = output.lower()
    if "no thermal warning" in lowered:
        return 100, False
    return None, False


class TelemetryProvider(ABC):
    """Abstract provider of host thermal and power metrics."""

    @abstractmethod
    async def read(self) -> HardwareMetrics:
        """Collect a single telemetry sample."""


class MacmonTelemetryProvider(TelemetryProvider):
    """Rootless Apple Silicon telemetry via `macmon pipe -s 1`."""

    def __init__(self, binary: str = "macmon", timeout_seconds: float = 5.0) -> None:
        self.binary = binary
        self.timeout_seconds = timeout_seconds

    async def read(self) -> HardwareMetrics:
        if sys.platform != "darwin":
            return HardwareMetrics(source="macmon-unsupported", timestamp=time.time())
        try:
            proc = await asyncio.create_subprocess_exec(
                self.binary,
                "pipe",
                "-s",
                "1",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=self.timeout_seconds
            )
        except (FileNotFoundError, OSError, TimeoutError) as exc:
            logger.debug("macmon read failed: %s", exc)
            return HardwareMetrics(source="macmon-unavailable", timestamp=time.time())

        if proc.returncode != 0:
            logger.debug("macmon exited %d: %s", proc.returncode, stderr.decode(errors="ignore"))
            return HardwareMetrics(source="macmon-error", timestamp=time.time())

        for line in stdout.decode(errors="ignore").splitlines():
            stripped = line.strip()
            if not stripped.startswith("{"):
                continue
            try:
                payload = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                return parse_macmon_sample(payload)

        return HardwareMetrics(source="macmon-empty", timestamp=time.time())


class PmsetThermalProvider(TelemetryProvider):
    """Thermal throttling detector using `pmset -g therm` (no sudo required)."""

    def __init__(self, timeout_seconds: float = 3.0) -> None:
        self.timeout_seconds = timeout_seconds

    async def read(self) -> HardwareMetrics:
        if sys.platform != "darwin":
            return HardwareMetrics(source="pmset-unsupported", timestamp=time.time())
        try:
            proc = await asyncio.create_subprocess_exec(
                "pmset",
                "-g",
                "therm",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(
                proc.communicate(), timeout=self.timeout_seconds
            )
        except (FileNotFoundError, OSError, TimeoutError) as exc:
            logger.debug("pmset read failed: %s", exc)
            return HardwareMetrics(source="pmset-unavailable", timestamp=time.time())

        limit, throttled = parse_pmset_therm(stdout.decode(errors="ignore"))
        return HardwareMetrics(
            cpu_speed_limit_pct=limit,
            thermal_throttling=throttled,
            source="pmset",
            timestamp=time.time(),
        )


class PowermetricsProvider(TelemetryProvider):
    """Optional `powermetrics` fallback (requires passwordless sudo or root)."""

    def __init__(self, enabled: bool = False, timeout_seconds: float = 5.0) -> None:
        self.enabled = enabled
        self.timeout_seconds = timeout_seconds

    async def read(self) -> HardwareMetrics:
        if not self.enabled or sys.platform != "darwin":
            return HardwareMetrics(source="powermetrics-disabled", timestamp=time.time())

        cmd = ["powermetrics", "--samplers", "cpu_power,thermal", "-n", "1", "-i", "500"]
        if os.geteuid() != 0:
            cmd = ["sudo", "-n", *cmd]

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(
                proc.communicate(), timeout=self.timeout_seconds
            )
        except (FileNotFoundError, OSError, TimeoutError):
            return HardwareMetrics(source="powermetrics-unavailable", timestamp=time.time())

        if proc.returncode != 0:
            return HardwareMetrics(source="powermetrics-denied", timestamp=time.time())

        text = stdout.decode(errors="ignore")
        pkg_match = re.search(r"Combined Power.*?:\s*([0-9]+(?:\.[0-9]+)?)\s*mW", text)
        pkg_watts = float(pkg_match.group(1)) / 1000.0 if pkg_match else None
        throttled = "thermal pressure: heavy" in text.lower() or "critical" in text.lower()

        return HardwareMetrics(
            package_power_watts=pkg_watts,
            thermal_throttling=throttled,
            source="powermetrics",
            timestamp=time.time(),
        )


class CompositeTelemetryProvider(TelemetryProvider):
    """Combines macmon, pmset, load average, and optional powermetrics safely."""

    def __init__(
        self,
        macmon: MacmonTelemetryProvider | None = None,
        pmset: PmsetThermalProvider | None = None,
        powermetrics: PowermetricsProvider | None = None,
    ) -> None:
        self.macmon = macmon or MacmonTelemetryProvider()
        self.pmset = pmset or PmsetThermalProvider()
        self.powermetrics = powermetrics

    async def read(self) -> HardwareMetrics:
        tasks = [self.macmon.read(), self.pmset.read()]
        if self.powermetrics is not None and self.powermetrics.enabled:
            tasks.append(self.powermetrics.read())

        results = await asyncio.gather(*tasks, return_exceptions=True)

        macmon_res = results[0] if isinstance(results[0], HardwareMetrics) else HardwareMetrics()
        pmset_res = results[1] if isinstance(results[1], HardwareMetrics) else HardwareMetrics()
        pm_res = (
            results[2]
            if len(results) > 2 and isinstance(results[2], HardwareMetrics)
            else HardwareMetrics()
        )

        try:
            load_1m = float(os.getloadavg()[0])
        except (AttributeError, OSError):
            load_1m = None

        pkg_power = (
            macmon_res.package_power_watts
            if macmon_res.package_power_watts is not None
            else pm_res.package_power_watts
        )

        sources = [
            s
            for s in (macmon_res.source, pmset_res.source, pm_res.source)
            if s and not s.endswith(("disabled", "unavailable", "unsupported"))
        ]

        return HardwareMetrics(
            cpu_temp_c=macmon_res.cpu_temp_c,
            gpu_temp_c=macmon_res.gpu_temp_c,
            cpu_power_watts=macmon_res.cpu_power_watts,
            gpu_power_watts=macmon_res.gpu_power_watts,
            package_power_watts=pkg_power,
            cpu_speed_limit_pct=pmset_res.cpu_speed_limit_pct,
            thermal_throttling=bool(pmset_res.thermal_throttling or pm_res.thermal_throttling),
            load_avg_1m=load_1m,
            source="+".join(sources) if sources else "fallback",
            timestamp=time.time(),
        )
