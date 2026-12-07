"""Main asyncio orchestration loop with pre-flight checks, watchdogs, and reconciliation."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from m4miner.adapters.exchange.binance import BinanceClient
from m4miner.adapters.miner.base import MinerAdapter, MinerStatus
from m4miner.adapters.pool.base import PoolAdapter, PoolStats
from m4miner.adapters.telemetry.macos import HardwareMetrics, TelemetryProvider
from m4miner.config import AppSettings
from m4miner.core.ledger import Ledger
from m4miner.core.thermal import Scheduler, ThermalController, ThermalState
from m4miner.observability.notifiers import CompositeNotifier

logger = logging.getLogger(__name__)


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
    hardware: HardwareMetrics | None = None
    pool_stats: PoolStats | None = None
    consecutive_failures: int = 0
    last_error: str | None = None
    last_reconcile_at: float | None = None
    last_oci_push_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        ms = self.miner_status
        hw = self.hardware
        ps = self.pool_stats
        return {
            "started_at": self.started_at,
            "running": self.running,
            "manual_pause": self.manual_pause,
            "thermal_state": self.thermal_state,
            "schedule_allowed": self.schedule_allowed,
            "schedule_reason": self.schedule_reason,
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
            "hardware": (
                {
                    "cpu_temp_c": hw.cpu_temp_c,
                    "gpu_temp_c": hw.gpu_temp_c,
                    "soc_temp_c": hw.soc_temp_c,
                    "cpu_power_watts": hw.cpu_power_watts,
                    "gpu_power_watts": hw.gpu_power_watts,
                    "package_power_watts": hw.package_power_watts,
                    "cpu_speed_limit_pct": hw.cpu_speed_limit_pct,
                    "thermal_throttling": hw.thermal_throttling,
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
                    "network": ps.network or self.settings.pool.network,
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
        }


class Orchestrator:
    """Async control loop coordinating mining, thermal safety, pool sync, and Binance checks."""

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
    ) -> None:
        self.settings = settings
        self.miner = miner
        self.telemetry = telemetry
        self.pool = pool
        self.ledger = ledger
        self.binance = binance
        self.notifier = notifier or CompositeNotifier(
            cooldown_seconds=settings.notifications.cooldown_seconds
        )
        self.oci_token = oci_token
        self._owns_client = http_client is None
        self._http_client = http_client

        self.thermal = ThermalController(settings.thermal, settings.miner.threads)
        self.scheduler = Scheduler(settings.schedule)
        self.state = OrchestratorState()

        self._stop_event = asyncio.Event()
        self._last_pool_poll = 0.0
        self._last_reconcile = 0.0
        self._last_oci_push = 0.0
        self._last_unpaid_balance: float | None = None
        self._backoff_seconds = settings.watchdog.restart_backoff_initial_seconds
        self._last_thermal_state = ThermalState.NORMAL

    async def preflight(self) -> None:
        """Run strict Binance and configuration pre-flight checks before starting miner."""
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
                if decision.state in {ThermalState.THROTTLED, ThermalState.PAUSED}
                else "info"
            )
            self.ledger.record_audit_event(
                event_type="thermal_transition",
                severity=severity,
                message=(
                    f"Thermal state {self._last_thermal_state.value} -> "
                    f"{decision.state.value}: {decision.reason}"
                ),
                details={"soc_temp_c": metrics.soc_temp_c, "watts": metrics.package_power_watts},
            )
            if decision.state in {ThermalState.THROTTLED, ThermalState.PAUSED}:
                await self.notifier.send(
                    f"Thermal {decision.state.value}",
                    decision.reason,
                    severity=severity,
                    dedup_key=f"thermal:{decision.state.value}",
                    now=now,
                )
            self._last_thermal_state = decision.state

        sched_ok, sched_reason = self.scheduler.should_mine(load_avg_1m=metrics.load_avg_1m)
        self.state.schedule_allowed = sched_ok
        self.state.schedule_reason = sched_reason

        should_pause = self.state.manual_pause or decision.should_pause or not sched_ok

        # Miner supervision and backoff recovery
        if not should_pause:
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

        if should_pause:
            if status.running and not status.paused:
                await self.miner.pause()
                status = await self.miner.get_status()
                self.state.miner_status = status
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

        # Pool stats poll + auto-payout balance-drop detection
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

        # Pool -> Binance deposit reconciliation
        reconcile_interval = self.settings.exchange.reconcile_interval_seconds
        if (
            payout_drop_detected
            or (now - self._last_reconcile) >= reconcile_interval
            or self._last_reconcile == 0.0
        ):
            self._last_reconcile = now
            await self.reconcile_payouts(now=now)

        # Record telemetry sample in SQLite ledger
        unpaid = self.state.pool_stats.unpaid_balance if self.state.pool_stats else 0.0
        self.ledger.record_telemetry(
            hashrate_hs=status.hashrate_hs,
            threads=status.threads,
            cpu_temp_c=metrics.cpu_temp_c,
            gpu_temp_c=metrics.gpu_temp_c,
            package_power_watts=metrics.package_power_watts,
            thermal_state=decision.state.value,
            cpu_speed_limit_pct=metrics.cpu_speed_limit_pct,
            thermal_throttling=metrics.thermal_throttling,
            accepted_shares=status.accepted_shares,
            rejected_shares=status.rejected_shares,
            unpaid_balance=unpaid,
        )

        # Optional OCI control-plane telemetry push
        if self.settings.oci_push.enabled and (
            (now - self._last_oci_push) >= self.settings.oci_push.push_interval_seconds
            or self._last_oci_push == 0.0
        ):
            self._last_oci_push = now
            await self.push_oci_telemetry()

    async def reconcile_payouts(self, now: float | None = None) -> None:
        """Fetch pool payouts and reconcile them against Binance deposit history."""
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
            await self.pool.aclose()
            if self.binance is not None:
                await self.binance.aclose()
            if self._owns_client and self._http_client is not None:
                await self._http_client.aclose()
