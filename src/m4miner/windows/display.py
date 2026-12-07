"""Windows display off and sleep-prevention controller via Win32 user32/kernel32 APIs."""

from __future__ import annotations

import ctypes
import logging
import sys
from collections.abc import Callable

logger = logging.getLogger(__name__)

HWND_BROADCAST = 0xFFFF
WM_SYSCOMMAND = 0x0112
SC_MONITORPOWER = 0xF170
MONITOR_OFF = 2

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def _default_post_message(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
    if sys.platform != "win32":
        return 0
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return 0
    return int(windll.user32.PostMessageW(hwnd, msg, wparam, lparam))


def _default_set_execution_state(flags: int) -> int:
    if sys.platform != "win32":
        return 0
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return 0
    return int(windll.kernel32.SetThreadExecutionState(flags))


class WindowsDisplayController:
    """Control handheld screen power-off and prevent Windows sleep while mining."""

    def __init__(
        self,
        *,
        post_message_fn: Callable[[int, int, int, int], int] | None = None,
        set_execution_state_fn: Callable[[int], int] | None = None,
    ) -> None:
        self._post_message = post_message_fn or _default_post_message
        self._set_execution_state = set_execution_state_fn or _default_set_execution_state

    def turn_off_display(self) -> bool:
        """Turn off handheld display via PostMessageW(HWND_BROADCAST, WM_SYSCOMMAND, ...)."""
        try:
            res = self._post_message(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, MONITOR_OFF)
            return bool(res)
        except Exception as exc:
            logger.debug("turn_off_display failed: %s", exc)
            return False

    def set_prevent_sleep(self, prevent: bool) -> bool:
        """Prevent or restore Windows idle system sleep via SetThreadExecutionState."""
        flags = (ES_CONTINUOUS | ES_SYSTEM_REQUIRED) if prevent else ES_CONTINUOUS
        try:
            res = self._set_execution_state(flags)
            return bool(res)
        except Exception as exc:
            logger.debug("set_prevent_sleep(%s) failed: %s", prevent, exc)
            return False
