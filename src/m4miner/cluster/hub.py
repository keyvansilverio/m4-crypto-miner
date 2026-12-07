"""Hub-side concurrent SatellitePoller using httpx.AsyncClient with offline fallback."""

from __future__ import annotations

import asyncio
import logging
import time

import httpx

from m4miner.cluster.models import ClusterNodeState, NodeTelemetryPayload

logger = logging.getLogger(__name__)


class SatellitePoller:
    """Poll configured Satellite nodes concurrently with graceful offline degradation."""

    def __init__(
        self,
        nodes: list[str],
        *,
        node_token: str | None = None,
        timeout_seconds: float = 2.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.nodes = [u.strip().rstrip("/") for u in nodes if u.strip()]
        self.node_token = node_token
        self.timeout_seconds = timeout_seconds
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
        )
        self._states: dict[str, ClusterNodeState] = {
            url: ClusterNodeState(
                worker_name=self._fallback_name(url, idx),
                url=url,
                online=False,
                status="offline",
            )
            for idx, url in enumerate(self.nodes)
        }

    @staticmethod
    def _fallback_name(url: str, idx: int) -> str:
        host = url.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
        return host or f"satellite_{idx + 1}"

    def _headers(self) -> dict[str, str]:
        if self.node_token:
            return {"X-Node-Token": self.node_token}
        return {}

    async def _poll_one(self, url: str) -> ClusterNodeState:
        prev = self._states[url]
        endpoint = f"{url}/telemetry"
        try:
            resp = await self._client.get(
                endpoint,
                headers=self._headers(),
                timeout=self.timeout_seconds,
            )
            resp.raise_for_status()
            payload = NodeTelemetryPayload.model_validate(resp.json())
            seen_at = payload.recorded_at or time.time()
            state = ClusterNodeState(
                worker_name=payload.worker_name,
                url=url,
                platform=payload.platform,
                role=payload.role,
                online=True,
                status=payload.status,
                last_seen_at=seen_at,
                last_error=None,
                telemetry=payload,
            )
        except Exception as exc:
            logger.debug("Satellite %s poll failed: %s", url, exc)
            state = ClusterNodeState(
                worker_name=prev.worker_name,
                url=url,
                platform=prev.platform,
                role=prev.role,
                online=False,
                status="offline",
                last_seen_at=prev.last_seen_at,
                last_error=type(exc).__name__,
                telemetry=None,
            )
        self._states[url] = state
        return state

    async def poll_all(self) -> list[ClusterNodeState]:
        """Concurrently poll all Satellite nodes; never raises on individual node failure."""
        if not self.nodes:
            return []
        results = await asyncio.gather(
            *(self._poll_one(url) for url in self.nodes),
            return_exceptions=True,
        )
        states: list[ClusterNodeState] = []
        for idx, res in enumerate(results):
            if isinstance(res, ClusterNodeState):
                states.append(res)
            else:
                url = self.nodes[idx]
                states.append(self._states[url])
        return states

    def get_states(self) -> list[ClusterNodeState]:
        """Return latest cached states in configured node order."""
        return [self._states[url] for url in self.nodes]

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
