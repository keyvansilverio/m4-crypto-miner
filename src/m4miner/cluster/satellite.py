"""Lightweight hardened FastAPI Satellite server (port 8788) for remote node telemetry."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse

from m4miner.cluster.models import NodeTelemetryPayload
from m4miner.security.http import (
    MAX_BODY_BYTES,
    BodySizeLimitMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
)

if TYPE_CHECKING:
    from m4miner.core.orchestrator import Orchestrator


def create_satellite_app(
    *,
    orchestrator: Orchestrator | None = None,
    telemetry_provider: Callable[[], NodeTelemetryPayload | dict[str, Any]] | None = None,
    node_token: str | None = None,
    app_env: str = "development",
    rate_limit_requests: int = 120,
    rate_limit_window_seconds: float = 60.0,
) -> FastAPI:
    """Create the Satellite FastAPI app exposing /health/live and X-Node-Token /telemetry."""
    is_prod = app_env.lower() == "production"
    app = FastAPI(
        title="Crypto Miner Satellite Node",
        version="0.1.0",
        docs_url=None if is_prod else "/docs",
        redoc_url=None if is_prod else "/redoc",
        openapi_url=None if is_prod else "/openapi.json",
    )

    app.add_middleware(BodySizeLimitMiddleware, max_bytes=MAX_BODY_BYTES)
    app.add_middleware(
        RateLimitMiddleware,
        max_requests=rate_limit_requests,
        window_seconds=rate_limit_window_seconds,
    )
    app.add_middleware(SecurityHeadersMiddleware)

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error"},
        )

    def verify_node_token(
        x_node_token: str | None = Header(default=None, alias="X-Node-Token"),
    ) -> None:
        if not node_token:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Satellite NODE_TOKEN is not configured",
            )
        if not x_node_token or not secrets.compare_digest(x_node_token, node_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid X-Node-Token",
            )

    @app.get("/health/live")
    async def health_live() -> dict[str, str]:
        return {"status": "alive", "role": "satellite"}

    @app.get("/telemetry", dependencies=[Depends(verify_node_token)])
    async def get_telemetry() -> dict[str, Any]:
        if telemetry_provider is not None:
            raw = telemetry_provider()
            if isinstance(raw, NodeTelemetryPayload):
                return raw.model_dump()
            return NodeTelemetryPayload.model_validate(raw).model_dump()
        if orchestrator is not None:
            return orchestrator.get_node_telemetry_payload().model_dump()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Satellite telemetry provider unavailable",
        )

    return app
