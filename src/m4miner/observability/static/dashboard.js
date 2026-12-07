"use strict";

(function () {
  const SVG_NS = "http://www.w3.org/2000/svg";
  const POLL_MS = 5000;

  function byId(id) {
    return document.getElementById(id);
  }

  function setText(id, value) {
    const el = byId(id);
    if (el) {
      el.textContent = value;
    }
  }

  function formatNumber(val, digits) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) {
      return "N/A";
    }
    return Number(val).toLocaleString("en-US", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
  }

  function formatTime(epochSec) {
    if (!epochSec) return "-";
    try {
      return new Date(Number(epochSec) * 1000).toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
    } catch (_) {
      return "-";
    }
  }

  function svgEl(tag, attrs) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      node.setAttribute(k, String(v));
    }
    return node;
  }

  function renderHashrateSvg(samples) {
    const svg = byId("chart-hashrate");
    if (!svg) return;
    while (svg.firstChild) svg.removeChild(svg.firstChild);

    const w = 600;
    const h = 180;
    const padX = 12;
    const padY = 18;
    const innerW = w - padX * 2;
    const innerH = h - padY * 2;

    if (!samples || samples.length === 0) {
      const txt = svgEl("text", {
        x: w / 2,
        y: h / 2,
        fill: "#64748b",
        "text-anchor": "middle",
        "font-size": "13",
      });
      txt.textContent = "Aguardando amostras de hashrate...";
      svg.appendChild(txt);
      setText("chart-hashrate-meta", "Peak: 0 H/s | Avg: 0 H/s");
      return;
    }

    const vals = samples.map((s) => Number(s.hashrate_hs || 0));
    const maxV = Math.max(...vals, 100);
    const minV = 0;
    const avgV = vals.reduce((a, b) => a + b, 0) / vals.length;
    setText(
      "chart-hashrate-meta",
      `Peak: ${formatNumber(Math.max(...vals), 0)} H/s | Avg: ${formatNumber(avgV, 0)} H/s`
    );

    const defs = svgEl("defs");
    const grad = svgEl("linearGradient", { id: "hsGrad", x1: "0", y1: "0", x2: "0", y2: "1" });
    grad.appendChild(svgEl("stop", { offset: "0%", "stop-color": "#34d399", "stop-opacity": "0.42" }));
    grad.appendChild(svgEl("stop", { offset: "100%", "stop-color": "#34d399", "stop-opacity": "0.02" }));
    defs.appendChild(grad);
    svg.appendChild(defs);

    const pts = vals.map((v, i) => {
      const x = samples.length === 1 ? padX + innerW / 2 : padX + (i / (samples.length - 1)) * innerW;
      const ratio = (v - minV) / (maxV - minV || 1);
      const y = padY + innerH - ratio * innerH;
      return [x, y];
    });

    const lineD = pts.map((p, idx) => `${idx === 0 ? "M" : "L"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
    const areaD = `${lineD} L${pts[pts.length - 1][0].toFixed(1)},${(padY + innerH).toFixed(1)} L${pts[0][0].toFixed(1)},${(padY + innerH).toFixed(1)} Z`;

    svg.appendChild(svgEl("path", { d: areaD, fill: "url(#hsGrad)" }));
    svg.appendChild(
      svgEl("path", {
        d: lineD,
        fill: "none",
        stroke: "#34d399",
        "stroke-width": "2.4",
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
      })
    );

    const last = pts[pts.length - 1];
    svg.appendChild(svgEl("circle", { cx: last[0], cy: last[1], r: "4", fill: "#6ee7b7" }));
  }

  function renderThermalSvg(samples) {
    const svg = byId("chart-thermal");
    if (!svg) return;
    while (svg.firstChild) svg.removeChild(svg.firstChild);

    const w = 600;
    const h = 180;
    const padX = 12;
    const padY = 18;
    const innerW = w - padX * 2;
    const innerH = h - padY * 2;

    if (!samples || samples.length === 0) {
      const txt = svgEl("text", {
        x: w / 2,
        y: h / 2,
        fill: "#64748b",
        "text-anchor": "middle",
        "font-size": "13",
      });
      txt.textContent = "Aguardando amostras térmicas...";
      svg.appendChild(txt);
      return;
    }

    const tempScaleMax = 105;
    const mapY = (val, maxVal) => padY + innerH - Math.min(1, Math.max(0, val / maxVal)) * innerH;

    // 82C warning & 90C critical reference lines
    for (const [deg, color, label] of [
      [82, "#f59e0b", "82C"],
      [90, "#ef4444", "90C"],
    ]) {
      const yRef = mapY(deg, tempScaleMax);
      svg.appendChild(
        svgEl("line", {
          x1: padX,
          y1: yRef.toFixed(1),
          x2: w - padX,
          y2: yRef.toFixed(1),
          stroke: color,
          "stroke-opacity": "0.45",
          "stroke-dasharray": "4 4",
          "stroke-width": "1",
        })
      );
      const tLbl = svgEl("text", {
        x: w - padX - 28,
        y: (yRef - 3).toFixed(1),
        fill: color,
        "font-size": "10",
      });
      tLbl.textContent = label;
      svg.appendChild(tLbl);
    }

    const tempPts = [];
    const wattPts = [];
    samples.forEach((s, i) => {
      const x = samples.length === 1 ? padX + innerW / 2 : padX + (i / (samples.length - 1)) * innerW;
      if (s.cpu_temp_c !== null && s.cpu_temp_c !== undefined) {
        tempPts.push([x, mapY(Number(s.cpu_temp_c), tempScaleMax)]);
      }
      if (s.package_power_watts !== null && s.package_power_watts !== undefined) {
        wattPts.push([x, mapY(Number(s.package_power_watts), 50)]);
      }
    });

    if (tempPts.length > 0) {
      const d = tempPts.map((p, idx) => `${idx === 0 ? "M" : "L"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
      svg.appendChild(
        svgEl("path", { d, fill: "none", stroke: "#38bdf8", "stroke-width": "2.2", "stroke-linecap": "round" })
      );
    }
    if (wattPts.length > 0) {
      const d = wattPts.map((p, idx) => `${idx === 0 ? "M" : "L"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
      svg.appendChild(
        svgEl("path", { d, fill: "none", stroke: "#a78bfa", "stroke-width": "2.0", "stroke-linecap": "round" })
      );
    }

    const latest = samples[samples.length - 1];
    const tStr = latest.cpu_temp_c != null ? `${formatNumber(latest.cpu_temp_c, 1)} C` : "N/A";
    const wStr = latest.package_power_watts != null ? `${formatNumber(latest.package_power_watts, 1)} W` : "N/A";
    setText("chart-thermal-meta", `Temp: ${tStr} | Power: ${wStr}`);
  }

  function safeHttpsUrl(url) {
    if (typeof url !== "string") return null;
    const trimmed = url.trim();
    return trimmed.startsWith("https://") && trimmed.length > 8 ? trimmed : null;
  }

  function updateUnmineablePanel(pool) {
    if (!pool) return;
    const coin = String(pool.coin || "SOL");
    const net = String(pool.network || coin);
    const provider = String(pool.provider || "unmineable");
    const addr = String(pool.address_masked || "-");
    setText("unm-meta", `${provider} · ${coin}/${net} · ${addr}`);

    if (pool.auto_pay === true) {
      setText("unm-autopay", "AUTO-PAY ON");
    } else if (pool.auto_pay === false) {
      setText("unm-autopay", "AUTO-PAY OFF");
    } else {
      setText("unm-autopay", "AUTO-PAY --");
    }

    setText(
      "unm-fee",
      pool.mining_fee_pct != null ? `FEE ${Number(pool.mining_fee_pct)}%` : "FEE --"
    );

    const rep = Number(pool.reported_hashrate_hs || 0);
    const eff = Number(pool.effective_hashrate_hs || 0);
    setText("unm-hashrate", `${formatNumber(rep, 1)} / ${formatNumber(eff, 1)} H/s`);
    setText("unm-workers-online", String(pool.workers_online || 0));

    setText("unm-rewarded-24h", `${formatNumber(pool.rewarded_24h || 0, 8)} ${coin}`);
    setText(
      "unm-rewarded-hist",
      `7d: ${formatNumber(pool.rewarded_7d || 0, 8)} · 30d: ${formatNumber(pool.rewarded_30d || 0, 8)}`
    );
    setText("unm-paid-total", formatNumber(pool.paid_total || 0, 6));

    const link = byId("unm-link");
    const safeUrl = safeHttpsUrl(pool.dashboard_url);
    if (link && safeUrl) {
      link.setAttribute("href", safeUrl);
      link.setAttribute("target", "_blank");
      link.setAttribute("rel", "noopener noreferrer");
      link.classList.remove("muted");
      link.removeAttribute("aria-disabled");
      link.textContent = "Abrir no unMineable ↗";
    }

    const tbody = byId("unm-workers-tbody");
    if (!tbody) return;
    while (tbody.firstChild) tbody.removeChild(tbody.firstChild);

    const workers = Array.isArray(pool.workers) ? pool.workers : [];
    if (workers.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 6;
      td.className = "muted";
      td.textContent = "Aguardando telemetria de workers da unMineable...";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const w of workers) {
      const tr = document.createElement("tr");
      const lastSec = w.last_seen_ms ? Number(w.last_seen_ms) / 1000 : null;
      const cells = [
        String(w.name || "-"),
        String(w.algorithm || "-"),
        w.online ? "ONLINE" : "OFFLINE",
        formatNumber(w.reported_hs || 0, 1),
        formatNumber(w.calculated_hs || 0, 1),
        lastSec ? formatTime(lastSec) : "-",
      ];
      for (const val of cells) {
        const td = document.createElement("td");
        td.textContent = val;
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
  }

  function updatePayoutTable(rows) {
    const tbody = byId("payouts-tbody");
    if (!tbody) return;
    while (tbody.firstChild) tbody.removeChild(tbody.firstChild);

    if (!rows || rows.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 5;
      td.className = "muted";
      td.textContent = "No conciliated payouts recorded yet.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const row of rows) {
      const tr = document.createElement("tr");
      const cells = [
        `${row.coin || "-"}/${row.network || "-"}`,
        formatNumber(row.amount || 0, 6),
        String(row.status || "-"),
        String(row.txid || "-"),
        formatTime(row.pool_seen_at),
      ];
      cells.forEach((val, idx) => {
        const td = document.createElement("td");
        if (idx === 3) {
          const code = document.createElement("code");
          code.textContent = val;
          td.appendChild(code);
        } else {
          td.textContent = val;
        }
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    }
  }

  function updateAuditFeed(rows) {
    const list = byId("audit-feed");
    if (!list) return;
    while (list.firstChild) list.removeChild(list.firstChild);

    if (!rows || rows.length === 0) {
      const li = document.createElement("li");
      li.className = "muted";
      li.textContent = "No audit events recorded yet.";
      list.appendChild(li);
      return;
    }

    for (const row of rows.slice(0, 8)) {
      const li = document.createElement("li");
      const badge = document.createElement("span");
      badge.className = "audit-sev";
      badge.textContent = `[${String(row.severity || "INFO").toUpperCase()}] ${formatTime(row.recorded_at)}`;
      const msg = document.createElement("span");
      msg.textContent = ` ${row.event_type || "event"}: ${row.message || ""}`;
      li.appendChild(badge);
      li.appendChild(msg);
      list.appendChild(li);
    }
  }

  function updateClusterPanel(cluster) {
    if (!cluster) return;
    const fin = cluster.financial || {};
    const coin = String(fin.coin || "SOL");
    setText(
      "cluster-combined-hs",
      `${formatNumber(fin.combined_total_hashrate_hs || 0, 1)} H/s`
    );
    setText(
      "cluster-est-daily",
      `${formatNumber(fin.estimated_daily_coin || 0, 8)} ${coin}`
    );
    setText(
      "cluster-est-monthly",
      `${formatNumber(fin.estimated_monthly_coin || 0, 8)} ${coin}`
    );

    const tbody = byId("cluster-nodes-tbody");
    if (!tbody) return;
    while (tbody.firstChild) tbody.removeChild(tbody.firstChild);

    const nodes = Array.isArray(cluster.nodes) ? cluster.nodes : [];
    if (nodes.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 7;
      td.className = "muted";
      td.textContent = "No cluster nodes registered yet.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const node of nodes) {
      const tel = node.telemetry || {};
      const cpuHs = formatNumber(tel.cpu_hashrate_hs || 0, 1);
      const igpuHs = formatNumber(tel.igpu_hashrate_hs || 0, 1);
      const tempVal = tel.cpu_temp_c != null ? `${formatNumber(tel.cpu_temp_c, 1)} C` : "N/A";
      const wattsVal =
        tel.package_power_watts != null ? `${formatNumber(tel.package_power_watts, 1)} W` : "N/A";
      let powerLabel = "AC / N/A";
      if (tel.ac_connected === true) {
        powerLabel = tel.battery_pct != null ? `AC (${tel.battery_pct}%)` : "AC";
      } else if (tel.ac_connected === false) {
        powerLabel = tel.battery_pct != null ? `BATTERY (${tel.battery_pct}%)` : "BATTERY";
      }

      const tr = document.createElement("tr");
      const cells = [
        String(node.worker_name || "-"),
        `${node.role || "node"} / ${node.platform || "-"}`,
        `${cpuHs} / ${igpuHs}`,
        tempVal,
        wattsVal,
        powerLabel,
        String(node.status || (node.online ? "healthy" : "offline")).toUpperCase(),
      ];
      for (const val of cells) {
        const td = document.createElement("td");
        td.textContent = val;
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
  }

  async function refreshDashboard() {
    try {
      const [statusRes, historyRes, clusterRes] = await Promise.all([
        fetch("/api/v1/status", { cache: "no-store" }),
        fetch("/api/v1/history?limit=90", { cache: "no-store" }),
        fetch("/api/cluster", { cache: "no-store" }),
      ]);
      if (statusRes.ok) {
        const data = await statusRes.json();
        const snap = data.snapshot || {};
        const miner = snap.miner || {};
        const hw = snap.hardware || {};
        const pool = snap.pool || {};
        const summary = data.ledger_summary || {};

        const isRunning = Boolean(miner.running) && !Boolean(miner.paused);
        setText("kpi-state", isRunning ? "RUNNING" : miner.paused ? "PAUSED" : "STOPPED");
        const hs = Number(miner.hashrate_hs || 0);
        const threads = Number(miner.threads || 0);
        setText("kpi-hashrate", `${formatNumber(hs, 1)} H/s (${threads}T)`);
        setText("kpi-thermal-state", String(snap.thermal_state || "UNKNOWN"));

        const temp = hw.cpu_temp_c ?? hw.soc_temp_c;
        const watts = hw.package_power_watts;
        setText(
          "kpi-temp-power",
          `${temp != null ? formatNumber(temp, 1) + " °C" : "N/A"} / ${watts != null ? formatNumber(watts, 1) + " W" : "N/A"}`
        );
        setText(
          "kpi-efficiency",
          watts && Number(watts) > 0 ? `${formatNumber(hs / Number(watts), 1)} H/s/W` : "N/A"
        );

        const unpaid = Number(pool.unpaid_balance || 0);
        const thresh = Number(pool.payout_threshold || 0);
        const pct =
          pool.payout_progress_pct != null
            ? Number(pool.payout_progress_pct)
            : thresh > 0
              ? Math.min(100, (unpaid / thresh) * 100)
              : 0;
        setText(
          "kpi-unpaid",
          `${formatNumber(unpaid, 6)} / ${formatNumber(thresh, 6)} (${formatNumber(pct, 1)}%)`
        );
        const bar = byId("payout-bar-fill");
        if (bar) {
          bar.style.width = `${Math.max(0, Math.min(100, pct)).toFixed(1)}%`;
        }
        setText("kpi-samples", String(summary.telemetry_samples || 0));
        setText(
          "kpi-shares",
          `${Number(miner.accepted_shares || 0)} ok / ${Number(miner.rejected_shares || 0)} rej`
        );

        updateUnmineablePanel(pool);
        updatePayoutTable(data.recent_payouts || []);
        updateAuditFeed(data.recent_audits || []);
        setText("last-sync", `Synced at ${new Date().toLocaleTimeString()}`);
      }
      if (historyRes.ok) {
        const hist = await historyRes.json();
        const samples = hist.samples || [];
        renderHashrateSvg(samples);
        renderThermalSvg(samples);
      }
      if (clusterRes.ok) {
        const clusterData = await clusterRes.json();
        updateClusterPanel(clusterData);
      }
    } catch (_) {
      setText("last-sync", "Sync paused (connection unavailable)");
    }
  }

  async function sendControl(action) {
    let token = window.sessionStorage.getItem("m4miner_control_token") || "";
    if (!token) {
      token = window.prompt("Informe o CONTROL_PLANE_TOKEN para controle remoto:") || "";
      if (!token) return;
      window.sessionStorage.setItem("m4miner_control_token", token);
    }
    const res = await fetch(`/api/v1/control/${action}`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    });
    if (res.status === 401 || res.status === 403) {
      window.sessionStorage.removeItem("m4miner_control_token");
      setText("control-msg", "Token inválido ou não autorizado.");
      return;
    }
    if (res.ok) {
      setText("control-msg", `Comando '${action}' enviado com sucesso.`);
      await refreshDashboard();
    } else {
      setText("control-msg", `Falha ao enviar '${action}' (HTTP ${res.status}).`);
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    const pauseBtn = byId("btn-pause");
    const resumeBtn = byId("btn-resume");
    if (pauseBtn) pauseBtn.addEventListener("click", () => sendControl("pause"));
    if (resumeBtn) resumeBtn.addEventListener("click", () => sendControl("resume"));
    refreshDashboard();
    window.setInterval(refreshDashboard, POLL_MS);
  });
})();
