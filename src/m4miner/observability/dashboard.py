"""Hardened FastAPI dashboard and OCI control-plane ingestion API."""

from __future__ import annotations

import html
import secrets
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from m4miner.cluster.models import ConsolidatedFinancialSummary
from m4miner.core.ledger import Ledger
from m4miner.security.http import (
    MAX_BODY_BYTES,
    BodySizeLimitMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
)

if TYPE_CHECKING:
    from m4miner.core.orchestrator import Orchestrator

_STATIC_DIR = Path(__file__).resolve().parent / "static"


class TelemetryIngestPayload(BaseModel):
    """Sanitized remote telemetry payload pushed from Mac Mini M4 to OCI control-plane."""

    worker: str = Field(min_length=1, max_length=64)
    profile: str = Field(default="default", max_length=64)
    snapshot: dict[str, Any] = Field(default_factory=dict)


def _safe_https_url(url: Any) -> str | None:
    if not isinstance(url, str):
        return None
    cleaned = url.strip()
    if cleaned.startswith("https://") and len(cleaned) > 8:
        return cleaned
    return None


def _render_dashboard_html(
    snapshot: dict[str, Any],
    summary: dict[str, Any],
    recent_payouts: list[dict[str, Any]] | None = None,
    recent_audits: list[dict[str, Any]] | None = None,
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
    accepted_shares = int(miner.get("accepted_shares") or 0)
    rejected_shares = int(miner.get("rejected_shares") or 0)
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
    pool_provider = html.escape(str(pool.get("provider") or "unmineable"))
    pool_network = html.escape(str(pool.get("network") or coin))
    addr_masked = html.escape(str(pool.get("address_masked") or "-"))
    auto_pay_val = pool.get("auto_pay")
    auto_pay_label = (
        "AUTO-PAY ON"
        if auto_pay_val
        else ("AUTO-PAY OFF" if auto_pay_val is False else "AUTO-PAY --")
    )
    fee_val = pool.get("mining_fee_pct")
    fee_label = f"FEE {float(fee_val):g}%" if fee_val is not None else "FEE --"
    pool_rep = float(pool.get("reported_hashrate_hs") or 0.0)
    pool_eff = float(pool.get("effective_hashrate_hs") or 0.0)
    workers_online = int(pool.get("workers_online") or 0)
    rew_24h = float(pool.get("rewarded_24h") or 0.0)
    rew_7d = float(pool.get("rewarded_7d") or 0.0)
    rew_30d = float(pool.get("rewarded_30d") or 0.0)
    paid_total = float(pool.get("paid_total") or 0.0)
    safe_pool_url = _safe_https_url(pool.get("dashboard_url"))
    pool_link_html = (
        f'<a class="btn" id="unm-link" href="{html.escape(safe_pool_url)}" '
        f'target="_blank" rel="noopener noreferrer">Abrir no unMineable ↗</a>'
        if safe_pool_url
        else '<a class="btn muted" id="unm-link" href="#" aria-disabled="true">unMineable</a>'
    )
    workers_list = pool.get("workers") or []
    worker_rows_html = ""
    for w in workers_list:
        w_name = html.escape(str(w.get("name") or "-"))
        w_algo = html.escape(str(w.get("algorithm") or "-"))
        w_status = "ONLINE" if w.get("online", True) else "OFFLINE"
        w_rhr = f"{float(w.get('reported_hs') or 0.0):,.1f}"
        w_chr = f"{float(w.get('calculated_hs') or 0.0):,.1f}"
        w_seen = html.escape(str(w.get("last_seen_ms") or "-"))
        worker_rows_html += (
            f"<tr><td>{w_name}</td><td>{w_algo}</td><td>{w_status}</td>"
            f"<td>{w_rhr}</td><td>{w_chr}</td><td>{w_seen}</td></tr>"
        )
    if not worker_rows_html:
        worker_rows_html = (
            '<tr><td colspan="6" class="muted">'
            "Aguardando telemetria de workers da unMineable...</td></tr>"
        )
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
        r_seen = html.escape(str(row.get("pool_seen_at") or "-"))
        payout_rows_html += (
            f"<tr><td>{r_coin}/{r_net}</td><td>{r_amt}</td>"
            f"<td>{r_status}</td><td><code>{r_txid}</code></td><td>{r_seen}</td></tr>"
        )
    if not payout_rows_html:
        payout_rows_html = (
            '<tr><td colspan="5" class="muted">'
            "No conciliated payouts recorded yet.</td></tr>"
        )

    audit_items_html = ""
    for item in (recent_audits or [])[:8]:
        a_sev = html.escape(str(item.get("severity") or "INFO"))
        a_type = html.escape(str(item.get("event_type") or "event"))
        a_msg = html.escape(str(item.get("message") or ""))
        audit_items_html += (
            f'<li><span class="audit-sev">[{a_sev}]</span> '
            f"{a_type}: {a_msg}</li>"
        )
    if not audit_items_html:
        audit_items_html = '<li class="muted">No audit events recorded yet.</li>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>M4 Crypto Miner Control Plane</title>
  <style>
    :root {{
      --bg: #070b14;
      --card: rgba(17, 24, 39, 0.88);
      --border: rgba(148, 163, 184, 0.16);
      --text: #f1f5f9;
      --muted: #94a3b8;
      --accent: #34d399;
      --blue: #38bdf8;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif;
      background: radial-gradient(circle at 80% 100%, #102a4c 0%, var(--bg) 58%);
      color: var(--text);
      margin: 0;
      padding: 2rem;
      min-height: 100vh;
    }}
    .wrap {{ max-width: 1180px; margin: 0 auto; }}
    .topbar {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 1rem;
      margin-bottom: 1.5rem;
    }}
    h1 {{ font-size: 1.55rem; margin: 0; letter-spacing: -0.02em; }}
    h2 {{ font-size: 1.05rem; margin: 0 0 0.75rem 0; color: #e2e8f0; }}
    .sub {{ color: var(--muted); font-size: 0.875rem; margin-top: 0.25rem; }}
    .actions {{ display: flex; gap: 0.5rem; align-items: center; flex-wrap: wrap; }}
    .btn {{
      border: 1px solid var(--border);
      background: rgba(30, 41, 59, 0.9);
      color: var(--text);
      border-radius: 999px;
      padding: 0.5rem 1rem;
      font-size: 0.85rem;
      font-weight: 600;
      cursor: pointer;
    }}
    .btn:hover {{ background: rgba(51, 65, 85, 0.95); }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
      gap: 1rem;
    }}
    .charts {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(360px, 1fr));
      gap: 1rem;
      margin-top: 1.25rem;
    }}
    .card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 1.05rem 1.15rem;
      backdrop-filter: blur(12px);
    }}
    .label {{
      font-size: 0.72rem;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: var(--muted);
    }}
    .val {{ font-size: 1.32rem; font-weight: 700; margin-top: 0.35rem; }}
    .meta {{ color: var(--muted); font-size: 0.8rem; margin-top: 0.25rem; }}
    .bar {{
      background: #0f172a;
      border-radius: 999px;
      height: 8px;
      margin-top: 0.55rem;
      overflow: hidden;
    }}
    .bar-fill {{
      background: linear-gradient(90deg, var(--blue), var(--accent));
      height: 8px;
      border-radius: 999px;
    }}
    .chart-head {{
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      margin-bottom: 0.5rem;
    }}
    svg.chart {{ width: 100%; height: 180px; display: block; }}
    .section {{ margin-top: 1.25rem; }}
    table {{
      width: 100%;
      border-collapse: collapse;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      overflow: hidden;
    }}
    th, td {{
      padding: 0.7rem 0.9rem;
      text-align: left;
      border-bottom: 1px solid var(--border);
      font-size: 0.85rem;
    }}
    th {{ color: var(--muted); font-weight: 600; }}
    .muted {{ color: var(--muted); }}
    .pill {{
      display: inline-block;
      border-radius: 999px;
      padding: 0.2rem 0.65rem;
      font-size: 0.72rem;
      font-weight: 700;
      background: rgba(52, 211, 153, 0.14);
      color: var(--accent);
      border: 1px solid rgba(52, 211, 153, 0.25);
    }}
    .pill-blue {{
      background: rgba(56, 189, 248, 0.14);
      color: var(--blue);
      border-color: rgba(56, 189, 248, 0.25);
    }}
    a.btn {{ text-decoration: none; display: inline-block; }}
    ul.audits {{ list-style: none; padding: 0; margin: 0; display: grid; gap: 0.5rem; }}
    ul.audits li {{ font-size: 0.85rem; color: #cbd5e1; }}
    .audit-sev {{ color: var(--blue); font-weight: 600; font-size: 0.78rem; }}
  </style>
  <script src="/static/dashboard.js" defer></script>
</head>
<body>
  <div class="wrap">
    <div class="topbar">
      <div>
        <h1>M4 Crypto Miner — {worker_name}</h1>
        <div class="sub" id="last-sync">Control-Plane Observability (Live refresh 5s)</div>
      </div>
      <div class="actions">
        <button class="btn" id="btn-pause" type="button">Pausar</button>
        <button class="btn" id="btn-resume" type="button">Retomar</button>
        <span class="sub" id="control-msg"></span>
      </div>
    </div>

    <div class="grid">
      <div class="card">
        <div class="label">Miner State</div>
        <div class="val" id="kpi-state">{html.escape(running_badge)}</div>
        <div class="meta" id="kpi-shares">{accepted_shares} ok / {rejected_shares} rej</div>
      </div>
      <div class="card">
        <div class="label">Hashrate</div>
        <div class="val" id="kpi-hashrate">{hashrate:,.1f} H/s ({threads}T)</div>
        <div class="meta">RandomX ARM64 (rx/0)</div>
      </div>
      <div class="card">
        <div class="label">Thermal State</div>
        <div class="val" id="kpi-thermal-state">{thermal_state}</div>
        <div class="meta" id="kpi-temp-power">
          {html.escape(temp_str)} / {html.escape(watts_str)}
        </div>
      </div>
      <div class="card">
        <div class="label">Efficiency</div>
        <div class="val" id="kpi-efficiency">{html.escape(eff_str)}</div>
        <div class="meta">Samples: <span id="kpi-samples">{samples}</span></div>
      </div>
      <div class="card">
        <div class="label">Pool Unpaid ({coin})</div>
        <div class="val" id="kpi-unpaid">{unpaid:.6f} / {threshold:.6f} ({progress_pct:.1f}%)</div>
        <div class="bar">
          <div class="bar-fill" id="payout-bar-fill" style="width: {progress_pct:.1f}%"></div>
        </div>
      </div>
    </div>

    <div class="charts">
      <div class="card">
        <div class="chart-head">
          <h2>Hashrate (H/s)</h2>
          <span class="meta" id="chart-hashrate-meta"></span>
        </div>
        <svg class="chart" id="chart-hashrate"
          viewBox="0 0 600 180" preserveAspectRatio="none"></svg>
      </div>
      <div class="card">
        <div class="chart-head">
          <h2>SoC Temp (°C) &amp; Power (W)</h2>
          <span class="meta" id="chart-thermal-meta"></span>
        </div>
        <svg class="chart" id="chart-thermal"
          viewBox="0 0 600 180" preserveAspectRatio="none"></svg>
      </div>
    </div>

    <div class="section">
      <div class="topbar" style="margin-bottom: 0.75rem;">
        <div>
          <h2 style="margin-bottom: 0.2rem;">Cluster Hub &amp; Satellite Fleet</h2>
          <div class="meta">
            Combined Hashrate: <strong id="cluster-combined-hs">{hashrate:,.1f} H/s</strong>
            &nbsp;·&nbsp;
            Est. Daily: <strong id="cluster-est-daily">{rew_24h:.8f} {coin}</strong>
            &nbsp;·&nbsp;
            Est. Monthly: <strong id="cluster-est-monthly">{rew_24h * 30.0:.8f} {coin}</strong>
          </div>
        </div>
      </div>
      <table>
        <thead>
          <tr>
            <th>Worker</th>
            <th>Role / OS</th>
            <th>CPU / iGPU (H/s)</th>
            <th>Temp (°C)</th>
            <th>Power (W)</th>
            <th>AC / Battery</th>
            <th>Health</th>
          </tr>
        </thead>
        <tbody id="cluster-nodes-tbody">
          <tr><td colspan="7" class="muted">Loading cluster fleet telemetry...</td></tr>
        </tbody>
      </table>
    </div>

    <div class="section">
      <div class="topbar" style="margin-bottom: 0.75rem;">
        <div>
          <h2 style="margin-bottom: 0.2rem;">unMineable Pool Monitor</h2>
          <div class="meta">
            <span id="unm-meta">{pool_provider} · {coin}/{pool_network} · {addr_masked}</span>
            &nbsp;
            <span class="pill" id="unm-autopay">{auto_pay_label}</span>
            <span class="pill pill-blue" id="unm-fee">{fee_label}</span>
          </div>
        </div>
        <div class="actions">
          {pool_link_html}
        </div>
      </div>
      <div class="grid" style="margin-bottom: 0.9rem;">
        <div class="card">
          <div class="label">Pool Hashrate (Rep / Calc)</div>
          <div class="val" id="unm-hashrate">{pool_rep:,.1f} / {pool_eff:,.1f} H/s</div>
          <div class="meta">unMineable v4 calculated</div>
        </div>
        <div class="card">
          <div class="label">Workers Online</div>
          <div class="val" id="unm-workers-online">{workers_online}</div>
          <div class="meta">Active RandomX workers</div>
        </div>
        <div class="card">
          <div class="label">Rewarded (24h / 7d / 30d)</div>
          <div class="val" id="unm-rewarded-24h">{rew_24h:.8f} {coin}</div>
          <div class="meta" id="unm-rewarded-hist">7d: {rew_7d:.8f} · 30d: {rew_30d:.8f}</div>
        </div>
        <div class="card">
          <div class="label">Total Paid ({coin})</div>
          <div class="val" id="unm-paid-total">{paid_total:.6f}</div>
          <div class="meta">Threshold: {threshold:.4f} {coin}</div>
        </div>
      </div>
      <table>
        <thead>
          <tr>
            <th>Worker</th>
            <th>Algorithm</th>
            <th>Status</th>
            <th>Reported (H/s)</th>
            <th>Calculated (H/s)</th>
            <th>Last Seen</th>
          </tr>
        </thead>
        <tbody id="unm-workers-tbody">
          {worker_rows_html}
        </tbody>
      </table>
    </div>

    <div class="section">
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
        <tbody id="payouts-tbody">
          {payout_rows_html}
        </tbody>
      </table>
    </div>

    <div class="section card">
      <h2>Recent Watchdog &amp; Security Audits</h2>
      <ul class="audits" id="audit-feed">
        {audit_items_html}
      </ul>
    </div>
  </div>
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
        "remote_snapshots": {},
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

    @app.get("/static/dashboard.js")
    async def dashboard_js() -> FileResponse:
        return FileResponse(
            _STATIC_DIR / "dashboard.js",
            media_type="application/javascript",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/", response_class=HTMLResponse)
    async def dashboard_home() -> HTMLResponse:
        snap = _current_snapshot()
        summary = ledger.get_summary()
        recent_payouts = ledger.get_payout_events(limit=20)
        recent_audits = ledger.get_audit_events(limit=10)
        return HTMLResponse(
            content=_render_dashboard_html(snap, summary, recent_payouts, recent_audits)
        )

    @app.get("/api/v1/history")
    async def api_history(
        limit: int = Query(default=120, ge=1, le=500),
    ) -> dict[str, Any]:
        return {"samples": ledger.get_recent_telemetry(limit=limit, chronological=True)}

    @app.get("/api/v1/status")
    async def api_status() -> dict[str, Any]:
        return {
            "snapshot": _current_snapshot(),
            "ledger_summary": ledger.get_summary(),
            "recent_payouts": ledger.get_payout_events(limit=10),
            "recent_audits": ledger.get_audit_events(limit=10),
            "remote_control_command": state_store["remote_control_command"],
        }

    @app.get("/api/cluster")
    async def api_cluster() -> dict[str, Any]:
        if orchestrator is not None:
            return orchestrator.get_cluster_state()

        remote_map: dict[str, dict[str, Any]] = state_store.get("remote_snapshots") or {}
        nodes: list[dict[str, Any]] = []
        combined_cpu = 0.0
        combined_igpu = 0.0
        latest_pool: dict[str, Any] = {}

        if remote_map:
            for w_name, snap in remote_map.items():
                miner = snap.get("miner") or {}
                igpu = snap.get("igpu_miner") or {}
                hw = snap.get("hardware") or {}
                if snap.get("pool"):
                    latest_pool = snap["pool"]
                cpu_hs = float(miner.get("hashrate_hs") or 0.0)
                igpu_hs = float(igpu.get("hashrate_hs") or 0.0)
                combined_cpu += cpu_hs
                combined_igpu += igpu_hs
                thermal_st = str(snap.get("thermal_state") or "NORMAL")
                if thermal_st == "PAUSED_BATTERY":
                    health = "paused_battery"
                elif thermal_st in {"THROTTLED", "COOLDOWN"}:
                    health = "throttled"
                elif miner.get("running") and not miner.get("paused"):
                    health = "healthy"
                else:
                    health = "paused"
                nodes.append(
                    {
                        "worker_name": w_name,
                        "platform": snap.get("platform") or "remote",
                        "role": snap.get("role") or "node",
                        "online": True,
                        "status": health,
                        "telemetry": {
                            "worker_name": w_name,
                            "platform": snap.get("platform") or "remote",
                            "role": snap.get("role") or "node",
                            "status": health,
                            "online": True,
                            "cpu_temp_c": hw.get("cpu_temp_c"),
                            "igpu_temp_c": hw.get("igpu_temp_c") or hw.get("gpu_temp_c"),
                            "package_power_watts": hw.get("package_power_watts"),
                            "ac_connected": hw.get("ac_connected"),
                            "battery_pct": hw.get("battery_pct"),
                            "cpu_hashrate_hs": cpu_hs,
                            "igpu_hashrate_hs": igpu_hs,
                            "combined_hashrate_hs": cpu_hs + igpu_hs,
                            "threads": int(miner.get("threads") or 0),
                            "mining_mode": snap.get("mining_mode") or "cpu_only",
                            "thermal_state": thermal_st,
                        },
                    }
                )
        else:
            for row in ledger.get_latest_by_worker():
                cpu_hs = float(row.get("hashrate_hs") or 0.0)
                igpu_hs = float(row.get("igpu_hashrate_hs") or 0.0)
                combined_cpu += cpu_hs
                combined_igpu += igpu_hs
                nodes.append(
                    {
                        "worker_name": row.get("worker_name") or "mac_mini_m4",
                        "platform": "local",
                        "role": row.get("device_role") or "hub",
                        "online": True,
                        "status": str(row.get("thermal_state") or "NORMAL").lower(),
                        "telemetry": {
                            "worker_name": row.get("worker_name") or "mac_mini_m4",
                            "cpu_temp_c": row.get("cpu_temp_c"),
                            "igpu_temp_c": row.get("gpu_temp_c"),
                            "package_power_watts": row.get("package_power_watts"),
                            "ac_connected": (
                                None
                                if row.get("ac_connected") is None
                                else bool(row["ac_connected"])
                            ),
                            "battery_pct": row.get("battery_pct"),
                            "cpu_hashrate_hs": cpu_hs,
                            "igpu_hashrate_hs": igpu_hs,
                            "combined_hashrate_hs": cpu_hs + igpu_hs,
                            "threads": int(row.get("threads") or 0),
                            "mining_mode": row.get("mining_mode") or "cpu_only",
                            "thermal_state": row.get("thermal_state") or "NORMAL",
                        },
                    }
                )

        unpaid = float(latest_pool.get("unpaid_balance") or 0.0)
        threshold = float(latest_pool.get("payout_threshold") or 0.0)
        rew_24h = float(latest_pool.get("rewarded_24h") or 0.0)
        financial = ConsolidatedFinancialSummary(
            provider=str(latest_pool.get("provider") or "unmineable"),
            coin=str(latest_pool.get("coin") or "SOL"),
            network=str(latest_pool.get("network") or "SOL"),
            unpaid_balance=unpaid,
            payout_threshold=threshold,
            payout_progress_pct=(
                min(100.0, round((unpaid / threshold) * 100.0, 2)) if threshold > 0 else 0.0
            ),
            paid_total=float(latest_pool.get("paid_total") or 0.0),
            rewarded_24h=rew_24h,
            rewarded_7d=float(latest_pool.get("rewarded_7d") or 0.0),
            rewarded_30d=float(latest_pool.get("rewarded_30d") or 0.0),
            estimated_daily_coin=rew_24h,
            estimated_monthly_coin=round(rew_24h * 30.0, 8),
            combined_cpu_hashrate_hs=combined_cpu,
            combined_igpu_hashrate_hs=combined_igpu,
            combined_total_hashrate_hs=combined_cpu + combined_igpu,
            recent_payouts=ledger.get_payout_events(limit=10),
        )
        return {
            "role": "control-plane",
            "nodes": nodes,
            "financial": financial.model_dump(),
        }

    @app.post("/api/v1/telemetry/ingest", dependencies=[Depends(verify_bearer)])
    async def ingest_telemetry(payload: TelemetryIngestPayload) -> dict[str, Any]:
        snap = dict(payload.snapshot)
        snap["worker"] = payload.worker
        snap["profile"] = payload.profile
        state_store["remote_snapshot"] = snap
        state_store["remote_snapshots"][payload.worker] = snap
        state_store["last_ingest_at"] = time.time()

        miner = snap.get("miner") or {}
        igpu = snap.get("igpu_miner") or {}
        hw = snap.get("hardware") or {}
        pool = snap.get("pool") or {}

        ledger.record_telemetry(
            hashrate_hs=float(miner.get("hashrate_hs") or 0.0),
            threads=int(miner.get("threads") or 0),
            cpu_temp_c=hw.get("cpu_temp_c"),
            gpu_temp_c=hw.get("igpu_temp_c") or hw.get("gpu_temp_c"),
            package_power_watts=hw.get("package_power_watts"),
            thermal_state=str(snap.get("thermal_state") or "UNKNOWN"),
            cpu_speed_limit_pct=hw.get("cpu_speed_limit_pct"),
            thermal_throttling=bool(hw.get("thermal_throttling", False)),
            accepted_shares=int(miner.get("accepted_shares") or 0),
            rejected_shares=int(miner.get("rejected_shares") or 0),
            unpaid_balance=float(pool.get("unpaid_balance") or 0.0),
            worker_name=payload.worker,
            device_role=str(snap.get("role") or "node"),
            igpu_hashrate_hs=float(igpu.get("hashrate_hs") or 0.0),
            tdp_watts=hw.get("tdp_limit_watts"),
            ac_connected=hw.get("ac_connected"),
            battery_pct=hw.get("battery_pct"),
            mining_mode=str(snap.get("mining_mode") or "cpu_only"),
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
