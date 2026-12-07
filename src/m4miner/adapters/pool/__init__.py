"""Mining pool adapter abstractions and implementations."""

from m4miner.adapters.pool.base import PoolAdapter, PoolPayout, PoolStats
from m4miner.adapters.pool.moneroocean import MoneroOceanAdapter
from m4miner.adapters.pool.twominers import TwoMinersAdapter, ZergpoolAdapter
from m4miner.adapters.pool.unmineable import UnmineableAdapter

__all__ = [
    "MoneroOceanAdapter",
    "PoolAdapter",
    "PoolPayout",
    "PoolStats",
    "TwoMinersAdapter",
    "UnmineableAdapter",
    "ZergpoolAdapter",
]
