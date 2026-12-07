"""Miner adapter abstractions and implementations."""

from m4miner.adapters.miner.base import MinerAdapter, MinerStatus
from m4miner.adapters.miner.xmrig import SimulatedMinerAdapter, XMRigAdapter

__all__ = ["MinerAdapter", "MinerStatus", "SimulatedMinerAdapter", "XMRigAdapter"]
