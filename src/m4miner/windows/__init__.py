"""Windows 11 / AMD Ryzen 7 7840U hardware control and preflight utilities."""

from m4miner.windows.display import WindowsDisplayController
from m4miner.windows.preflight import WindowsPreflightResult, run_windows_preflight
from m4miner.windows.ryzenadj import RyzenAdjController

__all__ = [
    "RyzenAdjController",
    "WindowsDisplayController",
    "WindowsPreflightResult",
    "run_windows_preflight",
]
