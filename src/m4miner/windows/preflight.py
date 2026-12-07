"""Windows 11 preflight checks (UAC Admin, AC power, Huge Pages, HVCI/WinRing0, pool rules)."""

from __future__ import annotations

import ctypes
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass, field

from m4miner.adapters.telemetry.windows import read_windows_power_status
from m4miner.config import BINANCE_DELISTED_COINS, AppSettings, PoolConfig

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class WindowsPreflightResult:
    """Result of Windows 11 hardware, privilege, and pool preflight checks."""

    passed: bool
    is_admin: bool
    ac_connected: bool | None
    battery_pct: int | None
    huge_pages_enabled: bool
    hvci_enabled: bool | None
    msr_recommended: bool
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _default_is_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return False
        return bool(windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _default_check_huge_pages() -> bool:
    """Check if SeLockMemoryPrivilege is enabled in current process token on Windows."""
    if sys.platform != "win32":
        return False
    try:
        import win32api  # type: ignore[import-not-found]
        import win32security  # type: ignore[import-not-found]

        token = win32security.OpenProcessToken(
            win32api.GetCurrentProcess(),
            win32security.TOKEN_QUERY,
        )
        luid = win32security.LookupPrivilegeValue(None, "SeLockMemoryPrivilege")
        privs = win32security.GetTokenInformation(token, win32security.TokenPrivileges)
        for priv_luid, _attrs in privs:
            if priv_luid == luid:
                return True
        return False
    except Exception:
        return False


def _default_check_hvci() -> bool | None:
    """Check Windows Core Isolation / HVCI registry flag (non-fatal advisory)."""
    if sys.platform != "win32":
        return None
    try:
        import winreg

        key_path = (
            r"SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios\HypervisorEnforcedCodeIntegrity"
        )
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
            val, _ = winreg.QueryValueEx(key, "Enabled")
            return bool(val)
    except FileNotFoundError:
        return False
    except Exception:
        return None


def run_windows_preflight(
    settings: AppSettings,
    *,
    is_admin_fn: Callable[[], bool] | None = None,
    power_status_fn: Callable[[], tuple[bool | None, int | None]] | None = None,
    huge_pages_fn: Callable[[], bool] | None = None,
    hvci_fn: Callable[[], bool | None] | None = None,
    require_ac: bool = False,
) -> WindowsPreflightResult:
    """Run Windows 11 hardware/security/pool preflight validation."""
    warnings: list[str] = []
    errors: list[str] = []

    admin_ok = (is_admin_fn or _default_is_admin)()
    if settings.windows.require_admin and not admin_ok:
        errors.append(
            "Administrator/UAC privileges are required (IsUserAnAdmin returned False) "
            "for RyzenAdj TDP control and Huge Pages."
        )

    ac_connected, battery_pct = (power_status_fn or read_windows_power_status)()
    if ac_connected is False:
        msg = (
            f"System is running on battery ({battery_pct if battery_pct is not None else '?'}%); "
            "connect AC adapter before mining."
        )
        if require_ac:
            errors.append(msg)
        else:
            warnings.append(msg)

    huge_pages_ok = (huge_pages_fn or _default_check_huge_pages)()
    if settings.windows.enable_huge_pages and not huge_pages_ok:
        warnings.append(
            "SeLockMemoryPrivilege (Huge Pages) is not enabled for this token; "
            "RandomX hashrate may be 20-50% lower."
        )

    hvci_enabled = (hvci_fn or _default_check_hvci)()
    msr_recommended = settings.windows.enable_msr_mod
    if hvci_enabled is True:
        msr_recommended = False
        warnings.append(
            "HVCI (Memory Integrity) is enabled; WinRing0 MSR mod may be blocked by Windows 11. "
            "Use --no-msr fallback or run with HVCI awareness."
        )

    # Local pool & address format validation (no Binance API calls on Satellite)
    try:
        PoolConfig.model_validate(settings.pool.model_dump())
    except Exception as exc:
        errors.append(f"Invalid pool configuration: {exc}")

    if settings.pool.coin.upper() in BINANCE_DELISTED_COINS and (
        settings.exchange.destination == "binance" or settings.cluster.role == "satellite"
    ):
        errors.append(
            f"Coin {settings.pool.coin.upper()} is delisted on Binance; "
            "configure an auto-exchange coin such as SOL or USDT."
        )

    return WindowsPreflightResult(
        passed=len(errors) == 0,
        is_admin=admin_ok,
        ac_connected=ac_connected,
        battery_pct=battery_pct,
        huge_pages_enabled=huge_pages_ok,
        hvci_enabled=hvci_enabled,
        msr_recommended=msr_recommended,
        warnings=warnings,
        errors=errors,
    )
