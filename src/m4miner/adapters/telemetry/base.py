"""Abstract base telemetry models and provider interface across macOS and Windows."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(slots=True)
class HardwareMetrics:
    """Normalized thermal, power, battery, and load telemetry."""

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
    # Cross-platform / Windows handheld extensions (optional, backwards-compatible)
    ac_connected: bool | None = None
    battery_pct: int | None = None
    battery_temp_c: float | None = None
    tdp_limit_watts: float | None = None
    igpu_temp_c: float | None = None

    @property
    def soc_temp_c(self) -> float | None:
        """Highest available SoC/APU temperature sensor in Celsius."""
        temps = [
            t
            for t in (self.cpu_temp_c, self.gpu_temp_c, self.igpu_temp_c)
            if t is not None
        ]
        return max(temps) if temps else None


class TelemetryProvider(ABC):
    """Abstract provider of host thermal, power, and AC/battery metrics."""

    @abstractmethod
    async def read(self) -> HardwareMetrics:
        """Collect a single telemetry sample."""
