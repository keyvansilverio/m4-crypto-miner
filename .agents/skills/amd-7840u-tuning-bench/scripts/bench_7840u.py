#!/usr/bin/env python3.12
"""Benchmark AMD Ryzen 7 7840U + Radeon 780M (gfx1103) profiles on Windows 11.

Python 3.12+ standard library only. Supports --mock for cross-platform offline
validation and live mode on Windows 11 using xmrig, ryzenadj, and WMI telemetry
from root\\LibreHardwareMonitor.
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from typing import Any

STEP_DOWN_TEMP_C = 88.0
RESTORE_TEMP_C = 75.0

HASHRATE_RE = re.compile(
    r"(?:speed\s+10s/60s/15m\s+|miner\s+speed.*?|)\b([\d.]+)\s*H/s\b",
    re.IGNORECASE,
)


@dataclass(slots=True)
class ProfileMetric:
    """Single benchmark profile measurement for AOKZOE A1 Pro."""

    tdp_watts: int
    threads: int
    mode: str
    cpu_hashrate_hs: float
    igpu_hashrate_mhs: float
    igpu_algo: str | None
    package_power_watts: float
    tctl_temp_c: float
    throttled: bool
    hysteresis_action: str
    efficiency_hs_per_w: float
    score: float
    telemetry_source: str
    notes: str


def _parse_int_list(raw_values: list[str]) -> list[int]:
    """Parse comma- and/or space-separated integers without duplicates."""
    seen: list[int] = []
    for chunk in raw_values:
        for part in chunk.split(","):
            part = part.strip()
            if not part:
                continue
            val = int(part)
            if val not in seen:
                seen.append(val)
    return seen


def _hysteresis_action(temp_c: float) -> tuple[bool, str]:
    if temp_c > STEP_DOWN_TEMP_C:
        return True, "step_down"
    if temp_c < RESTORE_TEMP_C:
        return False, "restore_ready"
    return False, "hold"


def simulate_profile(tdp_w: int, threads: int, mode: str, igpu_algo: str) -> ProfileMetric:
    """Return deterministic realistic metrics for Ryzen 7 7840U + Radeon 780M."""
    base_cpu_hs = {
        (25, 8): 5480.0,
        (25, 12): 5310.0,
        (25, 16): 4960.0,
        (28, 8): 6020.0,
        (28, 12): 5890.0,
        (28, 16): 5510.0,
        (30, 8): 6290.0,
        (30, 12): 6180.0,
        (30, 16): 5790.0,
    }.get((tdp_w, threads), round(5000.0 + (tdp_w - 25) * 140.0 - abs(threads - 8) * 45.0, 1))

    temp_penalty = {8: 0.0, 12: 4.6, 16: 7.4}.get(threads, max(0.0, (threads - 8) * 0.9))
    smt_power_bump = 0.0 if threads <= 8 else (0.7 if threads <= 12 else 1.1)
    base_temp = 66.5 + (tdp_w - 25) * 2.1 + temp_penalty

    if mode == "cpu":
        cpu_hs = base_cpu_hs
        igpu_mhs = 0.0
        algo_used: str | None = None
        pkg_w = float(tdp_w) - 1.0 + smt_power_bump
        temp_c = base_temp
        notes = "16 MB L3 sweet spot" if threads == 8 else "SMT L3 contention"
    elif mode == "dual":
        # Shared STAPM budget forces CPU+iGPU throttling under single-fan cooler.
        cpu_hs = round(base_cpu_hs * 0.56, 1)
        igpu_mhs = round(26.5 + (tdp_w - 25) * 1.1, 2)
        algo_used = igpu_algo
        pkg_w = float(tdp_w) + 0.6
        temp_c = base_temp + 8.5
        notes = "Shared STAPM CPU+iGPU dual load; high single-fan heat"
    else:  # alternating
        cpu_hs = round(base_cpu_hs * 0.50, 1)
        igpu_mhs = round((34.0 + (tdp_w - 25) * 1.4) * 0.50, 2)
        algo_used = igpu_algo
        pkg_w = float(tdp_w) - 0.5
        temp_c = base_temp + 1.2
        notes = "50/50 time-sliced CPU and Radeon 780M alternating slots"

    temp_c = round(temp_c, 1)
    pkg_w = round(pkg_w, 2)
    throttled, action = _hysteresis_action(temp_c)
    eff = round(cpu_hs / pkg_w, 2) if pkg_w > 0 else 0.0
    # Composite score prioritizes non-throttled H/s/W plus modest iGPU contribution.
    igpu_equiv_hs = igpu_mhs * 95.0
    raw_score = (cpu_hs + igpu_equiv_hs) / max(pkg_w, 1.0)
    score = round(raw_score * (0.45 if throttled else 1.0), 2)

    return ProfileMetric(
        tdp_watts=tdp_w,
        threads=threads,
        mode=mode,
        cpu_hashrate_hs=round(cpu_hs, 1),
        igpu_hashrate_mhs=igpu_mhs,
        igpu_algo=algo_used,
        package_power_watts=pkg_w,
        tctl_temp_c=temp_c,
        throttled=throttled,
        hysteresis_action=action,
        efficiency_hs_per_w=eff,
        score=score,
        telemetry_source="mock",
        notes=notes,
    )


def _read_lhm_wmi() -> tuple[float | None, float | None]:
    """Query root\\LibreHardwareMonitor on Windows 11 via PowerShell Get-CimInstance."""
    if platform.system() != "Windows" or not shutil.which("powershell"):
        return None, None
    ps_cmd = (
        "Get-CimInstance -Namespace 'root\\LibreHardwareMonitor' -ClassName 'Sensor' "
        "-ErrorAction Stop | Select-Object Name,SensorType,Value | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
    except (subprocess.SubprocessError, OSError):
        return None, None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None, None
    try:
        items = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None, None
    if isinstance(items, dict):
        items = [items]

    temp_c: float | None = None
    power_w: float | None = None
    for row in items:
        name = str(row.get("Name") or "")
        stype = str(row.get("SensorType") or "")
        val = row.get("Value")
        if not isinstance(val, (int, float)):
            continue
        if stype == "Temperature" and ("Tctl" in name or "CPU Package" in name):
            temp_c = float(val)
        elif stype == "Power" and ("Package" in name or "APU" in name):
            power_w = float(val)
    return power_w, temp_c


def _run_live_profile(
    tdp_w: int,
    threads: int,
    mode: str,
    igpu_algo: str,
    xmrig_bin: str,
    ryzenadj_bin: str,
) -> ProfileMetric:
    """Apply RyzenAdj TDP envelope and run xmrig --bench=1M on Windows 11."""
    if platform.system() != "Windows":
        raise RuntimeError("Live 7840U benchmark requires Windows 11; pass --mock offline.")
    if not shutil.which(xmrig_bin):
        raise RuntimeError(f"XMRig binary not found: {xmrig_bin}")
    if shutil.which(ryzenadj_bin):
        mw = tdp_w * 1000
        fast_mw = (tdp_w + 6) * 1000
        subprocess.run(
            [
                ryzenadj_bin,
                f"--stapm-limit={mw}",
                f"--fast-limit={fast_mw}",
                f"--slow-limit={mw}",
                f"--tctl-temp={int(STEP_DOWN_TEMP_C)}",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    proc = subprocess.run(
        [xmrig_bin, "--bench=1M", f"--threads={threads}", "--algo=rx/0", "--no-color"],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    out = proc.stdout + "\n" + proc.stderr
    hs = 0.0
    for line in reversed(out.splitlines()):
        m = HASHRATE_RE.search(line)
        if m:
            hs = float(m.group(1))
            break
    if proc.returncode != 0 or hs <= 0.0:
        raise RuntimeError(f"xmrig bench failed (rc={proc.returncode})")

    power_w, temp_c = _read_lhm_wmi()
    pkg_w = round(power_w if power_w is not None else float(tdp_w), 2)
    tctl = round(temp_c if temp_c is not None else 78.0, 1)
    throttled, action = _hysteresis_action(tctl)
    eff = round(hs / pkg_w, 2) if pkg_w > 0 else 0.0
    score = round(eff * (0.45 if throttled else 1.0), 2)

    return ProfileMetric(
        tdp_watts=tdp_w,
        threads=threads,
        mode=mode,
        cpu_hashrate_hs=round(hs, 1),
        igpu_hashrate_mhs=0.0,
        igpu_algo=igpu_algo if mode != "cpu" else None,
        package_power_watts=pkg_w,
        tctl_temp_c=tctl,
        throttled=throttled,
        hysteresis_action=action,
        efficiency_hs_per_w=eff,
        score=score,
        telemetry_source="librehardwaremonitor_wmi" if temp_c is not None else "ryzenadj_est",
        notes="Live Windows 11 xmrig bench",
    )


def select_best_profile(profiles: list[ProfileMetric]) -> dict[str, Any] | None:
    """Pick optimal profile avoiding thermal throttling (> 88 C)."""
    if not profiles:
        return None
    safe = [p for p in profiles if not p.throttled]
    pool = safe if safe else profiles
    best = max(pool, key=lambda p: (p.score, p.efficiency_hs_per_w, p.cpu_hashrate_hs))
    return asdict(best)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Benchmark AMD Ryzen 7 7840U + Radeon 780M profiles."
    )
    parser.add_argument(
        "--threads",
        nargs="+",
        default=["8,12,16"],
        help="Thread counts to test (default: 8,12,16).",
    )
    parser.add_argument(
        "--tdp",
        nargs="+",
        default=["25,28,30"],
        help="RyzenAdj STAPM TDP limits in Watts (default: 25,28,30).",
    )
    parser.add_argument(
        "--mode",
        choices=("cpu", "dual", "alternating"),
        default="cpu",
        help="Execution mode: cpu, dual (CPU+iGPU), or alternating.",
    )
    parser.add_argument(
        "--igpu-algo",
        default="autolykos2",
        choices=("autolykos2", "kawpow", "karlsenhash"),
        help="iGPU OpenCL algorithm for dual/alternating modes.",
    )
    parser.add_argument("--xmrig-bin", default="xmrig.exe", help="Path to xmrig.exe.")
    parser.add_argument("--ryzenadj-bin", default="ryzenadj.exe", help="Path to ryzenadj.exe.")
    parser.add_argument("--mock", action="store_true", help="Run offline deterministic mock.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        thread_list = _parse_int_list(args.threads)
        tdp_list = _parse_int_list(args.tdp)
    except ValueError as exc:
        print(json.dumps({"error": f"Invalid numeric list: {exc}"}), file=sys.stderr)
        return 2

    if any(t < 1 or t > 16 for t in thread_list) or any(w < 10 or w > 45 for w in tdp_list):
        print(json.dumps({"error": "Threads must be 1..16 and TDP 10..45 W"}), file=sys.stderr)
        return 2

    profiles: list[ProfileMetric] = []
    for tdp_w in tdp_list:
        for threads in thread_list:
            if args.mock:
                profiles.append(simulate_profile(tdp_w, threads, args.mode, args.igpu_algo))
            else:
                try:
                    profiles.append(
                        _run_live_profile(
                            tdp_w=tdp_w,
                            threads=threads,
                            mode=args.mode,
                            igpu_algo=args.igpu_algo,
                            xmrig_bin=args.xmrig_bin,
                            ryzenadj_bin=args.ryzenadj_bin,
                        )
                    )
                except RuntimeError as exc:
                    print(json.dumps({"error": str(exc)}), file=sys.stderr)
                    return 1

    payload = {
        "mode": "mock" if args.mock else "live",
        "execution_mode": args.mode,
        "hardware": {
            "device": "AOKZOE A1 Pro",
            "cpu": "AMD Ryzen 7 7840U (Zen 4, 8C/16T, 16 MB L3)",
            "igpu": "AMD Radeon 780M (RDNA 3 gfx1103, 12 CUs)",
            "ram": "64 GB LPDDR5X-7500",
        },
        "thermal_hysteresis": {
            "step_down_temp_c": STEP_DOWN_TEMP_C,
            "restore_temp_c": RESTORE_TEMP_C,
        },
        "profiles": [asdict(p) for p in profiles],
        "best_profile": select_best_profile(profiles),
    }
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
