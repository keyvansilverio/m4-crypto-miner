"use strict";

(function () {
  const SVG_NS = "http://www.w3.org/2000/svg";
  const POLL_MS = 5000;
  const MARKET_TTL_MS = 60000;

  const state = {
    view: window.localStorage.getItem("cm_view") || "dashboard",
    currency: window.localStorage.getItem("cm_currency") || "USD",
    market: null,
    marketFetchedAt: 0,
    lastStatus: null,
    lastHistory: [],
    lastCluster: null,
    setupTouched: false,
  };

  function byId(id) {
    return document.getElementById(id);
  }

  function setText(id, value) {
    const el = byId(id);
    if (el) {
      el.textContent = value;
    }
  }

  function clearEl(el) {
    while (el && el.firstChild) {
      el.removeChild(el.firstChild);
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

  function formatFiat(valUsd, rateBrl, currency, digits) {
    if (valUsd === null || valUsd === undefined || Number.isNaN(Number(valUsd))) {
      return "--";
    }
    const d = digits != null ? digits : 4;
    if (currency === "BRL") {
      if (!rateBrl) return "--";
      return `R$ ${formatNumber(Number(valUsd) * Number(rateBrl), d)}`;
    }
    return `$${formatNumber(Number(valUsd), d)}`;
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

  function safeHttpsUrl(url) {
    if (typeof url !== "string") return null;
    const trimmed = url.trim();
    return trimmed.startsWith("https://") && trimmed.length > 8 ? trimmed : null;
  }

  function switchView(viewName) {
    const valid = ["dashboard", "tracker", "pool", "history", "assistant"];
    const target = valid.includes(viewName) ? viewName : "dashboard";
    state.view = target;
    window.localStorage.setItem("cm_view", target);

    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === target);
    });
    document.querySelectorAll(".view-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `view-${target}`);
    });
  }

  function renderHorizontalBars(containerId, items, emptyText) {
    const box = byId(containerId);
    if (!box) return;
    clearEl(box);

    if (!items || items.length === 0) {
      const msg = document.createElement("div");
      msg.className = "muted";
      msg.textContent = emptyText;
      box.appendChild(msg);
      return;
    }

    const maxVal = Math.max(...items.map((x) => Number(x.value || 0)), 1);
    for (const item of items) {
      const row = document.createElement("div");
      row.className = "hbar-row";

      const lbl = document.createElement("div");
      lbl.className = "hbar-label";
      lbl.textContent = item.label;

      const track = document.createElement("div");
      track.className = "hbar-track";
      const fill = document.createElement("div");
      fill.className = "hbar-fill";
      const pct = Math.max(2, Math.min(100, (Number(item.value || 0) / maxVal) * 100));
      fill.style.width = `${pct.toFixed(1)}%`;
      track.appendChild(fill);

      const val = document.createElement("div");
      val.className = "hbar-val";
      val.textContent = item.display;

      row.appendChild(lbl);
      row.appendChild(track);
      row.appendChild(val);
      box.appendChild(row);
    }
  }

  function renderHashrateSvg(samples) {
    const svg = byId("chart-hashrate");
    if (!svg) return;
    clearEl(svg);

    const w = 600;
    const h = 190;
    const padX = 12;
    const padY = 18;
    const innerW = w - padX * 2;
    const innerH = h - padY * 2;

    if (!samples || samples.length === 0) {
      const txt = svgEl("text", {
        x: w / 2,
        y: h / 2,
        fill: "#8b9b92",
        "text-anchor": "middle",
        "font-size": "13",
      });
      txt.textContent = "Waiting for hashrate telemetry samples...";
      svg.appendChild(txt);
      setText("chart-hashrate-meta", "Peak: 0 H/s | Avg: 0 H/s");
      return;
    }

    const byWorker = {};
    for (const s of samples) {
      const w = String(s.worker_name || "mac_mini_m4");
      if (!byWorker[w]) byWorker[w] = [];
      byWorker[w].push(s);
    }
    const workerNames = Object.keys(byWorker);
    const primaryVals = samples.map((s) => Number(s.hashrate_hs || 0));
    const maxV = Math.max(...primaryVals, 100);
    const palette = ["#2dd48f", "#38bdf8", "#a855f7", "#facc15"];

    const latestParts = workerNames.map((w) => {
      const arr = byWorker[w];
      const last = Number(arr[arr.length - 1].hashrate_hs || 0);
      return `${w}: ${formatNumber(last, 0)}`;
    });
    setText("chart-hashrate-meta", `${latestParts.join(" · ")} H/s`);

    const defs = svgEl("defs");
    const grad = svgEl("linearGradient", { id: "hsGrad", x1: "0", y1: "0", x2: "0", y2: "1" });
    grad.appendChild(svgEl("stop", { offset: "0%", "stop-color": "#22c55e", "stop-opacity": "0.35" }));
    grad.appendChild(svgEl("stop", { offset: "100%", "stop-color": "#22c55e", "stop-opacity": "0.02" }));
    defs.appendChild(grad);
    svg.appendChild(defs);

    workerNames.forEach((wName, wIdx) => {
      const series = byWorker[wName];
      const vals = series.map((s) => Number(s.hashrate_hs || 0));
      const pts = vals.map((v, i) => {
        const x = series.length === 1 ? padX + innerW / 2 : padX + (i / (series.length - 1)) * innerW;
        const y = padY + innerH - (v / (maxV || 1)) * innerH;
        return [x, y];
      });
      const lineD = pts
        .map((p, idx) => `${idx === 0 ? "M" : "L"}${p[0].toFixed(1)},${p[1].toFixed(1)}`)
        .join(" ");
      if (wIdx === 0 && pts.length > 0) {
        const areaD = `${lineD} L${pts[pts.length - 1][0].toFixed(1)},${(padY + innerH).toFixed(1)} L${pts[0][0].toFixed(1)},${(padY + innerH).toFixed(1)} Z`;
        svg.appendChild(svgEl("path", { d: areaD, fill: "url(#hsGrad)" }));
      }
      const color = palette[wIdx % palette.length];
      svg.appendChild(
        svgEl("path", {
          d: lineD,
          fill: "none",
          stroke: color,
          "stroke-width": "2.2",
          "stroke-linecap": "round",
          "stroke-linejoin": "round",
        })
      );
      if (pts.length > 0) {
        const last = pts[pts.length - 1];
        svg.appendChild(svgEl("circle", { cx: last[0], cy: last[1], r: "3.5", fill: color }));
      }
    });
  }

  function renderThermalSvg(samples) {
    const svg = byId("chart-thermal");
    if (!svg) return;
    clearEl(svg);

    const w = 600;
    const h = 190;
    const padX = 12;
    const padY = 18;
    const innerW = w - padX * 2;
    const innerH = h - padY * 2;

    if (!samples || samples.length === 0) {
      const txt = svgEl("text", {
        x: w / 2,
        y: h / 2,
        fill: "#8b9b92",
        "text-anchor": "middle",
        "font-size": "13",
      });
      txt.textContent = "Waiting for thermal samples...";
      svg.appendChild(txt);
      return;
    }

    const tempScaleMax = 105;
    const mapY = (val, maxVal) => padY + innerH - Math.min(1, Math.max(0, val / maxVal)) * innerH;

    for (const [deg, color, label] of [
      [82, "#facc15", "82C"],
      [90, "#f87171", "90C"],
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

    const thermalSamples = samples.filter(
      (s) => s.cpu_temp_c != null || s.package_power_watts != null
    );
    const plotSeries = thermalSamples.length > 0 ? thermalSamples : samples;
    const tempPts = [];
    const wattPts = [];
    plotSeries.forEach((s, i) => {
      const x =
        plotSeries.length === 1 ? padX + innerW / 2 : padX + (i / (plotSeries.length - 1)) * innerW;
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
        svgEl("path", { d, fill: "none", stroke: "#2dd48f", "stroke-width": "2.2", "stroke-linecap": "round" })
      );
    }
    if (wattPts.length > 0) {
      const d = wattPts.map((p, idx) => `${idx === 0 ? "M" : "L"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
      svg.appendChild(
        svgEl("path", { d, fill: "none", stroke: "#a855f7", "stroke-width": "2.0", "stroke-linecap": "round" })
      );
    }

    const latest = plotSeries[plotSeries.length - 1];
    const tStr = latest.cpu_temp_c != null ? `${formatNumber(latest.cpu_temp_c, 1)} C` : "N/A";
    const wStr = latest.package_power_watts != null ? `${formatNumber(latest.package_power_watts, 1)} W` : "N/A";
    setText("chart-thermal-meta", `Temp: ${tStr} | Power: ${wStr}`);
  }

  function makePill(text, status) {
    const span = document.createElement("span");
    const upper = String(status || "").toUpperCase();
    span.className = "pill";
    if (upper.includes("OFFLINE") || upper.includes("CRITICAL") || upper.includes("BATTERY")) {
      span.classList.add("pill-red");
    } else if (upper.includes("THROTTL") || upper.includes("PAUSED") || upper.includes("COOLDOWN")) {
      span.classList.add("pill-amber");
    }
    span.textContent = text;
    return span;
  }

  function updateUnmineablePanel(pool) {
    if (!pool) return;
    const coin = String(pool.coin || "SOL");
    const net = String(pool.network || coin);
    const provider = String(pool.provider || "unmineable");
    const addr = String(pool.address_masked || "-");
    setText("unm-meta", `${provider} · ${coin}/${net} · ${addr}`);

    setText(
      "unm-autopay",
      pool.auto_pay === true ? "AUTO-PAY ON" : pool.auto_pay === false ? "AUTO-PAY OFF" : "AUTO-PAY --"
    );
    setText(
      "unm-fee",
      pool.mining_fee_pct != null ? `FEE ${Number(pool.mining_fee_pct)}%` : "FEE --"
    );

    const rep = Number(pool.reported_hashrate_hs || 0);
    const eff = Number(pool.effective_hashrate_hs || 0);
    setText("unm-hashrate", `${formatNumber(rep, 1)} / ${formatNumber(eff, 1)} H/s`);
    setText("unm-workers-online", String(pool.workers_online || 0));

    const rew24 = Number(pool.rewarded_24h || 0);
    const rew7d = Number(pool.rewarded_7d || 0);
    const rew30d = Number(pool.rewarded_30d || 0);
    setText("unm-rewarded-24h", `${formatNumber(rew24, 8)} ${coin}`);
    setText("unm-rewarded-hist", `7d: ${formatNumber(rew7d, 8)} · 30d: ${formatNumber(rew30d, 8)}`);
    setText("unm-paid-total", formatNumber(pool.paid_total || 0, 6));

    setText("mine-24h", formatNumber(rew24, 6));
    setText("mine-7d", formatNumber(rew7d, 6));
    setText("mine-30d", formatNumber(rew30d, 6));
    setText("hist-24h", formatNumber(rew24, 6));
    setText("hist-7d", formatNumber(rew7d, 6));
    setText("hist-30d", formatNumber(rew30d, 6));
    setText("pool-expected-banner", `${formatNumber(rew24, 6)} ${coin}/day`);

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

    const workers = Array.isArray(pool.workers) ? pool.workers : [];
    const totalCalc = workers.reduce((s, w) => s + Number(w.calculated_hs || w.reported_hs || 0), 0);
    const distItems = workers.map((w) => {
      const val = Number(w.calculated_hs || w.reported_hs || 0);
      const pct = totalCalc > 0 ? (val / totalCalc) * 100 : 0;
      return {
        label: `${w.name || "-"} (${w.algorithm || "rx"})`,
        value: val,
        display: `${formatNumber(val, 0)} H/s (${pct.toFixed(0)}%)`,
      };
    });
    renderHorizontalBars("pool-dist-bars", distItems, "Waiting for active pool workers...");

    const tbody = byId("unm-workers-tbody");
    if (!tbody) return;
    clearEl(tbody);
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
      const statusText = w.online ? "ONLINE" : "OFFLINE";
      const vals = [
        String(w.name || "-"),
        String(w.algorithm || "-"),
        statusText,
        formatNumber(w.reported_hs || 0, 1),
        formatNumber(w.calculated_hs || 0, 1),
        lastSec ? formatTime(lastSec) : "-",
      ];
      vals.forEach((v, idx) => {
        const td = document.createElement("td");
        if (idx === 2) {
          td.appendChild(makePill(v, v));
        } else {
          td.textContent = v;
        }
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    }
  }

  function updatePayoutTable(rows) {
    const tbody = byId("payouts-tbody");
    if (!tbody) return;
    clearEl(tbody);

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
        } else if (idx === 2) {
          td.appendChild(makePill(val.toUpperCase(), val));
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
    clearEl(list);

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
    const totalHs = Number(fin.combined_total_hashrate_hs || 0);
    setText("cluster-combined-hs", `${formatNumber(totalHs, 1)} H/s`);
    if (totalHs > 0) {
      setText("kpi-hashrate", `${formatNumber(totalHs, 1)} H/s`);
    }
    setText("cluster-est-daily", `${formatNumber(fin.estimated_daily_coin || 0, 8)} ${coin}`);
    setText("cluster-est-monthly", `${formatNumber(fin.estimated_monthly_coin || 0, 8)} ${coin}`);

    const nodes = Array.isArray(cluster.nodes) ? cluster.nodes : [];
    const onlineCount = nodes.filter((n) => n.online).length;
    setText("kpi-fleet-count", `${onlineCount}/${nodes.length} nodes online`);

    const tbody = byId("cluster-nodes-tbody");
    if (!tbody) return;
    clearEl(tbody);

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
      const health = String(node.status || (node.online ? "healthy" : "offline")).toUpperCase();

      const tr = document.createElement("tr");
      const cells = [
        String(node.worker_name || "-"),
        `${node.role || "node"} / ${node.platform || "-"}`,
        `${cpuHs} / ${igpuHs}`,
        tempVal,
        wattsVal,
        powerLabel,
        health,
      ];
      cells.forEach((val, idx) => {
        const td = document.createElement("td");
        if (idx === 6) {
          td.appendChild(makePill(val, val));
        } else {
          td.textContent = val;
        }
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    }
  }

  function updateHistoryView(samples, pool) {
    const coin = String((pool && pool.coin) || "SOL");
    const rew24 = Number((pool && pool.rewarded_24h) || 0);
    const unpaid = Number((pool && pool.unpaid_balance) || 0);
    const threshold = Number((pool && pool.payout_threshold) || 0);

    setText("proj-daily", `${formatNumber(rew24, 6)} ${coin}`);
    setText("proj-weekly", `${formatNumber(rew24 * 7, 6)} ${coin}`);
    setText("proj-monthly", `${formatNumber(rew24 * 30, 6)} ${coin}`);
    if (rew24 > 0 && threshold > unpaid) {
      const daysLeft = (threshold - unpaid) / rew24;
      setText("proj-payout-eta", `~${formatNumber(daysLeft, 1)} days`);
    } else if (threshold > 0 && unpaid >= threshold) {
      setText("proj-payout-eta", "Ready now");
    } else {
      setText("proj-payout-eta", "--");
    }

    if (!samples || samples.length === 0) {
      renderHorizontalBars("history-bars", [], "Collecting telemetry history...");
      return;
    }

    const bucketCount = Math.min(8, samples.length);
    const step = Math.max(1, Math.floor(samples.length / bucketCount));
    const bars = [];
    for (let i = 0; i < samples.length; i += step) {
      const slice = samples.slice(i, i + step);
      const avg = slice.reduce((acc, s) => acc + Number(s.hashrate_hs || 0), 0) / slice.length;
      const last = slice[slice.length - 1];
      bars.push({
        label: formatTime(last.recorded_at),
        value: avg,
        display: `${formatNumber(avg, 0)} H/s`,
      });
    }
    renderHorizontalBars("history-bars", bars.reverse().slice(0, 8), "Collecting telemetry history...");
  }

  function getTotalWatts(cluster, snap) {
    const nodes = (cluster && Array.isArray(cluster.nodes) && cluster.nodes) || [];
    const sumNodes = nodes.reduce((acc, n) => {
      const w = n.telemetry && n.telemetry.package_power_watts;
      return acc + (w != null ? Number(w) : 0);
    }, 0);
    if (sumNodes > 0) return sumNodes;
    return Number((snap && snap.hardware && snap.hardware.package_power_watts) || 0);
  }

  function getTotalHashrate(cluster, snap) {
    const fin = (cluster && cluster.financial) || {};
    if (fin.combined_total_hashrate_hs && Number(fin.combined_total_hashrate_hs) > 0) {
      return Number(fin.combined_total_hashrate_hs);
    }
    return Number((snap && snap.miner && snap.miner.hashrate_hs) || 0);
  }

  function renderProfitabilityAndAssistant() {
    const statusData = state.lastStatus;
    const snap = (statusData && statusData.snapshot) || {};
    const pool = snap.pool || {};
    const cluster = state.lastCluster;
    const mkt = state.market;
    const cur = state.currency;
    const rateBrl = mkt && mkt.usd_brl_rate ? Number(mkt.usd_brl_rate) : null;
    const coin = String(pool.coin || (mkt && mkt.coin) || "SOL");

    // Market cards
    if (mkt && mkt.available) {
      setText("mkt-usd", mkt.price_usd != null ? `$${formatNumber(mkt.price_usd, 2)}` : "--");
      setText("mkt-brl", mkt.price_brl != null ? `R$ ${formatNumber(mkt.price_brl, 2)}` : "--");
      const chg = mkt.change_24h_pct != null ? Number(mkt.change_24h_pct) : null;
      const chgEl = byId("mkt-chg");
      if (chgEl) {
        chgEl.textContent = chg != null ? `${chg >= 0 ? "+" : ""}${formatNumber(chg, 2)}%` : "--";
        chgEl.className = `val ${chg != null && chg >= 0 ? "text-emerald" : "text-red"}`;
      }
      if (mkt.low_24h_usd != null && mkt.high_24h_usd != null) {
        setText("mkt-range", `24h: $${formatNumber(mkt.low_24h_usd, 2)} - $${formatNumber(mkt.high_24h_usd, 2)}`);
      }
    }

    // Hydrate Assistant setup inputs if untouched
    const liveHs = getTotalHashrate(cluster, snap);
    const liveWatts = getTotalWatts(cluster, snap);
    const liveFee = pool.mining_fee_pct != null ? Number(pool.mining_fee_pct) : 1.0;

    const hsIn = byId("cfg-hashrate");
    const wIn = byId("cfg-watts");
    const kwhIn = byId("cfg-kwh");
    const feeIn = byId("cfg-fee");
    const hwIn = byId("cfg-hwcost");

    if (kwhIn && !kwhIn.value) {
      kwhIn.value = window.localStorage.getItem("cm_kwh") || (cur === "BRL" ? "0.95" : "0.15");
    }
    if (hwIn && !hwIn.value) {
      hwIn.value = window.localStorage.getItem("cm_hwcost") || "0";
    }
    if (!state.setupTouched) {
      if (hsIn) hsIn.value = liveHs > 0 ? liveHs.toFixed(0) : "0";
      if (wIn) wIn.value = liveWatts > 0 ? liveWatts.toFixed(1) : "0";
      if (feeIn) feeIn.value = String(liveFee);
    }
    setText("cfg-kwh-unit", `${cur}/kWh`);

    const setupWatts = Number((wIn && wIn.value) || liveWatts || 0);
    const kwhRate = Number((kwhIn && kwhIn.value) || 0);
    const kwhDailyLocal = (setupWatts / 1000) * 24 * kwhRate;
    const kwhDailyUsd = cur === "BRL" ? (rateBrl ? kwhDailyLocal / rateBrl : 0) : kwhDailyLocal;

    const rew24 = Number(pool.rewarded_24h || 0);
    const revDailyUsd = mkt && mkt.price_usd != null ? rew24 * Number(mkt.price_usd) : null;
    const netDailyUsd = revDailyUsd != null ? revDailyUsd - kwhDailyUsd : null;

    setText("prof-rev", revDailyUsd != null ? formatFiat(revDailyUsd, rateBrl, cur, 4) : "--");
    setText("prof-rev-sub", `${formatNumber(rew24, 6)} ${coin} / day`);
    setText("prof-elec", `-${formatFiat(kwhDailyUsd, rateBrl, cur, 4)}`);
    setText("prof-elec-sub", `${formatNumber(setupWatts, 1)} W · 24h`);

    const netEl = byId("prof-net");
    if (netEl) {
      if (netDailyUsd != null) {
        const prefix = netDailyUsd >= 0 ? "+" : "-";
        netEl.textContent = `${prefix}${formatFiat(Math.abs(netDailyUsd), rateBrl, cur, 4)}`;
        netEl.className = `val ${netDailyUsd >= 0 ? "text-emerald" : "text-red"}`;
      } else {
        netEl.textContent = "--";
        netEl.className = "val";
      }
    }

    // Dynamic Assistant Analysis
    const list = byId("assistant-analysis");
    if (!list) return;
    clearEl(list);
    const notes = [];
    if (netDailyUsd != null) {
      const absStr = formatFiat(Math.abs(netDailyUsd), rateBrl, cur, 4);
      notes.push(
        netDailyUsd >= 0
          ? `Net positive today: +${absStr}/day after ${formatNumber(setupWatts, 1)} W power.`
          : `Mining below power break-even: -${absStr}/day at ${kwhRate} ${cur}/kWh.`
      );
    }
    if (rew24 > 0 && kwhDailyUsd > 0) {
      const breakEvenUsd = kwhDailyUsd / rew24;
      notes.push(
        `Break-even ${coin} price: ${formatFiat(breakEvenUsd, rateBrl, cur, 2)} (current: ${formatFiat(mkt && mkt.price_usd, rateBrl, cur, 2)}).`
      );
    }
    if (liveFee >= 1.0) {
      notes.push("Tip: Set referral_code (#REF_CODE) to cut unMineable pool fee from 1.0% to 0.75%.");
    }
    const nodes = (cluster && Array.isArray(cluster.nodes) && cluster.nodes) || [];
    for (const n of nodes) {
      if (!n.online) {
        notes.push(
          `Satellite ${n.worker_name || n.url} is OFFLINE (${n.last_error || "unreachable"}) — check Windows Private Firewall TCP 8788.`
        );
      }
    }
    if (Number(snap.miner && snap.miner.threads) <= 6 && liveHs > 0 && liveHs < 1000) {
      notes.push("Mac Mini M4 is running on E-cores (Background mode, ultra-low wattage). Switch launchd ProcessType to Standard for ~4x RandomX speed.");
    }
    if (notes.length === 0) {
      notes.push("Fleet operating cleanly within thermal and financial targets.");
    }
    for (const text of notes) {
      const li = document.createElement("li");
      li.textContent = text;
      list.appendChild(li);
    }
  }

  async function refreshMarket(coin) {
    const now = Date.now();
    if (state.market && state.market.coin === coin && now - state.marketFetchedAt < MARKET_TTL_MS) {
      return;
    }
    try {
      const res = await fetch(`/api/v1/market?coin=${encodeURIComponent(coin)}`, { cache: "no-store" });
      if (res.ok) {
        state.market = await res.json();
        state.marketFetchedAt = now;
      }
    } catch (_) {
      // keep existing market cache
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
        state.lastStatus = data;
        const snap = data.snapshot || {};
        const miner = snap.miner || {};
        const hw = snap.hardware || {};
        const pool = snap.pool || {};
        const summary = data.ledger_summary || {};

        const isRunning = Boolean(miner.running) && !Boolean(miner.paused);
        const stateEl = byId("kpi-state");
        if (stateEl) {
          stateEl.textContent = isRunning ? "RUNNING" : miner.paused ? "PAUSED" : "STOPPED";
          stateEl.className = `val ${isRunning ? "text-emerald" : "text-amber"}`;
        }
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
        await refreshMarket(String(pool.coin || "SOL"));
      }
      if (historyRes.ok) {
        const hist = await historyRes.json();
        state.lastHistory = hist.samples || [];
        renderHashrateSvg(state.lastHistory);
        renderThermalSvg(state.lastHistory);
      }
      if (clusterRes.ok) {
        state.lastCluster = await clusterRes.json();
        updateClusterPanel(state.lastCluster);
      }
      const poolObj = (state.lastStatus && state.lastStatus.snapshot && state.lastStatus.snapshot.pool) || {};
      updateHistoryView(state.lastHistory, poolObj);
      renderProfitabilityAndAssistant();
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
    switchView(state.view);

    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });

    const curSel = byId("currency-select");
    if (curSel) {
      curSel.value = state.currency;
      curSel.addEventListener("change", () => {
        state.currency = curSel.value;
        window.localStorage.setItem("cm_currency", state.currency);
        renderProfitabilityAndAssistant();
      });
    }

    for (const id of ["cfg-hashrate", "cfg-watts", "cfg-kwh", "cfg-fee", "cfg-hwcost"]) {
      const inp = byId(id);
      if (inp) {
        inp.addEventListener("input", () => {
          state.setupTouched = true;
          if (id === "cfg-kwh") window.localStorage.setItem("cm_kwh", inp.value);
          if (id === "cfg-hwcost") window.localStorage.setItem("cm_hwcost", inp.value);
          renderProfitabilityAndAssistant();
        });
      }
    }

    const refreshBtn = byId("btn-refresh");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", () => {
        state.marketFetchedAt = 0;
        refreshDashboard();
      });
    }
    const pauseBtn = byId("btn-pause");
    const resumeBtn = byId("btn-resume");
    if (pauseBtn) pauseBtn.addEventListener("click", () => sendControl("pause"));
    if (resumeBtn) resumeBtn.addEventListener("click", () => sendControl("resume"));

    refreshDashboard();
    window.setInterval(refreshDashboard, POLL_MS);
  });
})();
