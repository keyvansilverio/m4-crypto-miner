"""Pydantic models for Hub & Satellite node telemetry and consolidated cluster summaries."""

from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel, Field


class NodeTelemetryPayload(BaseModel):
    """Standardized telemetry payload exposed by Satellite /telemetry and Hub local node."""

    worker_name: str
    platform: str
    role: str
    status: str
    online: bool = True
    uptime_sec: float = 0.0
    cpu_temp_c: float | None = None
    igpu_temp_c: float | None = None
    package_power_watts: float | None = None
    tdp_limit_watts: float | None = None
    ac_connected: bool | None = None
    battery_pct: int | None = None
    cpu_hashrate_hs: float = 0.0
    igpu_hashrate_hs: float = 0.0
    combined_hashrate_hs: float = 0.0
    threads: int = 0
    mining_mode: str = "cpu_only"
    thermal_state: str = "NORMAL"
    accepted_shares: int = 0
    rejected_shares: int = 0
    recorded_at: float = Field(default_factory=time.time)


class ClusterNodeState(BaseModel):
    """Hub-tracked state for a local or remote cluster node."""

    worker_name: str
    url: str | None = None
    platform: str = "unknown"
    role: str = "satellite"
    online: bool = False
    status: str = "offline"
    last_seen_at: float | None = None
    last_error: str | None = None
    telemetry: NodeTelemetryPayload | None = None


class ConsolidatedFinancialSummary(BaseModel):
    """Unified unMineable + Binance payout summary across all cluster nodes."""

    provider: str = "unmineable"
    coin: str = "SOL"
    network: str = "SOL"
    unpaid_balance: float = 0.0
    payout_threshold: float = 0.0
    payout_progress_pct: float = 0.0
    paid_total: float = 0.0
    rewarded_24h: float = 0.0
    rewarded_7d: float = 0.0
    rewarded_30d: float = 0.0
    estimated_daily_coin: float = 0.0
    estimated_monthly_coin: float = 0.0
    combined_cpu_hashrate_hs: float = 0.0
    combined_igpu_hashrate_hs: float = 0.0
    combined_total_hashrate_hs: float = 0.0
    recent_payouts: list[dict[str, Any]] = Field(default_factory=list)
