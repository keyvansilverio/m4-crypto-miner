"""Abstract base classes and status models for mining engine adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class MinerStatus:
    """Normalized snapshot of miner engine status and share statistics."""

    running: bool
    paused: bool
    hashrate_hs: float = 0.0
    hashrate_1m_hs: float = 0.0
    hashrate_15m_hs: float = 0.0
    accepted_shares: int = 0
    rejected_shares: int = 0
    threads: int = 0
    uptime_seconds: float = 0.0
    algorithm: str = "rx/0"
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def total_shares(self) -> int:
        """Total shares submitted (accepted + rejected)."""
        return self.accepted_shares + self.rejected_shares

    @property
    def reject_ratio(self) -> float:
        """Share rejection ratio in [0.0, 1.0]."""
        total = self.total_shares
        if total <= 0:
            return 0.0
        return self.rejected_shares / total


class MinerAdapter(ABC):
    """Abstract interface for controlling a local crypto miner process."""

    @abstractmethod
    async def start(self) -> None:
        """Start the miner process if not already running."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop the miner process gracefully."""

    @abstractmethod
    async def pause(self) -> None:
        """Pause hashing without terminating the process."""

    @abstractmethod
    async def resume(self) -> None:
        """Resume hashing from a paused state."""

    @abstractmethod
    async def set_threads(self, threads: int) -> None:
        """Safely reconfigure the active mining thread count."""

    @abstractmethod
    async def get_status(self) -> MinerStatus:
        """Fetch current hashrate, share counts, and pause/run state."""

    @abstractmethod
    async def is_running(self) -> bool:
        """Return True when the underlying miner process is alive."""
