"""Hardened FastAPI dashboard and OCI control-plane ingestion API."""

from __future__ import annotations

import html
import secrets
import time
from collections import defaultdict, deque
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.middleware.base import BaseHTTPMiddleware

from m4miner.core.ledger import Ledger

if TYPE_CHECKING:
    from m4miner.core.orchestrator import Orchestrator

MAX_BODY_BYTES = 1 * 1024 * 1024  # 1 MiB


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    """Reject HTTP requests larger than max_bytes with HTTP 413."""

    def __init__(self, app: Any, max_bytes: int = MAX_BODY_BYTES) -> None:
        super().__init__(app)
        self.max_bytes = max_bytes

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > self.max_bytes:
                    return JSONResponse(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        content={"detail": "Request body exceeds 1 MiB limit"},
                    )
            except ValueError:
                return JSONResponse(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    content={"detail": "Invalid Content-Length header"},
                )

        body = await request.body()
        if len(body) > self.max_bytes:
            return JSONResponse(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                content={"detail": "Request body exceeds 1 MiB limit"},
            )
        return await call_next(request)


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Simple per-client sliding-window rate limiter returning HTTP 429 + Retry-After."""

    def __init__(
        self,
        app: Any,
        max_requests: int = 120,
        window_seconds: float = 60.0,
    ) -> None:
        super().__init__(app)
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        if request.url.path == "/health/live":
            return await call_next(request)

        client_ip = request.client.host if request.client else "unknown"
        now = time.monotonic()
        cutoff = now - self.window_seconds
        bucket = self._hits[client_ip]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()

        if len(bucket) >= self.max_requests:
            retry_after = max(1, int(self.window_seconds - (now - bucket[0])) + 1)
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={"detail": "Rate limit exceeded"},
                headers={"Retry-After": str(retry_after)},
            )

        bucket.append(now)
        return await call_next(request)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach hardened HTTP security headers to every response."""

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        response = await call_next(request)
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'none'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        )
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response


class TelemetryIngestPayload(BaseModel):
    """Sanitized remote telemetry payload pushed from Mac Mini M4 to OCI control-plane."""

    worker: str = Field(min_length=1, max_length=64)
    profile: str = Field(default="default", max_length=64)
    snapshot: dict[str, Any] = Field(default_factory=dict)


