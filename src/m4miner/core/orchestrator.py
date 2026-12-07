"""Main asyncio orchestration loop with Hub/Satellite cluster, thermal safety, and payouts."""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx

from m4miner.adapters.exchange.binance import BinanceClient
from m4miner.adapters.miner.base import MinerAdapter, MinerStatus
from m4miner.adapters.pool.base import PoolAdapter, PoolStats
from m4miner.adapters.telemetry.base import HardwareMetrics, TelemetryProvider
from m4miner.cluster.hub import SatellitePoller
from m4miner.cluster.models import (
    ClusterNodeState,
    ConsolidatedFinancialSummary,
    NodeTelemetryPayload,
)
from m4miner.config import BINANCE_DELISTED_COINS, AppSettings
from m4miner.core.ledger import Ledger
from m4miner.core.thermal import Scheduler, ThermalController, ThermalState
from m4miner.observability.notifiers import CompositeNotifier

if TYPE_CHECKING:
    from m4miner.windows.display import WindowsDisplayController
    from m4miner.windows.ryzenadj import RyzenAdjController

logger = logging.getLogger(__name__)


def _derive_health_status(
    *,
    running: bool,
    paused: bool,
    thermal_state: str,
) -> str:
    if thermal_state == ThermalState.PAUSED_BATTERY.value:
        return "paused_battery"
    if thermal_state in {ThermalState.THROTTLED.value, ThermalState.COOLDOWN.value}:
        return "throttled"
    if thermal_state == ThermalState.PAUSED.value or paused:
        return "paused"
    if running:
        return "healthy"
    return "stopped"


@dataclass(slots=True)
class OrchestratorState:
    """In-memory snapshot shared with the local dashboard/API."""

    started_at: float = field(default_factory=time.time)
    running: bool = False
    manual_pause: bool = False
    thermal_state: str = ThermalState.NORMAL.value
    schedule_allowed: bool = True
    schedule_reason: str = "init"
    miner_status: MinerStatus | None = None
    igpu_status: MinerStatus | None = None
    hardware: HardwareMetrics | None = None
    pool_stats: PoolStats | None = None
    satellite_nodes: list[ClusterNodeState] = field(default_factory=list)
    mining_mode: str = "cpu_only"
    alternating_phase: str = "cpu"
    consecutive_failures: int = 0
    last_error: str | None = None
    last_reconcile_at: float | None = None
    last_oci_push_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        ms = self.miner_status
        ig = self.igpu_status
        hw = self.hardware
        ps = self.pool_stats
        return {
            "started_at": self.started_at,
            "running": self.running,
            "manual_pause": self.manual_pause,
            "thermal_state": self.thermal_state,
            "schedule_allowed": self.schedule_allowed,
            "schedule_reason": self.schedule_reason,
            "mining_mode": self.mining_mode,
            "alternating_phase": self.alternating_phase,
            "consecutive_failures": self.consecutive_failures,
            "last_error": self.last_error,
            "last_reconcile_at": self.last_reconcile_at,
            "last_oci_push_at": self.last_oci_push_at,
            "miner": (
                {
                    "running": ms.running,
                    "paused": ms.paused,
                    "hashrate_hs": ms.hashrate_hs,
                    "hashrate_1m_hs": ms.hashrate_1m_hs,
                    "hashrate_15m_hs": ms.hashrate_15m_hs,
                    "accepted_shares": ms.accepted_shares,
                    "rejected_shares": ms.rejected_shares,
                    "reject_ratio": ms.reject_ratio,
                    "threads": ms.threads,
                    "uptime_seconds": ms.uptime_seconds,
                    "algorithm": ms.algorithm,
                }
                if ms
                else None
            ),
            "igpu_miner": (
                {
                    "running": ig.running,
                    "paused": ig.paused,
                    "hashrate_hs": ig.hashrate_hs,
                    "accepted_shares": ig.accepted_shares,
                    "rejected_shares": ig.rejected_shares,
                    "uptime_seconds": ig.uptime_seconds,
                    "algorithm": ig.algorithm,
                }
                if ig
                else None
            ),
            "hardware": (
                {
                    "cpu_temp_c": hw.cpu_temp_c,
                    "gpu_temp_c": hw.gpu_temp_c,
                    "igpu_temp_c": hw.igpu_temp_c,
                    "soc_temp_c": hw.soc_temp_c,
                    "cpu_power_watts": hw.cpu_power_watts,
                    "gpu_power_watts": hw.gpu_power_watts,
                    "package_power_watts": hw.package_power_watts,
                    "tdp_limit_watts": hw.tdp_limit_watts,
                    "cpu_speed_limit_pct": hw.cpu_speed_limit_pct,
                    "thermal_throttling": hw.thermal_throttling,
                    "ac_connected": hw.ac_connected,
                    "battery_pct": hw.battery_pct,
                    "load_avg_1m": hw.load_avg_1m,
                    "source": hw.source,
                }
                if hw
                else None
            ),
            "pool": (
                {
                    "provider": ps.provider,
                    "coin": ps.coin,
                    "network": ps.network or ps.coin,
                    "address_masked": (
                        f"{ps.address[:6]}...{ps.address[-4:]}"
                        if len(ps.address) > 10
                        else ps.address
                    ),
                    "dashboard_url": ps.dashboard_url,
                    "auto_pay": ps.auto_pay,
                    "mining_fee_pct": ps.mining_fee_pct,
                    "reported_hashrate_hs": ps.reported_hashrate_hs,
                    "effective_hashrate_hs": ps.effective_hashrate_hs,
                    "unpaid_balance": ps.unpaid_balance,
                    "paid_total": ps.paid_total,
                    "payout_threshold": ps.payout_threshold,
                    "payout_progress_pct": (
                        min(100.0, round((ps.unpaid_balance / ps.payout_threshold) * 100.0, 2))
                        if ps.payout_threshold > 0
                        else 0.0
                    ),
                    "rewarded_24h": ps.rewarded_24h,
                    "rewarded_7d": ps.rewarded_7d,
                    "rewarded_30d": ps.rewarded_30d,
                    "workers_online": ps.workers_online,
                    "workers": ps.workers,
                }
                if ps
                else None
            ),
            "satellites": [n.model_dump() for n in self.satellite_nodes],
        }


