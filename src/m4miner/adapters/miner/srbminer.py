"""SRBMiner-MULTI subprocess + JSON API adapter for AMD Radeon 780M iGPU and simulator."""

from __future__ import annotations

import asyncio
import logging
import subprocess  # nosec B404
import sys
import time
from typing import Any

import httpx

from m4miner.adapters.miner.base import MinerAdapter, MinerStatus
from m4miner.adapters.miner.xmrig import build_pool_credentials
from m4miner.config import PoolConfig

logger = logging.getLogger(__name__)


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


def _extract_srbminer_metrics(
    data: dict[str, Any], default_algo: str
) -> tuple[float, int, int, float, str]:
    """Parse SRBMiner-MULTI JSON API payload across known schema variants."""
    algos = data.get("algorithms")
    hashrate = 0.0
    accepted = 0
    rejected = 0
    algo_name = default_algo

    if isinstance(algos, list) and algos:
        first = algos[0] if isinstance(algos[0], dict) else {}
        algo_name = str(first.get("name") or default_algo)
        hr_block = first.get("hashrate") or {}
        if isinstance(hr_block, dict):
            gpu_hr = hr_block.get("gpu")
            if isinstance(gpu_hr, dict):
                hashrate = _safe_float(gpu_hr.get("total"))
            else:
                hashrate = _safe_float(hr_block.get("total") or hr_block.get("1min"))
        else:
            hashrate = _safe_float(hr_block)
        shares = first.get("shares") or {}
        if isinstance(shares, dict):
            accepted = _safe_int(shares.get("accepted"))
            rejected = _safe_int(shares.get("rejected"))
    else:
        hashrate = _safe_float(
            data.get("hashrate_total")
            or data.get("total_hashrate")
            or data.get("hashrate")
        )
        shares = data.get("shares") or {}
        if isinstance(shares, dict):
            accepted = _safe_int(shares.get("accepted"))
            rejected = _safe_int(shares.get("rejected"))

    uptime = _safe_float(data.get("mining_time") or data.get("uptime"))
    return hashrate, accepted, rejected, uptime, algo_name


class SRBMinerAdapter(MinerAdapter):
    """Manage SRBMiner-MULTI (--disable-cpu) for AMD Radeon 780M iGPU mining."""

    def __init__(
        self,
        pool_config: PoolConfig,
        *,
        binary_path: str = "SRBMiner-MULTI.exe",
        worker_name: str = "aokzoe_a1_pro",
        algorithm: str = "autolykos2",
        pool_url: str = "stratum+ssl://autolykos.unmineable.com:4444",
        api_host: str = "127.0.0.1",
        api_port: int = 21550,
        extra_args: list[str] | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if api_host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("SRBMiner API must bind to loopback only")
        self.binary_path = binary_path
        self.pool_config = pool_config
        self.worker_name = worker_name
        self.algorithm = algorithm
        self.pool_url = pool_url
        self.api_host = api_host
        self.api_port = api_port
        self.extra_args = list(extra_args or [])
        self._process: asyncio.subprocess.Process | None = None
        self._paused = False
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=f"http://{api_host}:{api_port}",
            timeout=httpx.Timeout(5.0),
        )
        self._lock = asyncio.Lock()

    def _build_command(self) -> list[str]:
        wallet, password = build_pool_credentials(self.pool_config, self.worker_name)
        cmd = [
            self.binary_path,
            "--algorithm",
            self.algorithm,
            "--disable-cpu",
            "--pool",
            self.pool_url,
            "--wallet",
            wallet,
            "--password",
            password,
            "--api-enable",
            "--api-port",
            str(self.api_port),
            "--api-rig-name",
            self.worker_name,
        ]
        if self.pool_config.tls or self.pool_url.startswith("stratum+ssl://"):
            cmd.extend(["--tls", "true"])
        if self.extra_args:
            cmd.extend(self.extra_args)
        return cmd

    def _spawn_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        return kwargs

    async def is_running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    async def start(self) -> None:
        async with self._lock:
            if await self.is_running():
                return
            cmd = self._build_command()
            logger.info(
                "Starting SRBMiner-MULTI (%s) for iGPU on %s",
                self.algorithm,
                self.pool_url,
            )
            self._process = await asyncio.create_subprocess_exec(*cmd, **self._spawn_kwargs())
            self._paused = False

    async def stop(self) -> None:
        async with self._lock:
            await self._stop_unlocked()

    async def _stop_unlocked(self) -> None:
        proc = self._process
        if proc is None:
            return
        if proc.returncode is None:
            logger.info("Stopping SRBMiner-MULTI (pid=%s)", proc.pid)
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=10.0)
            except TimeoutError:
                proc.kill()
                await proc.wait()
        self._process = None

    async def pause(self) -> None:
        """Pause iGPU mining cleanly by stopping the GPU process while tracking paused state."""
        async with self._lock:
            await self._stop_unlocked()
            self._paused = True

    async def resume(self) -> None:
        self._paused = False
        if not await self.is_running():
            await self.start()

    async def set_threads(self, threads: int) -> None:
        """iGPU miner uses OpenCL CUs; thread count is a no-op."""
        return None

    async def get_status(self) -> MinerStatus:
        running = await self.is_running()
        if not running:
            return MinerStatus(
                running=False,
                paused=self._paused,
                threads=0,
                algorithm=self.algorithm,
            )
        try:
            resp = await self._client.get("/")
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            logger.debug("SRBMiner HTTP API unavailable yet: %s", exc)
            return MinerStatus(
                running=True,
                paused=self._paused,
                threads=0,
                algorithm=self.algorithm,
            )

        hs, accepted, rejected, uptime, algo = _extract_srbminer_metrics(data, self.algorithm)
        return MinerStatus(
            running=True,
            paused=self._paused,
            hashrate_hs=hs,
            hashrate_1m_hs=hs,
            hashrate_15m_hs=hs,
            accepted_shares=accepted,
            rejected_shares=rejected,
            threads=0,
            uptime_seconds=uptime,
            algorithm=algo,
            raw=data if isinstance(data, dict) else {},
        )

    async def aclose(self) -> None:
        await self.stop()
        if self._owns_client:
            await self._client.aclose()


class SimulatedIGPUMinerAdapter(MinerAdapter):
    """Deterministic in-memory iGPU miner adapter for dry-runs and tests."""

    def __init__(
        self,
        algorithm: str = "autolykos2",
        hashrate_hs: float = 28_000_000.0,
    ) -> None:
        self.algorithm = algorithm
        self.base_hashrate_hs = hashrate_hs
        self._running = False
        self._paused = False
        self._started_at: float | None = None
        self._accepted_shares = 0
        self._rejected_shares = 0

    async def start(self) -> None:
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
        return None

    async def is_running(self) -> bool:
        return self._running

    async def get_status(self) -> MinerStatus:
        if not self._running:
            return MinerStatus(
                running=False,
                paused=self._paused,
                threads=0,
                accepted_shares=self._accepted_shares,
                rejected_shares=self._rejected_shares,
                algorithm=self.algorithm,
            )
        hs = 0.0 if self._paused else self.base_hashrate_hs
        if not self._paused:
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
            threads=0,
            uptime_seconds=uptime,
            algorithm=self.algorithm,
        )
