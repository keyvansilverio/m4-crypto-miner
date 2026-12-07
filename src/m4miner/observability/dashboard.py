"""Hardened FastAPI dashboard and OCI control-plane ingestion API."""

from __future__ import annotations

import html
import re
import secrets
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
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
_MARKET_COIN_RE = re.compile(r"^[A-Za-z0-9]{2,12}$")
_MARKET_CACHE_TTL_SECONDS = 300.0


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


_DASHBOARD_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Crypto Miner Hub — __WORKER_NAME__</title>
  <link rel="stylesheet" href="/static/dashboard.css" />
  <script src="/static/dashboard.js" defer></script>
</head>
<body>
  <div class="app-shell">
    <aside class="sidebar">
      <div>
        <div class="brand">
          <div class="brand-icon">M4</div>
          <div>
            <div class="brand-title">Crypto Miner</div>
            <div class="brand-sub">Hub &amp; Satellite Control</div>
          </div>
        </div>
        <nav class="nav-list" aria-label="Dashboard sections">
          <button class="nav-item active" type="button" data-view="dashboard">
            <span class="nav-glyph">◫</span><span>Dashboard</span>
          </button>
          <button class="nav-item" type="button" data-view="tracker">
            <span class="nav-glyph">⚡</span><span>Mining Tracker</span>
          </button>
          <button class="nav-item" type="button" data-view="pool">
            <span class="nav-glyph">◈</span><span>Pool Explorer</span>
          </button>
          <button class="nav-item" type="button" data-view="history">
            <span class="nav-glyph">▤</span><span>History</span>
          </button>
          <div class="nav-divider"></div>
          <button class="nav-item" type="button" data-view="assistant">
            <span class="nav-glyph">✦</span><span>Assistant</span>
          </button>
        </nav>
      </div>
      <div class="sidebar-footer">
        <div class="currency-box">
          <span class="currency-label">Currency</span>
          <select class="currency-select" id="currency-select" aria-label="Currency">
            <option value="USD">USD</option>
            <option value="BRL">BRL</option>
          </select>
        </div>
        <div class="version-tag">Node: __WORKER_NAME__ · v0.2</div>
      </div>
    </aside>

    <main class="main">
      <div class="main-inner">
        <div class="topbar">
          <div>
            <h1 class="page-title" id="view-heading">Crypto Miner Hub — __WORKER_NAME__</h1>
            <div class="sub" id="last-sync">Control-Plane Observability (Live refresh 5s)</div>
          </div>
          <div class="actions">
            <button class="btn" id="btn-pause" type="button">Pausar</button>
            <button class="btn" id="btn-resume" type="button">Retomar</button>
            <button class="btn btn-emerald" id="btn-refresh" type="button">Refresh</button>
            <span class="sub" id="control-msg"></span>
          </div>
        </div>

        <section class="view-panel active" id="view-dashboard">
          <div class="grid-4">
            <div class="card">
              <div class="label">Combined Hashrate</div>
              <div class="val" id="kpi-hashrate">__HASHRATE__ H/s (__THREADS__T)</div>
              <div class="meta" id="kpi-shares">
                __ACCEPTED_SHARES__ ok / __REJECTED_SHARES__ rej
              </div>
            </div>
            <div class="card">
              <div class="label">Miner &amp; Fleet</div>
              <div class="val text-emerald" id="kpi-state">__RUNNING_BADGE__</div>
              <div class="meta" id="kpi-fleet-count">1 node active · __THREADS__T</div>
            </div>
            <div class="card">
              <div class="label">Power &amp; Thermal</div>
              <div class="val" id="kpi-thermal-state">__THERMAL_STATE__</div>
              <div class="meta" id="kpi-temp-power">
                __TEMP_STR__ / __WATTS_STR__
              </div>
            </div>
            <div class="card">
              <div class="label">Pool Unpaid (__COIN__)</div>
              <div class="val val-sm text-emerald" id="kpi-unpaid">
                __UNPAID__ / __THRESHOLD__ (__PROGRESS_PCT__%)
              </div>
              <div class="bar">
                <div class="bar-fill" id="payout-bar-fill" style="width: __PROGRESS_PCT__%">
                </div>
              </div>
            </div>
          </div>

          <div class="eyebrow">Your Mining</div>
          <div class="grid-3">
            <div class="card">
              <div class="label">24 Hours</div>
              <div class="val text-emerald" id="mine-24h">__REW_24H_6__</div>
              <div class="meta">__COIN__ rewarded</div>
            </div>
            <div class="card">
              <div class="label">7 Days</div>
              <div class="val text-emerald" id="mine-7d">__REW_7D_6__</div>
              <div class="meta">__COIN__ rewarded</div>
            </div>
            <div class="card">
              <div class="label">30 Days</div>
              <div class="val text-emerald" id="mine-30d">__REW_30D_6__</div>
              <div class="meta">__COIN__ rewarded</div>
            </div>
          </div>

          <div class="eyebrow">Profitability</div>
          <div class="grid-3">
            <div class="card">
              <div class="label">Revenue</div>
              <div class="val text-emerald" id="prof-rev">--</div>
              <div class="meta" id="prof-rev-sub">Estimated / day</div>
            </div>
            <div class="card">
              <div class="label">Electricity</div>
              <div class="val text-red" id="prof-elec">--</div>
              <div class="meta" id="prof-elec-sub">Based on setup kWh</div>
            </div>
            <div class="card">
              <div class="label">Net Profit</div>
              <div class="val" id="prof-net">--</div>
              <div class="meta" id="prof-net-sub">Revenue minus power</div>
            </div>
          </div>

          <div class="eyebrow">Market &amp; Efficiency</div>
          <div class="grid-4">
            <div class="card">
              <div class="label">Price USD (__COIN__)</div>
              <div class="val" id="mkt-usd">--</div>
              <div class="meta">Binance Spot 24h</div>
            </div>
            <div class="card">
              <div class="label">Price BRL (__COIN__)</div>
              <div class="val" id="mkt-brl">--</div>
              <div class="meta">USD x USDTBRL</div>
            </div>
            <div class="card">
              <div class="label">24h Change</div>
              <div class="val" id="mkt-chg">--</div>
              <div class="meta" id="mkt-range">24h range: --</div>
            </div>
            <div class="card">
              <div class="label">Efficiency</div>
              <div class="val" id="kpi-efficiency">__EFF_STR__</div>
              <div class="meta">Samples: <span id="kpi-samples">__SAMPLES__</span></div>
            </div>
          </div>
        </section>

        <section class="view-panel" id="view-tracker">
          <div class="eyebrow" style="margin-top: 0;">Cluster Hub &amp; Satellite Fleet</div>
          <div class="banner-row" style="margin-bottom: 0.75rem;">
            <div class="meta">
              Combined Hashrate:
              <strong class="text-emerald" id="cluster-combined-hs">__HASHRATE__ H/s</strong>
              &nbsp;·&nbsp;
              Est. Daily: <strong id="cluster-est-daily">__REW_24H_8__ __COIN__</strong>
              &nbsp;·&nbsp;
              Est. Monthly: <strong id="cluster-est-monthly">__EST_MONTHLY__ __COIN__</strong>
            </div>
          </div>
          <div class="table-wrap">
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

          <div class="eyebrow">Live Telemetry Curves</div>
          <div class="grid-2">
            <div class="card">
              <div class="chart-head">
                <h2 class="chart-title">Hashrate (H/s)</h2>
                <span class="meta" id="chart-hashrate-meta"></span>
              </div>
              <svg class="chart" id="chart-hashrate"
                viewBox="0 0 600 180" preserveAspectRatio="none"></svg>
            </div>
            <div class="card">
              <div class="chart-head">
                <h2 class="chart-title">SoC Temp (°C) &amp; Power (W)</h2>
                <span class="meta" id="chart-thermal-meta"></span>
              </div>
              <svg class="chart" id="chart-thermal"
                viewBox="0 0 600 180" preserveAspectRatio="none"></svg>
            </div>
          </div>
        </section>

        <section class="view-panel" id="view-pool">
          <div class="banner-row" style="margin-bottom: 0.9rem;">
            <div>
              <h2 style="margin: 0 0 0.25rem;">unMineable Pool Monitor</h2>
              <div class="meta">
                <span id="unm-meta">
                  __POOL_PROVIDER__ · __COIN__/__POOL_NETWORK__ · __ADDR_MASKED__
                </span>
                &nbsp;
                <span class="pill" id="unm-autopay">__AUTO_PAY_LABEL__</span>
                <span class="pill pill-blue" id="unm-fee">__FEE_LABEL__</span>
              </div>
            </div>
            <div class="actions">
              __POOL_LINK_HTML__
            </div>
          </div>

          <div class="grid-4" style="margin-bottom: 1rem;">
            <div class="card">
              <div class="label">Pool Hashrate (Rep / Calc)</div>
              <div class="val val-sm" id="unm-hashrate">
                __POOL_REP__ / __POOL_EFF__ H/s
              </div>
              <div class="meta">unMineable v4 calculated</div>
            </div>
            <div class="card">
              <div class="label">Workers Online</div>
              <div class="val text-emerald" id="unm-workers-online">__WORKERS_ONLINE__</div>
              <div class="meta">Active RandomX workers</div>
            </div>
            <div class="card">
              <div class="label">Rewarded (24h / 7d / 30d)</div>
              <div class="val val-sm text-emerald" id="unm-rewarded-24h">
                __REW_24H_8__ __COIN__
              </div>
              <div class="meta" id="unm-rewarded-hist">
                7d: __REW_7D_8__ · 30d: __REW_30D_8__
              </div>
            </div>
            <div class="card">
              <div class="label">Total Paid (__COIN__)</div>
              <div class="val val-sm" id="unm-paid-total">__PAID_TOTAL__</div>
              <div class="meta">Threshold: __THRESHOLD_4__ __COIN__</div>
            </div>
          </div>

          <div class="eyebrow">Worker Distribution</div>
          <div class="card">
            <div class="hbar-list" id="pool-dist-bars">
              <div class="muted">Waiting for pool worker telemetry...</div>
            </div>
          </div>

          <div class="eyebrow">Expected at Your Hashrate</div>
          <div class="card">
            <div class="val text-emerald" id="pool-expected-banner">
              __REW_24H_6__ __COIN__/day
            </div>
            <div class="meta" id="pool-expected-sub">
              Based on 24h rewarded average and active fee schedule
            </div>
          </div>

          <div class="eyebrow">Live Pool Workers</div>
          <div class="table-wrap">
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
                __WORKER_ROWS_HTML__
              </tbody>
            </table>
          </div>

          <div class="eyebrow">Conciliated Payouts (Pool -> Binance)</div>
          <div class="table-wrap">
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
                __PAYOUT_ROWS_HTML__
              </tbody>
            </table>
          </div>
        </section>

        <section class="view-panel" id="view-history">
          <div class="eyebrow" style="margin-top: 0;">Alerts &amp; Security Audits</div>
          <div class="card">
            <ul class="audits" id="audit-feed">
              __AUDIT_ITEMS_HTML__
            </ul>
          </div>

          <div class="eyebrow">Reward History Summary</div>
          <div class="grid-3">
            <div class="card">
              <div class="label">24 Hours</div>
              <div class="val text-emerald" id="hist-24h">__REW_24H_6__</div>
              <div class="meta">__COIN__</div>
            </div>
            <div class="card">
              <div class="label">7 Days</div>
              <div class="val text-emerald" id="hist-7d">__REW_7D_6__</div>
              <div class="meta">__COIN__</div>
            </div>
            <div class="card">
              <div class="label">30 Days</div>
              <div class="val text-emerald" id="hist-30d">__REW_30D_6__</div>
              <div class="meta">__COIN__</div>
            </div>
          </div>

          <div class="eyebrow">Recent Hashrate Timeline</div>
          <div class="card">
            <div class="hbar-list" id="history-bars">
              <div class="muted">Collecting telemetry history...</div>
            </div>
          </div>

          <div class="eyebrow">Projection</div>
          <div class="grid-4">
            <div class="card">
              <div class="label">Daily Est.</div>
              <div class="val val-sm text-emerald" id="proj-daily">__REW_24H_6__ __COIN__</div>
              <div class="meta">At current pace</div>
            </div>
            <div class="card">
              <div class="label">Weekly Est.</div>
              <div class="val val-sm" id="proj-weekly">__EST_WEEKLY__ __COIN__</div>
              <div class="meta">7-day run rate</div>
            </div>
            <div class="card">
              <div class="label">Monthly Est.</div>
              <div class="val val-sm" id="proj-monthly">__EST_MONTHLY_6__ __COIN__</div>
              <div class="meta">30-day run rate</div>
            </div>
            <div class="card">
              <div class="label">Next Auto-Payout ETA</div>
              <div class="val val-sm" id="proj-payout-eta">--</div>
              <div class="meta">Target: __THRESHOLD_4__ __COIN__</div>
            </div>
          </div>
        </section>

        <section class="view-panel" id="view-assistant">
          <div class="eyebrow" style="margin-top: 0;">Your Setup</div>
          <div class="grid-5">
            <div class="card">
              <div class="label">Hashrate (H/s)</div>
              <input class="setup-input" id="cfg-hashrate" type="number" step="10" min="0" />
              <div class="meta">Auto from fleet</div>
            </div>
            <div class="card">
              <div class="label">Power (W)</div>
              <input class="setup-input" id="cfg-watts" type="number" step="0.5" min="0" />
              <div class="meta">Auto from sensors</div>
            </div>
            <div class="card">
              <div class="label">Electricity (per kWh)</div>
              <input class="setup-input" id="cfg-kwh" type="number" step="0.01" min="0" />
              <div class="meta" id="cfg-kwh-unit">USD/kWh</div>
            </div>
            <div class="card">
              <div class="label">Pool Fee (%)</div>
              <input class="setup-input" id="cfg-fee" type="number" step="0.05" min="0" />
              <div class="meta">0.75% w/ #ref code</div>
            </div>
            <div class="card">
              <div class="label">Hardware Cost (Opt.)</div>
              <input class="setup-input" id="cfg-hwcost" type="number" step="10" min="0" />
              <div class="meta">ROI estimate</div>
            </div>
          </div>

          <div class="eyebrow">Analysis</div>
          <div class="card">
            <ul class="analysis-list" id="assistant-analysis">
              <li class="muted">Analyzing live fleet, thermal, and market metrics...</li>
            </ul>
          </div>
        </section>
      </div>
    </main>
  </div>
