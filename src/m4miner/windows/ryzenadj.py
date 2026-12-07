"""Argv-safe RyzenAdj TDP and thermal limit controller for AMD Ryzen 7 7840U."""

from __future__ import annotations

import asyncio
import logging
import subprocess  # nosec B404
import sys
from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)

RunnerFn = Callable[[list[str]], Awaitable[tuple[int, str, str]]]


async def _default_runner(cmd: list[str]) -> tuple[int, str, str]:
    kwargs: dict[str, object] = {
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    proc = await asyncio.create_subprocess_exec(*cmd, **kwargs)  # type: ignore[arg-type]
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=10.0)
    return (
        int(proc.returncode or 0),
        stdout.decode(errors="ignore"),
        stderr.decode(errors="ignore"),
    )


class RyzenAdjController:
    """Apply strict integer STAPM/FAST/SLOW power limits and Tctl ceiling via ryzenadj.exe."""

    def __init__(
        self,
        binary_path: str = "ryzenadj.exe",
        *,
        stapm_limit_mw: int = 25000,
        fast_limit_mw: int = 30000,
        slow_limit_mw: int = 28000,
        tctl_temp_c: int = 85,
        throttled_stapm_limit_mw: int = 18000,
        runner: RunnerFn | None = None,
    ) -> None:
        self.binary_path = binary_path
        self.stapm_limit_mw = stapm_limit_mw
        self.fast_limit_mw = fast_limit_mw
        self.slow_limit_mw = slow_limit_mw
        self.tctl_temp_c = tctl_temp_c
        self.throttled_stapm_limit_mw = throttled_stapm_limit_mw
        self._runner: RunnerFn = runner or _default_runner

    @staticmethod
    def _validate_int_bounds(name: str, value: int, low: int, high: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{name} must be an integer, got {type(value).__name__}")
        if not (low <= value <= high):
            raise ValueError(f"{name} must be between {low} and {high}, got {value}")
        return value

    def build_command(
        self, stapm_mw: int, fast_mw: int, slow_mw: int, tctl_c: int
    ) -> list[str]:
        """Validate strict integer bounds and return argv-safe command list (shell=False)."""
        s_mw = self._validate_int_bounds("stapm_mw", stapm_mw, 8000, 54000)
        f_mw = self._validate_int_bounds("fast_mw", fast_mw, 8000, 54000)
        sl_mw = self._validate_int_bounds("slow_mw", slow_mw, 8000, 54000)
        tc = self._validate_int_bounds("tctl_c", tctl_c, 60, 100)
        return [
            self.binary_path,
            f"--stapm-limit={s_mw}",
            f"--fast-limit={f_mw}",
            f"--slow-limit={sl_mw}",
            f"--tctl-temp={tc}",
        ]

    async def apply_limits(
        self, stapm_mw: int, fast_mw: int, slow_mw: int, tctl_c: int
    ) -> bool:
        """Execute RyzenAdj with validated integer limits; returns True on exit code 0."""
        cmd = self.build_command(stapm_mw, fast_mw, slow_mw, tctl_c)
        try:
            rc, _stdout, stderr = await self._runner(cmd)
        except (FileNotFoundError, OSError, TimeoutError) as exc:
            logger.warning("RyzenAdj invocation failed: %s", exc)
            return False
        if rc != 0:
            logger.warning("RyzenAdj exited %d: %s", rc, stderr.strip())
            return False
        logger.info(
            "RyzenAdj applied: stapm=%dmW fast=%dmW slow=%dmW tctl=%dC",
            stapm_mw,
            fast_mw,
            slow_mw,
            tctl_c,
        )
        return True

    async def apply_normal(self) -> bool:
        """Apply configured normal-operation TDP and thermal envelope."""
        return await self.apply_limits(
            self.stapm_limit_mw,
            self.fast_limit_mw,
            self.slow_limit_mw,
            self.tctl_temp_c,
        )

    async def apply_throttled(self) -> bool:
        """Apply reduced TDP envelope when thermal throttling triggers."""
        throttled_stapm = self.throttled_stapm_limit_mw
        throttled_slow = min(self.slow_limit_mw, max(throttled_stapm, throttled_stapm + 2000))
        throttled_fast = min(self.fast_limit_mw, max(throttled_slow, throttled_stapm + 4000))
        throttled_tctl = max(60, min(self.tctl_temp_c, 80))
        return await self.apply_limits(
            throttled_stapm,
            throttled_fast,
            throttled_slow,
            throttled_tctl,
        )
