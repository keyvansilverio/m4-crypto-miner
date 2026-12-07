"""Abstract base classes and normalized models for mining pool APIs."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class PoolPayout:
    """Single payout transaction reported by a mining pool."""

    txid: str
    amount: float
    coin: str
    timestamp: float | None = None
    status: str = "sent"


@dataclass(slots=True)
class PoolStats:
    """Normalized pool account statistics."""

    provider: str
    coin: str
    address: str
    reported_hashrate_hs: float = 0.0
    effective_hashrate_hs: float = 0.0
    unpaid_balance: float = 0.0
    paid_total: float = 0.0
    payout_threshold: float = 0.0
    workers_online: int = 0
    network: str | None = None
    auto_pay: bool | None = None
    mining_fee_pct: float | None = None
    rewarded_24h: float = 0.0
    rewarded_7d: float = 0.0
    rewarded_30d: float = 0.0
    workers: list[dict[str, Any]] = field(default_factory=list)
    dashboard_url: str | None = None
    last_payout_txid: str | None = None
    last_payout_amount: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class PoolAdapter(ABC):
    """Abstract interface for querying mining pool balances, hashrates, and payouts."""

    @abstractmethod
    async def fetch_stats(self, coin: str, address: str) -> PoolStats:
        """Fetch current pool statistics and unpaid balance."""

    @abstractmethod
    async def fetch_payouts(self, coin: str, address: str) -> list[PoolPayout]:
        """Fetch recent payouts sent by the pool."""

    async def aclose(self) -> None:
        """Release any underlying network resources."""
        return None
