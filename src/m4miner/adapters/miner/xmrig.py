"""XMRig subprocess + HTTP API adapter and SimulatedMinerAdapter for dry-runs/tests."""

from __future__ import annotations

import asyncio
import logging
import secrets
import subprocess  # nosec B404
import sys
import time
from typing import Any

import httpx

from m4miner.adapters.miner.base import MinerAdapter, MinerStatus
from m4miner.config import MinerConfig, PoolConfig

logger = logging.getLogger(__name__)


def build_pool_credentials(pool: PoolConfig, worker_name: str) -> tuple[str, str]:
    """Build pool-specific Stratum user and password strings."""
    if pool.provider == "unmineable":
        user = f"{pool.coin}:{pool.address}.{worker_name}"
        if pool.memo:
            user = f"{pool.coin}:{pool.address}:{pool.memo}.{worker_name}"
        if pool.referral_code:
            user = f"{user}#{pool.referral_code.lstrip('#')}"
        password = pool.password or "x"
        return user, password

    if pool.provider == "zergpool":
        user = pool.address
        password = pool.password or f"c={pool.coin},ID={worker_name}"
        return user, password

    user = f"{pool.address}.{worker_name}" if worker_name else pool.address
    password = pool.password or worker_name or "x"
    return user, password


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class XMRigAdapter(MinerAdapter):
    """Manage a local XMRig process and its loopback HTTP JSON-RPC API."""

    def __init__(
        self,
        miner_config: MinerConfig,
        pool_config: PoolConfig,
        api_token: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        no_msr: bool | None = None,
        cpu_affinity: str | None = None,
    ) -> None:
        self.miner_config = miner_config
        self.pool_config = pool_config
        self.api_token = api_token or secrets.token_urlsafe(24)
        self.threads = miner_config.threads
        self._max_threads = max(10, miner_config.threads)
        self.no_msr = miner_config.no_msr if no_msr is None else no_msr
        self.cpu_affinity = (
            miner_config.cpu_affinity if cpu_affinity is None else cpu_affinity
        )
        self._process: asyncio.subprocess.Process | None = None
        self._paused = False
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=f"http://{miner_config.http_host}:{miner_config.http_port}",
            timeout=httpx.Timeout(5.0),
        )
        self._lock = asyncio.Lock()

    def _build_command(self) -> list[str]:
        user, password = build_pool_credentials(
            self.pool_config, self.miner_config.worker_name
        )
        cmd = [
            self.miner_config.binary_path,
            "--url",
            self.pool_config.url,
            "--user",
            user,
            "--pass",
            password,
            "--algo",
            self.miner_config.algorithm,
            "--threads",
            str(self.threads),
            "--donate-level",
            str(self.miner_config.donate_level),
            "--http-host",
            self.miner_config.http_host,
            "--http-port",
            str(self.miner_config.http_port),
            "--http-no-restricted",
            "--no-color",
        ]
        if self.miner_config.max_threads_hint is not None:
            cmd.extend(["--cpu-max-threads-hint", str(self.miner_config.max_threads_hint)])
        if self.pool_config.tls or self.pool_config.url.startswith("stratum+ssl://"):
            cmd.append("--tls")
        if self.api_token:
            cmd.extend(["--http-access-token", self.api_token])
        if self.no_msr:
            cmd.append("--no-msr")
        if self.cpu_affinity:
            cmd.extend(["--cpu-affinity", self.cpu_affinity])
        if self.miner_config.extra_args:
            cmd.extend(self.miner_config.extra_args)
        return cmd

    def _spawn_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        return kwargs

    def _auth_headers(self) -> dict[str, str]:
        if self.api_token:
            return {"Authorization": f"Bearer {self.api_token}"}
        return {}

    async def is_running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    async def start(self) -> None:
        async with self._lock:
            if await self.is_running():
                return
            cmd = self._build_command()
            logger.info(
                "Starting XMRig (%s) with %d threads on %s",
                self.miner_config.algorithm,
                self.threads,
                self.pool_config.provider,
            )
            self._process = await asyncio.create_subprocess_exec(
                *cmd,
                **self._spawn_kwargs(),
            )
            self._paused = False

    async def stop(self) -> None:
        async with self._lock:
            await self._stop_unlocked()

    async def _stop_unlocked(self) -> None:
        proc = self._process
        if proc is None:
            return
        if proc.returncode is None:
            logger.info("Stopping XMRig process (pid=%s)", proc.pid)
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=10.0)
            except TimeoutError:
                logger.warning("XMRig did not exit on SIGTERM; killing pid=%s", proc.pid)
                proc.kill()
                await proc.wait()
        self._process = None
        self._paused = False

    async def _rpc_call(self, method: str) -> dict[str, Any]:
        payload = {"id": 1, "jsonrpc": "2.0", "method": method}
        resp = await self._client.post(
            "/json_rpc",
            json=payload,
            headers=self._auth_headers(),
        )
        resp.raise_for_status()
        data = resp.json()
        if "error" in data and data["error"]:
            raise RuntimeError(f"XMRig JSON-RPC error for {method}: {data['error']}")
        return data

    async def pause(self) -> None:
        if not await self.is_running():
            self._paused = True
            return
        await self._rpc_call("pause")
        self._paused = True
        logger.info("Paused XMRig hashing via JSON-RPC")

    async def resume(self) -> None:
        if not await self.is_running():
            await self.start()
            return
        await self._rpc_call("resume")
        self._paused = False
        logger.info("Resumed XMRig hashing via JSON-RPC")

    async def set_threads(self, threads: int) -> None:
        if not 1 <= threads <= self._max_threads:
            raise ValueError(
                f"threads must be between 1 and {self._max_threads}, got {threads}"
            )
        if threads == self.threads:
            return
        async with self._lock:
            was_running = await self.is_running()
            self.threads = threads
            if was_running:
                logger.info("Reconfiguring XMRig threads to %d via clean restart", threads)
                await self._stop_unlocked()
                cmd = self._build_command()
                self._process = await asyncio.create_subprocess_exec(
                    *cmd,
                    **self._spawn_kwargs(),
                )
                self._paused = False

    async def get_status(self) -> MinerStatus:
        running = await self.is_running()
        if not running:
            return MinerStatus(
                running=False,
                paused=self._paused,
                threads=self.threads,
                algorithm=self.miner_config.algorithm,
            )

        try:
            resp = await self._client.get("/2/summary", headers=self._auth_headers())
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            logger.debug("XMRig HTTP summary unavailable yet: %s", exc)
            return MinerStatus(
                running=running,
                paused=self._paused,
                threads=self.threads,
                algorithm=self.miner_config.algorithm,
            )

        hashrate_block = data.get("hashrate") or {}
        totals = hashrate_block.get("total") or [0.0, 0.0, 0.0]
        hs_10s = _safe_float(totals[0] if len(totals) > 0 else 0.0)
        hs_1m = _safe_float(totals[1] if len(totals) > 1 else hs_10s)
        hs_15m = _safe_float(totals[2] if len(totals) > 2 else hs_1m)

        results = data.get("results") or {}
        accepted = _safe_int(results.get("shares_good"))
        total_shares = _safe_int(results.get("shares_total"))
        rejected = max(0, total_shares - accepted)

        paused = bool(data.get("paused", self._paused))
        self._paused = paused
        threads = _safe_int(
            len(hashrate_block.get("threads") or []) or data.get("cpu", {}).get("threads"),
            default=self.threads,
        )

        return MinerStatus(
            running=True,
            paused=paused,
            hashrate_hs=hs_10s,
            hashrate_1m_hs=hs_1m,
            hashrate_15m_hs=hs_15m,
            accepted_shares=accepted,
            rejected_shares=rejected,
            threads=threads or self.threads,
            uptime_seconds=_safe_float(data.get("uptime")),
            algorithm=str(data.get("algo") or self.miner_config.algorithm),
            raw=data,
        )

    async def aclose(self) -> None:
        await self.stop()
        if self._owns_client:
            await self._client.aclose()