</body>
</html>"""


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

    replacements = {
        "__WORKER_NAME__": worker_name,
        "__HASHRATE__": f"{hashrate:,.1f}",
        "__THREADS__": str(threads),
        "__ACCEPTED_SHARES__": str(accepted_shares),
        "__REJECTED_SHARES__": str(rejected_shares),
        "__RUNNING_BADGE__": html.escape(running_badge),
        "__THERMAL_STATE__": thermal_state,
        "__TEMP_STR__": html.escape(temp_str),
        "__WATTS_STR__": html.escape(watts_str),
        "__COIN__": coin,
        "__UNPAID__": f"{unpaid:.6f}",
        "__THRESHOLD__": f"{threshold:.6f}",
        "__THRESHOLD_4__": f"{threshold:.4f}",
        "__PROGRESS_PCT__": f"{progress_pct:.1f}",
        "__REW_24H_6__": f"{rew_24h:.6f}",
        "__REW_7D_6__": f"{rew_7d:.6f}",
        "__REW_30D_6__": f"{rew_30d:.6f}",
        "__REW_24H_8__": f"{rew_24h:.8f}",
        "__REW_7D_8__": f"{rew_7d:.8f}",
        "__REW_30D_8__": f"{rew_30d:.8f}",
        "__EST_WEEKLY__": f"{rew_24h * 7.0:.6f}",
        "__EST_MONTHLY_6__": f"{rew_24h * 30.0:.6f}",
        "__EST_MONTHLY__": f"{rew_24h * 30.0:.8f}",
        "__EFF_STR__": html.escape(eff_str),
        "__SAMPLES__": str(samples),
        "__POOL_PROVIDER__": pool_provider,
        "__POOL_NETWORK__": pool_network,
        "__ADDR_MASKED__": addr_masked,
        "__AUTO_PAY_LABEL__": auto_pay_label,
        "__FEE_LABEL__": fee_label,
        "__POOL_LINK_HTML__": pool_link_html,
        "__POOL_REP__": f"{pool_rep:,.1f}",
        "__POOL_EFF__": f"{pool_eff:,.1f}",
        "__WORKERS_ONLINE__": str(workers_online),
        "__PAID_TOTAL__": f"{paid_total:.6f}",
        "__WORKER_ROWS_HTML__": worker_rows_html,
        "__PAYOUT_ROWS_HTML__": payout_rows_html,
        "__AUDIT_ITEMS_HTML__": audit_items_html,
    }
    rendered = _DASHBOARD_HTML_TEMPLATE
    for key, val in replacements.items():
        rendered = rendered.replace(key, val)
    return rendered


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
        "market_cache": {},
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

    @app.get("/static/dashboard.css")
    async def dashboard_css() -> FileResponse:
        return FileResponse(
            _STATIC_DIR / "dashboard.css",
            media_type="text/css",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/v1/market")
    async def api_market(
        coin: str = Query(default="SOL", min_length=2, max_length=12),
    ) -> dict[str, Any]:
        norm = coin.strip().upper()
        if not _MARKET_COIN_RE.match(norm):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid coin ticker",
            )
        cache: dict[str, tuple[float, dict[str, Any]]] = state_store["market_cache"]
        now = time.monotonic()
        cached = cache.get(norm)
        if cached and (now - cached[0]) < _MARKET_CACHE_TTL_SECONDS:
            return cached[1]

        out: dict[str, Any] = {
            "available": False,
            "coin": norm,
            "price_usd": 1.0 if norm == "USDT" else None,
            "price_brl": None,
            "usd_brl_rate": None,
            "change_24h_pct": 0.0 if norm == "USDT" else None,
            "high_24h_usd": None,
            "low_24h_usd": None,
        }
        try:
            async with httpx.AsyncClient(timeout=2.5) as client:
                brl_res = await client.get(
                    "https://api.binance.com/api/v3/ticker/price",
                    params={"symbol": "USDTBRL"},
                )
                brl_rate: float | None = None
                if brl_res.status_code == 200:
                    brl_rate = float(brl_res.json().get("price") or 0.0) or None
                out["usd_brl_rate"] = brl_rate

                if norm == "USDT":
                    out["price_brl"] = (
                        round(brl_rate, 4) if brl_rate is not None else None
                    )
                    out["available"] = brl_rate is not None
                else:
                    t_res = await client.get(
                        "https://api.binance.com/api/v3/ticker/24hr",
                        params={"symbol": f"{norm}USDT"},
                    )
                    if t_res.status_code == 200:
                        data = t_res.json()
                        px_usd = float(data.get("lastPrice") or 0.0)
                        out["price_usd"] = px_usd
                        out["change_24h_pct"] = float(
                            data.get("priceChangePercent") or 0.0
                        )
                        out["high_24h_usd"] = float(data.get("highPrice") or 0.0)
                        out["low_24h_usd"] = float(data.get("lowPrice") or 0.0)
                        if brl_rate is not None:
                            out["price_brl"] = round(px_usd * brl_rate, 4)
                        out["available"] = True
        except (httpx.HTTPError, ValueError, TypeError):
            pass

        cache[norm] = (now, out)
        return out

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
