"""Thermal hysteresis controller and time-window/load-aware scheduler."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from m4miner.adapters.telemetry.base import HardwareMetrics
from m4miner.config import ScheduleConfig, ThermalConfig


class ThermalState(StrEnum):
    """Thermal and AC/battery control state machine states."""

    NORMAL = "NORMAL"
    THROTTLED = "THROTTLED"
    PAUSED = "PAUSED"
    PAUSED_BATTERY = "PAUSED_BATTERY"
    COOLDOWN = "COOLDOWN"


@dataclass(slots=True)
class ThermalDecision:
    """Actionable control decision derived from current thermal & power readings."""

    state: ThermalState
    target_threads: int
    should_pause: bool
    reason: str


class ThermalController:
    """Hysteresis state machine protecting host from thermal/power overload and battery drain."""

    def __init__(
        self,
        config: ThermalConfig,
        normal_threads: int,
        *,
        pause_on_battery: bool = True,
    ) -> None:
        self.config = config
        self.normal_threads = normal_threads
        self.pause_on_battery = pause_on_battery
        self.state: ThermalState = ThermalState.NORMAL
        self._paused_since: float | None = None
        self._cooldown_until: float | None = None

    def evaluate(
        self, metrics: HardwareMetrics, now: float | None = None
    ) -> ThermalDecision:
        """Evaluate metrics and update thermal/battery state with hysteresis."""
        ts = now if now is not None else time.monotonic()
        temp = metrics.soc_temp_c
        power = metrics.package_power_watts
        os_throttled = metrics.thermal_throttling

        over_critical = temp is not None and temp >= self.config.critical_temp_c
        over_max_temp = temp is not None and temp >= self.config.max_temp_c
        over_max_power = power is not None and power >= self.config.max_power_watts
        below_resume_temp = temp is None or temp <= self.config.resume_temp_c
        below_resume_power = power is None or power < (self.config.max_power_watts * 0.9)

        if self.pause_on_battery and metrics.ac_connected is False:
            self._cooldown_until = None
            self.state = ThermalState.PAUSED_BATTERY
            return ThermalDecision(
                state=self.state,
                target_threads=self.config.throttled_threads,
                should_pause=True,
                reason="AC power disconnected; mining paused on battery",
            )

        if self.state == ThermalState.PAUSED_BATTERY:
            if over_critical:
                self._paused_since = ts
                self.state = ThermalState.PAUSED
                return ThermalDecision(
                    state=self.state,
                    target_threads=self.config.throttled_threads,
                    should_pause=True,
                    reason=(
                        f"Critical SoC temperature {temp:.1f}C >= "
                        f"{self.config.critical_temp_c:.1f}C"
                    ),
                )
            if over_max_temp or over_max_power or os_throttled:
                self.state = ThermalState.THROTTLED
                return ThermalDecision(
                    state=self.state,
                    target_threads=self.config.throttled_threads,
                    should_pause=False,
                    reason="AC restored with elevated temperature/power; starting throttled",
                )
            self.state = ThermalState.NORMAL
            return ThermalDecision(
                state=self.state,
                target_threads=self.normal_threads,
                should_pause=False,
                reason="AC power restored and temperature safe; resuming normal mining",
            )

        if over_critical:
            if self.state != ThermalState.PAUSED:
                self._paused_since = ts
            self._cooldown_until = None
            self.state = ThermalState.PAUSED
            return ThermalDecision(
                state=self.state,
                target_threads=self.config.throttled_threads,
                should_pause=True,
                reason=(
                    f"Critical SoC temperature {temp:.1f}C >= "
                    f"{self.config.critical_temp_c:.1f}C"
                ),
            )

        if self.state == ThermalState.PAUSED:
            paused_for = ts - (self._paused_since or ts)
            if (
                below_resume_temp
                and paused_for >= self.config.cooldown_seconds
                and not os_throttled
            ):
                self.state = ThermalState.COOLDOWN
                self._paused_since = None
                self._cooldown_until = ts + self.config.cooldown_seconds
                return ThermalDecision(
                    state=self.state,
                    target_threads=self.config.throttled_threads,
                    should_pause=False,
                    reason="Temperature cooled to resume threshold; entering cooldown",
                )
            return ThermalDecision(
                state=self.state,
                target_threads=self.config.throttled_threads,
                should_pause=True,
                reason="Waiting for temperature and cooldown window before resuming",
            )

        if self.state == ThermalState.COOLDOWN:
            if over_max_temp or over_max_power or os_throttled:
                self.state = ThermalState.THROTTLED
                self._cooldown_until = None
                return ThermalDecision(
                    state=self.state,
                    target_threads=self.config.throttled_threads,
                    should_pause=False,
                    reason="Elevated temperature/power during cooldown; staying throttled",
                )
            if below_resume_temp and ts >= (self._cooldown_until or 0.0):
                self.state = ThermalState.NORMAL
                self._cooldown_until = None
                return ThermalDecision(
                    state=self.state,
                    target_threads=self.normal_threads,
                    should_pause=False,
                    reason="Cooldown complete; restoring full configured threads",
                )
            return ThermalDecision(
                state=self.state,
                target_threads=self.config.throttled_threads,
                should_pause=False,
                reason="Active cooldown at reduced threads",
            )

        if self.state == ThermalState.THROTTLED:
            if below_resume_temp and below_resume_power and not os_throttled:
                self.state = ThermalState.NORMAL
                return ThermalDecision(
                    state=self.state,
                    target_threads=self.normal_threads,
                    should_pause=False,
                    reason="Thermal/power levels normalized",
                )
            return ThermalDecision(
                state=self.state,
                target_threads=self.config.throttled_threads,
                should_pause=False,
                reason="Maintaining throttled thread count",
            )

        # Current state is NORMAL
        if over_max_temp or over_max_power or os_throttled:
            self.state = ThermalState.THROTTLED
            reasons: list[str] = []
            if over_max_temp and temp is not None:
                reasons.append(f"temp {temp:.1f}C >= {self.config.max_temp_c:.1f}C")
            if over_max_power and power is not None:
                reasons.append(f"power {power:.1f}W >= {self.config.max_power_watts:.1f}W")
            if os_throttled:
                reasons.append("macOS thermal throttling active")
            return ThermalDecision(
                state=self.state,
                target_threads=self.config.throttled_threads,
                should_pause=False,
                reason="Throttling: " + ", ".join(reasons),
            )

        return ThermalDecision(
            state=ThermalState.NORMAL,
            target_threads=self.normal_threads,
            should_pause=False,
            reason="Within nominal thermal and power limits",
        )


def _parse_minutes(hhmm: str) -> int:
    hours_s, mins_s = hhmm.split(":")
    return int(hours_s) * 60 + int(mins_s)


class Scheduler:
    """Evaluates daily mining windows and host CPU load awareness."""

    def __init__(self, config: ScheduleConfig) -> None:
        self.config = config

    def in_allowed_window(self, now: datetime | None = None) -> bool:
        if not self.config.enabled or not self.config.windows:
            return True
        current = now or datetime.now()
        current_mins = current.hour * 60 + current.minute

        for window in self.config.windows:
            start_m = _parse_minutes(window.start)
            end_m = _parse_minutes(window.end)
            if start_m == end_m:
                return True
            if start_m < end_m:
                if start_m <= current_mins <= end_m:
                    return True
            else:
                # Overnight window e.g. 22:00 -> 06:00
                if current_mins >= start_m or current_mins <= end_m:
                    return True
        return False

    def should_mine(
        self,
        now: datetime | None = None,
        load_avg_1m: float | None = None,
    ) -> tuple[bool, str]:
        if not self.in_allowed_window(now):
            return False, "Outside configured mining schedule window"
        if (
            self.config.pause_on_high_system_load
            and load_avg_1m is not None
            and load_avg_1m > self.config.max_system_load_1m
        ):
            return (
                False,
                (
                    f"Host 1m load {load_avg_1m:.2f} exceeds limit "
                    f"{self.config.max_system_load_1m:.2f}"
                ),
            )
        return True, "Schedule and host load permit mining"