class SimulatedMinerAdapter(MinerAdapter):
    """Deterministic in-memory miner adapter for dry-run mode and tests."""

    def __init__(
        self,
        threads: int = 4,
        algorithm: str = "rx/0",
        hashrate_per_pcore_hs: float = 1050.0,
    ) -> None:
        self.threads = threads
        self._max_threads = max(10, threads)
        self.algorithm = algorithm
        self.hashrate_per_pcore_hs = hashrate_per_pcore_hs
        self._running = False
        self._paused = False
        self._started_at: float | None = None
        self._accepted_shares = 0
        self._rejected_shares = 0
        self.simulate_reject_spike = False
        self.simulate_crash = False

    async def start(self) -> None:
        self.simulate_crash = False
        self._running = True
        self._paused = False
        if self._started_at is None:
            self._started_at = time.monotonic()

    async def stop(self) -> None:
        self._running = False
        self._paused = False
        self._started_at = None

    async def pause(self) -> None:
        self._paused = True

    async def resume(self) -> None:
        if not self._running:
            await self.start()
        self._paused = False

    async def set_threads(self, threads: int) -> None:
        if not 1 <= threads <= self._max_threads:
            raise ValueError(
                f"threads must be between 1 and {self._max_threads}, got {threads}"
            )
        self.threads = threads

    async def is_running(self) -> bool:
        if self.simulate_crash:
            self._running = False
        return self._running

    async def get_status(self) -> MinerStatus:
        running = await self.is_running()
        if not running:
            return MinerStatus(
                running=False,
                paused=self._paused,
                threads=self.threads,
                accepted_shares=self._accepted_shares,
                rejected_shares=self._rejected_shares,
                algorithm=self.algorithm,
            )

        if self._paused:
            hs = 0.0
        else:
            p_threads = min(self.threads, 4)
            e_threads = max(0, self.threads - 4)
            hs = p_threads * self.hashrate_per_pcore_hs + e_threads * (
                self.hashrate_per_pcore_hs * 0.25
            )
            if self.simulate_reject_spike:
                self._rejected_shares += 5
            else:
                self._accepted_shares += 1

        uptime = (time.monotonic() - self._started_at) if self._started_at else 0.0
        return MinerStatus(
            running=True,
            paused=self._paused,
            hashrate_hs=hs,
            hashrate_1m_hs=hs,
            hashrate_15m_hs=hs,
            accepted_shares=self._accepted_shares,
            rejected_shares=self._rejected_shares,
            threads=self.threads,
            uptime_seconds=uptime,
            algorithm=self.algorithm,
        )
