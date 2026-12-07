"""macOS hardware and thermal telemetry providers."""

from m4miner.adapters.telemetry.macos import (
    CompositeTelemetryProvider,
    HardwareMetrics,
    MacmonTelemetryProvider,
    PmsetThermalProvider,
    PowermetricsProvider,
    TelemetryProvider,
    parse_macmon_sample,
    parse_pmset_therm,
)

__all__ = [
    "CompositeTelemetryProvider",
    "HardwareMetrics",
    "MacmonTelemetryProvider",
    "PmsetThermalProvider",
    "PowermetricsProvider",
    "TelemetryProvider",
    "parse_macmon_sample",
    "parse_pmset_therm",
]