def _render_dashboard_html(
    snapshot: dict[str, Any],
    summary: dict[str, Any],
    recent_payouts: list[dict[str, Any]] | None = None,
) -> str:
    miner = snapshot.get("miner") or {}
    hw = snapshot.get("hardware") or {}
    pool = snapshot.get("pool") or {}

    worker_name = html.escape(str(snapshot.get("worker") or "mac-mini-m4"))
    thermal_state = html.escape(str(snapshot.get("thermal_state") or "UNKNOWN"))
    running_badge = (
        "RUNNING" if miner.get("running") and not miner.get("paused") else "PAUSED/STOPPED"
    )
    hashrate = float(miner.get("hashrate_hs") or 0.0)
    threads = int(miner.get("threads") or 0)
    cpu_temp = hw.get("cpu_temp_c")
    pkg_watts = hw.get("package_power_watts")
    unpaid = float(pool.get("unpaid_balance") or 0.0)
    threshold = float(pool.get("payout_threshold") or 0.0)
    progress_pct = float(
        pool.get("payout_progress_pct")
        if pool.get("payout_progress_pct") is not None
        else (min(100.0, round((unpaid / threshold) * 100.0, 2)) if threshold > 0 else 0.0)
    )
    progress_pct = max(0.0, min(100.0, progress_pct))
    coin = html.escape(str(pool.get("coin") or "-"))
    samples = int(summary.get("telemetry_samples") or 0)

    temp_str = f"{float(cpu_temp):.1f} °C" if cpu_temp is not None else "N/A"
    watts_str = f"{float(pkg_watts):.1f} W" if pkg_watts is not None else "N/A"
    eff_str = (
        f"{hashrate / float(pkg_watts):.1f} H/s/W"
        if pkg_watts and float(pkg_watts) > 0
        else "N/A"
    )
    payout_rows_html = ""
    for row in recent_payouts or []:
        r_coin = html.escape(str(row.get("coin") or "-"))
        r_net = html.escape(str(row.get("network") or "-"))
        r_amt = f"{float(row.get('amount') or 0.0):.6f}"
        r_status = html.escape(str(row.get("status") or "-"))
        r_txid = html.escape(str(row.get("txid") or "-"))
        r_seen = html.escape(str(row.get("first_seen_at") or "-"))
        payout_rows_html += (
            f"<tr><td>{r_coin}/{r_net}</td><td>{r_amt}</td>"
            f"<td>{r_status}</td><td><code>{r_txid}</code></td><td>{r_seen}</td></tr>"
        )
    if not payout_rows_html:
        payout_rows_html = (
            '<tr><td colspan="5" style="color:#94a3b8">No conciliated payouts recorded yet.'
            "</td></tr>"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta http-equiv="refresh" content="15" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>M4 Crypto Miner Control Plane</title>
    <style>
      body {{
        font-family: -apple-system, BlinkMacSystemFont, sans-serif;
        background: #0f172a;
        color: #e2e8f0;
        margin: 2rem;
      }}
      h1 {{ font-size: 1.5rem; margin-bottom: 0.25rem; }}
      h2 {{ font-size: 1.1rem; margin-top: 2rem; margin-bottom: 0.75rem; }}
      .sub {{ color: #94a3b8; margin-bottom: 1.5rem; font-size: 0.9rem; }}
      .grid {{
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
        gap: 1rem;
      }}
      .card {{
        background: #1e293b;
        border: 1px solid #334155;
        border-radius: 10px;
        padding: 1rem;
      }}
      .label {{ font-size: 0.75rem; text-transform: uppercase; color: #94a3b8; }}
      .val {{ font-size: 1.4rem; font-weight: 700; margin-top: 0.35rem; }}
      .bar {{ background: #0f172a; border-radius: 6px; height: 8px; margin-top: 0.5rem; }}
      .bar-fill {{ background: #22c55e; height: 8px; border-radius: 6px; }}
      table {{
        width: 100%;
        border-collapse: collapse;
        background: #1e293b;
        border: 1px solid #334155;
        border-radius: 10px;
        overflow: hidden;
      }}
      th, td {{
        padding: 0.65rem 0.85rem;
        text-align: left;
        border-bottom: 1px solid #334155;
        font-size: 0.875rem;
      }}
      th {{ color: #94a3b8; font-weight: 600; }}
    </style>
  </head>
  <body>
    <h1>M4 Crypto Miner — {worker_name}</h1>
    <div class="sub">Control-Plane Observability (Auto-refreshes every 15s)</div>
    <div class="grid">
      <div class="card">
        <div class="label">Miner State</div>
        <div class="val">{html.escape(running_badge)}</div>
      </div>
      <div class="card">
        <div class="label">Hashrate</div>
        <div class="val">{hashrate:,.1f} H/s ({threads}T)</div>
      </div>
      <div class="card">
        <div class="label">Thermal State</div>
        <div class="val">{thermal_state}</div>
      </div>
      <div class="card">
        <div class="label">SoC Temp / Power</div>
        <div class="val">{html.escape(temp_str)} / {html.escape(watts_str)}</div>
      </div>
      <div class="card">
        <div class="label">Efficiency</div>
        <div class="val">{html.escape(eff_str)}</div>
      </div>
      <div class="card">
        <div class="label">Pool Unpaid ({coin})</div>
        <div class="val">{unpaid:.6f} / {threshold:.6f} ({progress_pct:.1f}%)</div>
        <div class="bar"><div class="bar-fill" style="width: {progress_pct:.1f}%"></div></div>
      </div>
      <div class="card">
        <div class="label">Ledger Samples</div>
        <div class="val">{samples}</div>
      </div>
    </div>
    <h2>Conciliated Payouts (Pool -> Binance)</h2>
    <table>
      <thead>
        <tr>
          <th>Coin / Network</th>
          <th>Amount</th>
          <th>Status</th>
          <th>TXID</th>
          <th>First Seen</th>
        </tr>
      </thead>
      <tbody>
        {payout_rows_html}
      </tbody>
    </table>
</body>
</html>"""


def create_app(
    *,
    ledger: Ledger,
    orchestrator: Orchestrator | None = None,
    control_plane_token: str | None = None,
    app_env: str = "development",
    rate_limit_requests: int = 120,
    rate_limit_window_seconds: float = 60.0,
) -> FastAPI:
    """Create a hardened FastAPI instance for local dashboard or OCI control-plane."""
    is_prod = app_env.lower() == "production"
    app = FastAPI(
        title="M4 Crypto Miner Control Plane",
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

    state_store: dict[str, Any] = {
        "remote_snapshot": None,
        "remote_control_command": "run",
        "last_ingest_at": None,
    }

    def verify_bearer(authorization: str | None = Header(default=None)) -> None:
        if not control_plane_token:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Control-plane bearer token is not configured",
            )
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or malformed Bearer token",
            )
        provided = authorization[7:]
        if not secrets.compare_digest(provided, control_plane_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Bearer token",
            )

    def _current_snapshot() -> dict[str, Any]:
        if orchestrator is not None:
            snap = orchestrator.state.to_dict()
            snap["worker"] = orchestrator.settings.miner.worker_name
            return snap
        if state_store["remote_snapshot"] is not None:
            return dict(state_store["remote_snapshot"])
        summary = ledger.get_summary()
        latest = summary.get("latest_telemetry") or {}
        return {
            "worker": "mac-mini-m4",
            "thermal_state": latest.get("thermal_state", "UNKNOWN"),
            "miner": {
                "running": False,
                "paused": False,
                "hashrate_hs": latest.get("hashrate_hs", 0.0),
                "threads": latest.get("threads", 0),
                "accepted_shares": latest.get("accepted_shares", 0),
                "rejected_shares": latest.get("rejected_shares", 0),
            },
            "hardware": {
                "cpu_temp_c": latest.get("cpu_temp_c"),
                "gpu_temp_c": latest.get("gpu_temp_c"),
                "package_power_watts": latest.get("package_power_watts"),
            },
            "pool": {
                "unpaid_balance": latest.get("unpaid_balance", 0.0),
            },
        }

    @app.get("/health/live")
    async def health_live() -> dict[str, str]:
        return {"status": "alive"}

    @app.get("/health/ready")
    async def health_ready() -> JSONResponse:
        try:
            summary = ledger.get_summary()
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content={
                    "status": "ready",
                    "telemetry_samples": summary["telemetry_samples"],
                },
            )
        except Exception:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "not_ready", "detail": "Ledger unavailable"},
            )

    @app.get("/", response_class=HTMLResponse)
    async def dashboard_home() -> HTMLResponse:
        snap = _current_snapshot()
        summary = ledger.get_summary()
        recent_payouts = ledger.get_payout_events(limit=20)
        return HTMLResponse(content=_render_dashboard_html(snap, summary, recent_payouts))

    @app.get("/api/v1/status")
    async def api_status() -> dict[str, Any]:
        return {
            "snapshot": _current_snapshot(),
            "ledger_summary": ledger.get_summary(),
            "recent_payouts": ledger.get_payout_events(limit=10),
            "recent_audits": ledger.get_audit_events(limit=10),
            "remote_control_command": state_store["remote_control_command"],
        }

    @app.post("/api/v1/telemetry/ingest", dependencies=[Depends(verify_bearer)])
    async def ingest_telemetry(payload: TelemetryIngestPayload) -> dict[str, Any]:
        snap = dict(payload.snapshot)
        snap["worker"] = payload.worker
        snap["profile"] = payload.profile
        state_store["remote_snapshot"] = snap
        state_store["last_ingest_at"] = time.time()

        miner = snap.get("miner") or {}
        hw = snap.get("hardware") or {}
        pool = snap.get("pool") or {}

        ledger.record_telemetry(
            hashrate_hs=float(miner.get("hashrate_hs") or 0.0),
            threads=int(miner.get("threads") or 0),
            cpu_temp_c=hw.get("cpu_temp_c"),
            gpu_temp_c=hw.get("gpu_temp_c"),
            package_power_watts=hw.get("package_power_watts"),
            thermal_state=str(snap.get("thermal_state") or "UNKNOWN"),
            cpu_speed_limit_pct=hw.get("cpu_speed_limit_pct"),
            thermal_throttling=bool(hw.get("thermal_throttling", False)),
            accepted_shares=int(miner.get("accepted_shares") or 0),
            rejected_shares=int(miner.get("rejected_shares") or 0),
            unpaid_balance=float(pool.get("unpaid_balance") or 0.0),
        )
        return {
            "status": "accepted",
            "command": state_store["remote_control_command"],
        }

    @app.post("/api/v1/control/pause", dependencies=[Depends(verify_bearer)])
    async def control_pause() -> dict[str, str]:
        state_store["remote_control_command"] = "pause"
        if orchestrator is not None:
            orchestrator.pause_manual()
        else:
            ledger.record_audit_event(
                event_type="remote_control_pause",
                severity="info",
                message="Pause command queued via control-plane API",
            )
        return {"status": "paused"}

    @app.post("/api/v1/control/resume", dependencies=[Depends(verify_bearer)])
    async def control_resume() -> dict[str, str]:
        state_store["remote_control_command"] = "run"
        if orchestrator is not None:
            orchestrator.resume_manual()
        else:
            ledger.record_audit_event(
                event_type="remote_control_resume",
                severity="info",
                message="Resume command queued via control-plane API",
            )
        return {"status": "resumed"}

    return app