class Orchestrator:
    """Async control loop coordinating mining, thermal/battery safety, and Hub/Satellite."""

    def __init__(
        self,
        settings: AppSettings,
        miner: MinerAdapter,
        telemetry: TelemetryProvider,
        pool: PoolAdapter,
        ledger: Ledger,
        binance: BinanceClient | None = None,
        notifier: CompositeNotifier | None = None,
        oci_token: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        *,
        igpu_miner: MinerAdapter | None = None,
        ryzenadj: RyzenAdjController | None = None,
        display_ctrl: WindowsDisplayController | None = None,
        satellite_poller: SatellitePoller | None = None,
    ) -> None:
        self.settings = settings
        self.miner = miner
        self.igpu_miner = igpu_miner
        self.telemetry = telemetry
        self.pool = pool
        self.ledger = ledger
        self.binance = binance
        self.notifier = notifier or CompositeNotifier(
            cooldown_seconds=settings.notifications.cooldown_seconds
        )
        self.oci_token = oci_token
        self._owns_client = http_client is None
        self._client = http_client
        self._http_client = http_client
        self.ryzenadj = ryzenadj
        self.display_ctrl = display_ctrl
        self.satellite_poller = satellite_poller

        self.thermal = ThermalController(
            settings.thermal,
            settings.miner.threads,
            pause_on_battery=settings.windows.pause_on_battery,
        )
        self.scheduler = Scheduler(settings.schedule)
        self.state = OrchestratorState(mining_mode=settings.windows.mining_mode)

        self._stop_event = asyncio.Event()
        self._started_monotonic = time.monotonic()
        self._last_pool_poll = 0.0
        self._last_reconcile = 0.0
        self._last_oci_push = 0.0
        self._last_unpaid_balance: float | None = None
        self._backoff_seconds = settings.watchdog.restart_backoff_initial_seconds
        self._last_thermal_state = ThermalState.NORMAL
        self._hashrate_ema: float | None = None
        self._hashrate_drop_streak = 0
        self._gpu_hang_streak = 0

    @property
    def role(self) -> str:
        return self.settings.cluster.role

    async def preflight(self) -> None:
        """Run role-aware pre-flight checks before starting miners."""
        if self.role == "satellite":
            # Satellite NEVER invokes Binance SAPI or unMineable polling (centralized on Hub).
            if self.settings.pool.coin.upper() in BINANCE_DELISTED_COINS and (
                self.settings.exchange.destination == "binance"
            ):
                raise ValueError(
                    f"Coin {self.settings.pool.coin.upper()} is delisted on Binance."
                )
            if self.ryzenadj is not None and not self.settings.profile.dry_run:
                await self.ryzenadj.apply_normal()
            if self.display_ctrl is not None and not self.settings.profile.dry_run:
                if self.settings.windows.prevent_sleep:
                    self.display_ctrl.set_prevent_sleep(True)
                if self.settings.windows.turn_off_display:
                    self.display_ctrl.turn_off_display()
            self.ledger.record_audit_event(
                event_type="preflight_satellite",
                severity="info",
                message=(
                    f"Satellite pre-flight completed for {self.settings.miner.worker_name} "
                    f"(mode={self.settings.windows.mining_mode})"
                ),
            )
            return

        if (
            self.settings.exchange.enabled
            and self.settings.exchange.destination == "binance"
            and not self.settings.profile.dry_run
        ):
            if self.binance is None:
                raise RuntimeError(
                    "exchange.enabled=True with destination='binance' requires BinanceClient"
                )
            result = await self.binance.validate_deposit_target(
                coin=self.settings.pool.coin,
                network=self.settings.pool.network,
                expected_address=self.settings.pool.address,
                expected_memo=self.settings.pool.memo,
                pool_payout_threshold=self.settings.pool.payout_threshold,
                require_withdrawals_disabled=self.settings.exchange.require_withdrawals_disabled,
                require_read_only=self.settings.exchange.require_read_only,
            )
            self.ledger.record_audit_event(
                event_type="preflight_binance",
                severity="info",
                message=f"Binance deposit target validated for {result.coin}/{result.network}",
                details={
                    "deposit_dust": result.deposit_dust,
                    "withdrawals_disabled": result.withdrawals_disabled,
                },
            )
            logger.info(
                "Pre-flight Binance validation passed (%s/%s, dust=%s)",
                result.coin,
                result.network,
                result.deposit_dust,
            )

    def request_stop(self) -> None:
        self._stop_event.set()

    def pause_manual(self) -> None:
        self.state.manual_pause = True
        self.ledger.record_audit_event(
            event_type="manual_pause",
            severity="info",
            message="Mining paused via control API",
        )

    def resume_manual(self) -> None:
        self.state.manual_pause = False
        self.ledger.record_audit_event(
            event_type="manual_resume",
            severity="info",
            message="Mining resumed via control API",
        )

    def _desired_engines(self, now: float) -> tuple[bool, bool]:
        """Return (want_cpu, want_igpu) based on configured mining_mode."""
        mode = self.settings.windows.mining_mode
        self.state.mining_mode = mode
        if self.igpu_miner is None or mode == "cpu_only":
            self.state.alternating_phase = "cpu"
            return True, False
        if mode == "dual_hybrid":
            self.state.alternating_phase = "dual"
            return True, True
        # alternating mode
        window_sec = max(60.0, float(self.settings.windows.alternating_window_minutes) * 60.0)
        elapsed = max(0.0, now - self._started_monotonic)
        phase_idx = int(elapsed // window_sec) % 2
        if phase_idx == 0:
            self.state.alternating_phase = "cpu"
            return True, False
        self.state.alternating_phase = "igpu"
        return False, True

    async def _sync_igpu_miner(
        self,
        *,
        should_pause: bool,
        want_igpu: bool,
        now: float,
    ) -> MinerStatus | None:
        if self.igpu_miner is None:
            return None

        if should_pause or not want_igpu:
            if await self.igpu_miner.is_running():
                await self.igpu_miner.pause()
            st = await self.igpu_miner.get_status()
            self._gpu_hang_streak = 0
            return st

        if not await self.igpu_miner.is_running():
            try:
                await self.igpu_miner.start()
                self.ledger.record_audit_event(
                    event_type="igpu_miner_started",
                    severity="info",
                    message="SRBMiner iGPU process started",
                )
            except Exception as exc:
                logger.warning("iGPU miner start failed: %s", exc)
                self.state.last_error = str(exc)
                return MinerStatus(running=False, paused=False)

        st = await self.igpu_miner.get_status()
        if st.running and st.paused:
            await self.igpu_miner.resume()
            st = await self.igpu_miner.get_status()

        # GPU hang watchdog (0 H/s after warmup)
        if st.running and not st.paused and st.uptime_seconds >= 60.0 and st.hashrate_hs <= 0.0:
            self._gpu_hang_streak += 1
            if self._gpu_hang_streak >= 3:
                self._gpu_hang_streak = 0
                msg = "iGPU miner reported 0 H/s for 3 consecutive ticks; restarting iGPU miner"
                logger.warning(msg)
                self.ledger.record_audit_event(
                    event_type="gpu_hang_detected",
                    severity="warning",
                    message=msg,
                )
                await self.notifier.send(
                    "iGPU Hang Detected",
                    msg,
                    severity="warning",
                    dedup_key="watchdog:gpu_hang",
                    now=now,
                )
                await self.igpu_miner.stop()
                await self.igpu_miner.start()
        else:
            self._gpu_hang_streak = 0
        return st

    async def step(self, now_monotonic: float | None = None) -> None:
        """Execute a single orchestration tick (telemetry, control, watchdog, pool/exchange)."""
        now = now_monotonic if now_monotonic is not None else time.monotonic()

        metrics = await self.telemetry.read()
        self.state.hardware = metrics

        decision = self.thermal.evaluate(metrics, now=now)
        self.state.thermal_state = decision.state.value
        if decision.state != self._last_thermal_state:
            severity = (
                "warning"
                if decision.state
                in {ThermalState.THROTTLED, ThermalState.PAUSED, ThermalState.PAUSED_BATTERY}
                else "info"
            )
            self.ledger.record_audit_event(
                event_type="thermal_transition",
                severity=severity,
                message=(
                    f"Thermal state {self._last_thermal_state.value} -> "
                    f"{decision.state.value}: {decision.reason}"
                ),
                details={
                    "soc_temp_c": metrics.soc_temp_c,
                    "watts": metrics.package_power_watts,
                    "ac_connected": metrics.ac_connected,
                },
            )
            if decision.state in {
                ThermalState.THROTTLED,
                ThermalState.PAUSED,
                ThermalState.PAUSED_BATTERY,
            }:
                await self.notifier.send(
                    f"Thermal {decision.state.value}",
                    decision.reason,
                    severity=severity,
                    dedup_key=f"thermal:{decision.state.value}",
                    now=now,
                )
            if self.ryzenadj is not None and not self.settings.profile.dry_run:
                if decision.state in {ThermalState.THROTTLED, ThermalState.COOLDOWN}:
                    await self.ryzenadj.apply_throttled()
                elif decision.state == ThermalState.NORMAL:
                    await self.ryzenadj.apply_normal()
            self._last_thermal_state = decision.state

        sched_ok, sched_reason = self.scheduler.should_mine(load_avg_1m=metrics.load_avg_1m)
        self.state.schedule_allowed = sched_ok
        self.state.schedule_reason = sched_reason

        should_pause = self.state.manual_pause or decision.should_pause or not sched_ok
        want_cpu, want_igpu = self._desired_engines(now)

        # CPU miner supervision and backoff recovery
        if not should_pause and want_cpu:
            if not await self.miner.is_running():
                try:
                    await self.miner.start()
                    self.state.consecutive_failures = 0
                    self._backoff_seconds = self.settings.watchdog.restart_backoff_initial_seconds
                    self.ledger.record_audit_event(
                        event_type="miner_started",
                        severity="info",
                        message="Miner process started",
                    )
                except Exception as exc:
                    self.state.consecutive_failures += 1
                    self.state.last_error = str(exc)
                    logger.error("Miner start failed: %s", exc)
                    self.ledger.record_audit_event(
                        event_type="miner_start_failed",
                        severity="error",
                        message=str(exc),
                        details={"failures": self.state.consecutive_failures},
                    )
                    max_failures = self.settings.watchdog.max_consecutive_failures
                    if self.state.consecutive_failures >= max_failures:
                        await self.notifier.send(
                            "Miner Supervisor Halted",
                            (
                                f"Exceeded max consecutive failures "
                                f"({self.state.consecutive_failures}): {exc}"
                            ),
                            severity="critical",
                            dedup_key="supervisor:max_failures",
                            now=now,
                        )
                        self.request_stop()
                        return
                    sleep_s = min(
                        self._backoff_seconds,
                        1.0 if self.settings.profile.dry_run else self._backoff_seconds,
                    )
                    await asyncio.sleep(sleep_s)
                    self._backoff_seconds = min(
                        self._backoff_seconds * 2,
                        self.settings.watchdog.restart_backoff_max_seconds,
                    )
                    return

        status = await self.miner.get_status()
        self.state.miner_status = status

        if should_pause or not want_cpu:
            if status.running and not status.paused:
                await self.miner.pause()
                status = await self.miner.get_status()
                self.state.miner_status = status
            self._hashrate_drop_streak = 0
        else:
            if status.running and status.paused:
                await self.miner.resume()
            if status.threads != decision.target_threads:
                await self.miner.set_threads(decision.target_threads)

            # Share-rejection watchdog
            if (
                status.total_shares >= self.settings.watchdog.min_shares_for_ratio
                and status.reject_ratio > self.settings.watchdog.max_reject_ratio
            ):
                msg = (
                    f"High share rejection ratio {status.reject_ratio:.1%} "
                    f"({status.rejected_shares}/{status.total_shares}); restarting miner"
                )
                logger.warning(msg)
                self.ledger.record_audit_event(
                    event_type="high_reject_ratio",
                    severity="warning",
                    message=msg,
                )
                await self.notifier.send(
                    "High Share Rejection",
                    msg,
                    severity="warning",
                    dedup_key="watchdog:reject_ratio",
                    now=now,
                )
                await self.miner.stop()
                await self.miner.start()
                self._hashrate_ema = None
                self._hashrate_drop_streak = 0

            # Sustained >25% hashrate drop watchdog (only evaluated in steady NORMAL state)
            if (
                decision.state == ThermalState.NORMAL
                and status.running
                and not status.paused
                and status.uptime_seconds >= 60.0
                and status.hashrate_hs > 0.0
            ):
                if self._hashrate_ema is None:
                    self._hashrate_ema = status.hashrate_hs
                    self._hashrate_drop_streak = 0
                elif status.hashrate_hs < (self._hashrate_ema * 0.75):
                    self._hashrate_drop_streak += 1
                    if self._hashrate_drop_streak >= 3:
                        msg = (
                            f"Hashrate dropped >25% ({status.hashrate_hs:.1f} vs "
                            f"baseline {self._hashrate_ema:.1f} H/s); restarting miner"
                        )
                        logger.warning(msg)
                        self.ledger.record_audit_event(
                            event_type="hashrate_drop_watchdog",
                            severity="warning",
                            message=msg,
                        )
                        await self.notifier.send(
                            "Hashrate Drop Watchdog",
                            msg,
                            severity="warning",
                            dedup_key="watchdog:hashrate_drop",
                            now=now,
                        )
                        await self.miner.stop()
                        await self.miner.start()
                        self._hashrate_ema = None
                        self._hashrate_drop_streak = 0
                else:
                    self._hashrate_drop_streak = 0
                    self._hashrate_ema = (self._hashrate_ema * 0.8) + (status.hashrate_hs * 0.2)
            else:
                self._hashrate_drop_streak = 0

        # Optional iGPU miner (AOKZOE A1 Pro dual_hybrid / alternating)
        igpu_status = await self._sync_igpu_miner(
            should_pause=should_pause,
            want_igpu=want_igpu,
            now=now,
        )
        self.state.igpu_status = igpu_status

        # Pool stats poll + auto-payout balance-drop detection + Binance reconciliation
        # Centralized on Hub / standalone; NEVER executed on Satellite nodes.
        if self.role != "satellite":
            payout_drop_detected = False
            pool_interval = self.settings.pool.poll_interval_seconds
            if (now - self._last_pool_poll) >= pool_interval or self._last_pool_poll == 0.0:
                self._last_pool_poll = now
                try:
                    stats = await self.pool.fetch_stats(
                        self.settings.pool.coin, self.settings.pool.address
                    )
                    self.state.pool_stats = stats
                    prev_unpaid = self._last_unpaid_balance
                    new_unpaid = stats.unpaid_balance
                    if (
                        prev_unpaid is not None
                        and prev_unpaid > 0.0
                        and new_unpaid < (prev_unpaid * 0.5)
                    ):
                        payout_drop_detected = True
                        msg = (
                            f"Auto-payout detected: unpaid balance dropped from "
                            f"{prev_unpaid:.6f} to {new_unpaid:.6f} {stats.coin}"
                        )
                        logger.info(msg)
                        self.ledger.record_audit_event(
                            event_type="auto_payout_detected",
                            severity="info",
                            message=msg,
                            details={"prev_unpaid": prev_unpaid, "new_unpaid": new_unpaid},
                        )
                        await self.notifier.send(
                            "Auto-Payout Detected",
                            msg,
                            severity="info",
                            dedup_key=f"payout-drop:{stats.coin}:{int(now)}",
                            now=now,
                        )
                    self._last_unpaid_balance = new_unpaid
                except Exception as exc:
                    logger.warning("Pool stats fetch failed: %s", exc)
                    self.state.last_error = str(exc)

            reconcile_interval = self.settings.exchange.reconcile_interval_seconds
            if (
                payout_drop_detected
                or (now - self._last_reconcile) >= reconcile_interval
                or self._last_reconcile == 0.0
            ):
                self._last_reconcile = now
                await self.reconcile_payouts(now=now)

            # Hub-side concurrent Satellite polling
            if self.role == "hub" and self.satellite_poller is not None:
                sat_states = await self.satellite_poller.poll_all()
                self.state.satellite_nodes = sat_states
                for node in sat_states:
                    if node.online and node.telemetry is not None:
                        nt = node.telemetry
                        self.ledger.record_telemetry(
                            hashrate_hs=nt.cpu_hashrate_hs,
                            threads=nt.threads,
                            cpu_temp_c=nt.cpu_temp_c,
                            gpu_temp_c=nt.igpu_temp_c,
                            package_power_watts=nt.package_power_watts,
                            thermal_state=nt.thermal_state,
                            accepted_shares=nt.accepted_shares,
                            rejected_shares=nt.rejected_shares,
                            unpaid_balance=0.0,
                            recorded_at=nt.recorded_at,
                            worker_name=nt.worker_name,
                            device_role=nt.role,
                            igpu_hashrate_hs=nt.igpu_hashrate_hs,
                            tdp_watts=nt.tdp_limit_watts,
                            ac_connected=nt.ac_connected,
                            battery_pct=nt.battery_pct,
                            mining_mode=nt.mining_mode,
                        )

        # Record local node telemetry sample in SQLite ledger
        unpaid = self.state.pool_stats.unpaid_balance if self.state.pool_stats else 0.0
        igpu_hs = igpu_status.hashrate_hs if igpu_status is not None else 0.0
        gpu_temp_val = (
            metrics.igpu_temp_c if metrics.igpu_temp_c is not None else metrics.gpu_temp_c
        )
        self.ledger.record_telemetry(
            hashrate_hs=status.hashrate_hs,
            threads=status.threads,
            cpu_temp_c=metrics.cpu_temp_c,
            gpu_temp_c=gpu_temp_val,
            package_power_watts=metrics.package_power_watts,
            thermal_state=decision.state.value,
            cpu_speed_limit_pct=metrics.cpu_speed_limit_pct,
            thermal_throttling=metrics.thermal_throttling,
            accepted_shares=status.accepted_shares,
            rejected_shares=status.rejected_shares,
            unpaid_balance=unpaid,
            worker_name=self.settings.miner.worker_name,
            device_role=self.role,
            igpu_hashrate_hs=igpu_hs,
            tdp_watts=metrics.tdp_limit_watts,
            ac_connected=metrics.ac_connected,
            battery_pct=metrics.battery_pct,
            mining_mode=self.settings.windows.mining_mode,
        )

        # Optional OCI control-plane telemetry push
        if self.settings.oci_push.enabled and (
            (now - self._last_oci_push) >= self.settings.oci_push.push_interval_seconds
            or self._last_oci_push == 0.0
        ):
            self._last_oci_push = now
            await self.push_oci_telemetry()

    def get_node_telemetry_payload(self) -> NodeTelemetryPayload:
        """Build standardized cluster payload for the local node (Satellite /telemetry or Hub)."""
        ms = self.state.miner_status
        ig = self.state.igpu_status
        hw = self.state.hardware
        cpu_hs = ms.hashrate_hs if ms else 0.0
        igpu_hs = ig.hashrate_hs if ig else 0.0
        any_running = bool((ms and ms.running) or (ig and ig.running))
        all_paused = bool(
            (ms is None or ms.paused or not ms.running)
            and (ig is None or ig.paused or not ig.running)
        )
        health = _derive_health_status(
            running=any_running,
            paused=all_paused,
            thermal_state=self.state.thermal_state,
        )
        uptime = max(
            ms.uptime_seconds if ms else 0.0,
            ig.uptime_seconds if ig else 0.0,
            max(0.0, time.time() - self.state.started_at),
        )
        return NodeTelemetryPayload(
            worker_name=self.settings.miner.worker_name,
            platform=sys.platform,
            role=self.role,
            status=health,
            online=True,
            uptime_sec=round(uptime, 2),
            cpu_temp_c=hw.cpu_temp_c if hw else None,
            igpu_temp_c=(hw.igpu_temp_c or hw.gpu_temp_c) if hw else None,
            package_power_watts=hw.package_power_watts if hw else None,
            tdp_limit_watts=hw.tdp_limit_watts if hw else None,
            ac_connected=hw.ac_connected if hw else None,
            battery_pct=hw.battery_pct if hw else None,
            cpu_hashrate_hs=cpu_hs,
            igpu_hashrate_hs=igpu_hs,
            combined_hashrate_hs=cpu_hs + igpu_hs,
            threads=ms.threads if ms else self.settings.miner.threads,
            mining_mode=self.settings.windows.mining_mode,
            thermal_state=self.state.thermal_state,
            accepted_shares=(ms.accepted_shares if ms else 0) + (ig.accepted_shares if ig else 0),
            rejected_shares=(ms.rejected_shares if ms else 0) + (ig.rejected_shares if ig else 0),
            recorded_at=time.time(),
        )

    def get_cluster_state(self) -> dict[str, Any]:
        """Return consolidated Hub + Satellite node states and unified financial summary."""
        local_payload = self.get_node_telemetry_payload()
        local_node = ClusterNodeState(
            worker_name=local_payload.worker_name,
            url=None,
            platform=local_payload.platform,
            role=local_payload.role,
            online=True,
            status=local_payload.status,
            last_seen_at=local_payload.recorded_at,
            telemetry=local_payload,
        )
        nodes = [local_node, *self.state.satellite_nodes]

        combined_cpu = sum(
            n.telemetry.cpu_hashrate_hs for n in nodes if n.online and n.telemetry is not None
        )
        combined_igpu = sum(
            n.telemetry.igpu_hashrate_hs for n in nodes if n.online and n.telemetry is not None
        )
        ps = self.state.pool_stats
        unpaid = ps.unpaid_balance if ps else 0.0
        threshold = ps.payout_threshold if ps else self.settings.pool.payout_threshold
        progress = (
            min(100.0, round((unpaid / threshold) * 100.0, 2))
            if threshold > 0
            else 0.0
        )
        rew_24h = ps.rewarded_24h if ps else 0.0
        financial = ConsolidatedFinancialSummary(
            provider=ps.provider if ps else self.settings.pool.provider,
            coin=ps.coin if ps else self.settings.pool.coin,
            network=(
                (ps.network or self.settings.pool.network)
                if ps
                else self.settings.pool.network
            ),
            unpaid_balance=unpaid,
            payout_threshold=threshold,
            payout_progress_pct=progress,
            paid_total=ps.paid_total if ps else 0.0,
            rewarded_24h=rew_24h,
            rewarded_7d=ps.rewarded_7d if ps else 0.0,
            rewarded_30d=ps.rewarded_30d if ps else 0.0,
            estimated_daily_coin=rew_24h,
            estimated_monthly_coin=round(rew_24h * 30.0, 8),
            combined_cpu_hashrate_hs=combined_cpu,
            combined_igpu_hashrate_hs=combined_igpu,
            combined_total_hashrate_hs=combined_cpu + combined_igpu,
            recent_payouts=self.ledger.get_payout_events(limit=10),
        )
        return {
            "role": self.role,
            "nodes": [n.model_dump() for n in nodes],
            "financial": financial.model_dump(),
        }

    async def reconcile_payouts(self, now: float | None = None) -> None:
        """Fetch pool payouts and reconcile them against Binance deposit history."""
        if self.role == "satellite":
            return
        ts = now if now is not None else time.monotonic()
        try:
            payouts = await self.pool.fetch_payouts(
                self.settings.pool.coin, self.settings.pool.address
            )
        except Exception as exc:
            logger.warning("Pool payout fetch failed: %s", exc)
            return

        exchange_by_txid: dict[str, tuple[int, str]] = {}
        if (
            self.binance is not None
            and self.settings.exchange.enabled
            and self.settings.exchange.destination == "binance"
        ):
            try:
                deposits = await self.binance.fetch_recent_deposits(coin=self.settings.pool.coin)
                for dep in deposits:
                    exchange_by_txid[dep.tx_id] = (dep.status, dep.status_label)
            except Exception as exc:
                logger.warning("Binance deposit history fetch failed: %s", exc)

        existing = {row["txid"]: row["status"] for row in self.ledger.get_payout_events(limit=200)}

        for payout in payouts:
            prev_status = existing.get(payout.txid)
            ex_info = exchange_by_txid.get(payout.txid)
            if ex_info is not None:
                code, _ = ex_info
                status = "credited" if code in {1, 6} else "exchange_pending"
            else:
                code = None
                status = "pool_sent"

            self.ledger.upsert_payout_event(
                txid=payout.txid,
                pool_provider=self.settings.pool.provider,
                coin=payout.coin,
                network=self.settings.pool.network,
                amount=payout.amount,
                status=status,
                exchange_status_code=code,
            )

            if prev_status != status and status in {"pool_sent", "credited"}:
                await self.notifier.send(
                    f"Payout {status.upper()}",
                    f"{payout.amount} {payout.coin} (tx={payout.txid[:16]}...)",
                    severity="info",
                    dedup_key=f"payout:{payout.txid}:{status}",
                    now=ts,
                )

        self.state.last_reconcile_at = time.time()

    async def push_oci_telemetry(self) -> None:
        """Push sanitized status telemetry to remote OCI control-plane over HTTPS."""
        if not self.oci_token:
            return
        client = self._http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(self.settings.oci_push.timeout_seconds)
        )
        close_after = self._http_client is None
        url = self.settings.oci_push.url.rstrip("/") + "/api/v1/telemetry/ingest"
        payload = {
            "worker": self.settings.miner.worker_name,
            "profile": self.settings.profile.name,
            "snapshot": self.state.to_dict(),
        }
        try:
            resp = await client.post(
                url,
                json=payload,
                headers={"Authorization": f"Bearer {self.oci_token}"},
            )
            resp.raise_for_status()
            self.state.last_oci_push_at = time.time()
        except Exception as exc:
            logger.warning("OCI telemetry push failed: %s", exc)
        finally:
            if close_after:
                await client.aclose()

    async def run_forever(self) -> None:
        """Run pre-flight validation and loop until stop is requested."""
        await self.preflight()
        self.state.running = True
        try:
            while not self._stop_event.is_set():
                await self.step()
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(),
                        timeout=self.settings.thermal.poll_interval_seconds,
                    )
                except TimeoutError:
                    pass
        finally:
            self.state.running = False
            await self.miner.stop()
            if self.igpu_miner is not None:
                await self.igpu_miner.stop()
            if self.display_ctrl is not None and not self.settings.profile.dry_run:
                self.display_ctrl.set_prevent_sleep(False)
            await self.pool.aclose()
            if self.binance is not None:
                await self.binance.aclose()
            if self.satellite_poller is not None:
                await self.satellite_poller.aclose()
            if self._owns_client and self._http_client is not None:
                await self._http_client.aclose()
