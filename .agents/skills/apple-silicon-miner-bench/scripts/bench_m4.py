#!/usr/bin/env python3.12
"""Benchmark RandomX hashrate, power (W), temperature (C), and H/s/W on Apple Silicon M4.

Uses Python 3.12+ standard library only. Supports --mock / --dry-run for offline
validation and live mode using `xmrig --bench=1M`, `macmon pipe`, `pmset -g therm`,
and optional `powermetrics` (if explicitly requested with sudo).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any


HASHRATE_PATTERNS = (
    re.compile(r"speed\s+10s/60s/15m\s+([\d.]+)\s+", re.IGNORECASE),
    re.compile(r"miner\s+speed.*?([\d.]+)\s*H/s", re.IGNORECASE),
    re.compile(r"\b([\d.]+)\s*H/s\b", re.IGNORECASE),
    re.compile(r"benchmark\s+finished.*?([\d.]+)\s*H/s", re.IGNORECASE),
)
PMSET_SPEED_RE = re.compile(r"CPU_Speed_Limit\s*=\s*(\d+)")
PMSET_THERMAL_RE = re.compile(r"(?:Thermal_Level|CPU_Scheduler_Limit)\s*=\s*(\d+)")
POWERMETRICS_POWER_RE = re.compile(r"(?:Combined Power|CPU Power|Package Power).*?:\s*([\d.]+)\s*(m?W)", re.IGNORECASE)
POWERMETRICS_TEMP_RE = re.compile(r"(?:CPU die temperature|die temperature).*?:\s*([\d.]+)\s*C", re.IGNORECASE)


@dataclass
class TelemetrySample:
    power_watts: float | None
    temp_c: float | None
    cpu_speed_limit: int | None
    throttling: bool
    source: str


@dataclass
class BenchResult:
    threads: int
    hashrate_hs: float
    power_watts: float | None
    temp_c: float | None
    throttling: bool
    cpu_speed_limit: int | None
    efficiency_hs_per_w: float | None
    telemetry_source: str
    mode: str
    notes: str = ""


def parse_pmset_therm(output: str) -> tuple[int | None, bool]:
    """Parse `pmset -g therm` output for CPU_Speed_Limit and throttling status."""
    speed_match = PMSET_SPEED_RE.search(output)
    speed_limit = int(speed_match.group(1)) if speed_match else None
    throttling = speed_limit is not None and speed_limit < 100
    if "no thermal warning" not in output.lower() and "thermal warning" in output.lower():
        throttling = True
    return speed_limit, throttling


def read_pmset_therm() -> tuple[int | None, bool]:
    """Run `pmset -g therm` safely without sudo."""
    if not shutil.which("pmset"):
        return None, False
    try:
        proc = subprocess.run(
            ["pmset", "-g", "therm"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return parse_pmset_therm(proc.stdout + "\n" + proc.stderr)
    except (subprocess.SubprocessError, OSError):
        return None, False


def _extract_first_float(obj: Any, candidate_keys: tuple[str, ...]) -> float | None:
    """Recursively search nested dicts for the first numeric value matching candidate_keys."""
    if isinstance(obj, dict):
        for key in candidate_keys:
            if key in obj and isinstance(obj[key], (int, float)):
                return float(obj[key])
        for val in obj.values():
            found = _extract_first_float(val, candidate_keys)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _extract_first_float(item, candidate_keys)
            if found is not None:
                return found
    return None


def parse_macmon_line(line: str) -> tuple[float | None, float | None]:
    """Extract package/CPU power (W) and SoC temperature (C) from a macmon JSON line."""
    line = line.strip()
    if not line or not line.startswith("{"):
        return None, None
    try:
        payload = json.loads(line)
    except json.JSONDecodeError:
        return None, None

    power = _extract_first_float(
        payload,
        ("all_power", "sys_power", "package_power", "cpu_power"),
    )
    temp = _extract_first_float(
        payload,
        ("cpu_temp_avg", "cpu_avg", "soc_temp", "cpu_temp", "temp_avg"),
    )
    return power, temp


def sample_macmon_pipe(stop_event: threading.Event, samples: list[tuple[float | None, float | None]]) -> None:
    """Stream `macmon pipe -i 1000` until stop_event is set."""
    if not shutil.which("macmon"):
        return
    try:
        proc = subprocess.Popen(
            ["macmon", "pipe", "-i", "1000"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except OSError:
        return

    try:
        assert proc.stdout is not None
        while not stop_event.is_set():
            line = proc.stdout.readline()
            if not line:
                break
            power, temp = parse_macmon_line(line)
            if power is not None or temp is not None:
                samples.append((power, temp))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


def read_powermetrics_once() -> tuple[float | None, float | None]:
    """Optional sudo-backed powermetrics single sample."""
    if not shutil.which("powermetrics"):
        return None, None
    try:
        proc = subprocess.run(
            ["sudo", "-n", "powermetrics", "--samplers", "cpu_power,thermal", "-n", "1", "-i", "1000"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (subprocess.SubprocessError, OSError):
        return None, None
    if proc.returncode != 0:
        return None, None
    text = proc.stdout
    power = None
    temp = None
    pm = POWERMETRICS_POWER_RE.search(text)
    if pm:
        val = float(pm.group(1))
        power = val / 1000.0 if pm.group(2).lower() == "mw" else val
    tm = POWERMETRICS_TEMP_RE.search(text)
    if tm:
        temp = float(tm.group(1))
    return power, temp


def parse_xmrig_hashrate(output: str) -> float | None:
    """Extract hashrate (H/s) from xmrig --bench=1M stdout."""
    for line in reversed(output.splitlines()):
        for pattern in HASHRATE_PATTERNS:
            match = pattern.search(line)
            if match:
                try:
                    return float(match.group(1))
                except ValueError:
                    continue
    return None


def run_mock_benchmark(threads: int) -> BenchResult:
    """Return realistic deterministic M4 mock benchmark data for offline validation."""
    mock_profiles: dict[int, tuple[float, float, float, int, bool, str]] = {
        1: (430.0, 9.5, 51.0, 100, False, "1 P-core baseline"),
        2: (1920.0, 15.2, 58.4, 100, False, "2 P-cores; ample L2 headroom"),
        4: (4180.0, 26.8, 72.6, 100, False, "4 P-cores (16 MB L2); peak H/s/W"),
        6: (4510.0, 34.9, 85.2, 92, True, "Spills onto E-cores (4 MB L2); thermal throttling"),
        8: (4620.0, 38.5, 90.4, 84, True, "Severe E-core L2 thrashing + throttling"),
    }
    if threads in mock_profiles:
        hs, watts, temp, speed_limit, throttled, notes = mock_profiles[threads]
    else:
        clamped = max(1, min(10, threads))
        hs = 1040.0 * min(clamped, 4) + 160.0 * max(0, clamped - 4)
        watts = 6.5 * min(clamped, 4) + 3.8 * max(0, clamped - 4)
        temp = 50.0 + clamped * 5.2
        throttled = temp >= 84.0
        speed_limit = 90 if throttled else 100
        notes = "Interpolated M4 profile"

    efficiency = round(hs / watts, 2) if watts > 0 else None
    return BenchResult(
        threads=threads,
        hashrate_hs=round(hs, 2),
        power_watts=round(watts, 2),
        temp_c=round(temp, 1),
        throttling=throttled,
        cpu_speed_limit=speed_limit,
        efficiency_hs_per_w=efficiency,
        telemetry_source="mock",
        mode="mock",
        notes=notes,
    )


def run_live_benchmark(
    threads: int,
    xmrig_bin: str,
    bench_algo: str,
    bench_size: str,
    timeout_s: int,
    use_powermetrics: bool,
) -> BenchResult:
    """Execute `xmrig --bench=<size>` with concurrent macmon/pmset telemetry."""
    macmon_samples: list[tuple[float | None, float | None]] = []
    stop_event = threading.Event()
    has_macmon = shutil.which("macmon") is not None
    monitor_thread: threading.Thread | None = None

    if has_macmon:
        monitor_thread = threading.Thread(
            target=sample_macmon_pipe,
            args=(stop_event, macmon_samples),
            daemon=True,
        )
        monitor_thread.start()

    cmd = [
        xmrig_bin,
        f"--bench={bench_size}",
        f"--threads={threads}",
        f"--algo={bench_algo}",
        "--no-color",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    finally:
        stop_event.set()
        if monitor_thread is not None:
            monitor_thread.join(timeout=4)

    combined_output = proc.stdout + "\n" + proc.stderr
    hashrate = parse_xmrig_hashrate(combined_output)
    if proc.returncode != 0 or hashrate is None:
        raise RuntimeError(
            f"xmrig benchmark failed for threads={threads} (rc={proc.returncode}): "
            f"{combined_output.strip()[-400:]}"
        )

    powers = [p for p, _ in macmon_samples if p is not None]
    temps = [t for _, t in macmon_samples if t is not None]
    avg_power = round(statistics.mean(powers), 2) if powers else None
    max_temp = round(max(temps), 1) if temps else None
    telemetry_source = "macmon+pmset" if has_macmon and (powers or temps) else "pmset"

    if (avg_power is None or max_temp is None) and use_powermetrics:
        pm_power, pm_temp = read_powermetrics_once()
        if avg_power is None and pm_power is not None:
            avg_power = round(pm_power, 2)
        if max_temp is None and pm_temp is not None:
            max_temp = round(pm_temp, 1)
        if pm_power is not None or pm_temp is not None:
            telemetry_source = f"{telemetry_source}+powermetrics"

    speed_limit, pmset_throttled = read_pmset_therm()
    throttled = pmset_throttled or (max_temp is not None and max_temp >= 85.0)
    efficiency = round(hashrate / avg_power, 2) if avg_power and avg_power > 0 else None

    return BenchResult(
        threads=threads,
        hashrate_hs=round(hashrate, 2),
        power_watts=avg_power,
        temp_c=max_temp,
        throttling=throttled,
        cpu_speed_limit=speed_limit,
        efficiency_hs_per_w=efficiency,
        telemetry_source=telemetry_source,
        mode="live",
        notes=f"algo={bench_algo} bench={bench_size}",
    )


def format_table(results: list[BenchResult]) -> str:
    """Format benchmark results as an aligned ASCII table."""
    header = (
        f"{'Threads':>7} | {'Hashrate (H/s)':>14} | {'Power (W)':>9} | "
        f"{'Temp (C)':>8} | {'Throttle':>8} | {'H/s/W':>8} | Source"
    )
    sep = "-" * len(header)
    rows = [header, sep]
    for r in results:
        power_str = f"{r.power_watts:.2f}" if r.power_watts is not None else "n/a"
        temp_str = f"{r.temp_c:.1f}" if r.temp_c is not None else "n/a"
        eff_str = f"{r.efficiency_hs_per_w:.2f}" if r.efficiency_hs_per_w is not None else "n/a"
        throt_str = "YES" if r.throttling else "NO"
        rows.append(
            f"{r.threads:>7} | {r.hashrate_hs:>14.2f} | {power_str:>9} | "
            f"{temp_str:>8} | {throt_str:>8} | {eff_str:>8} | {r.telemetry_source}"
        )
    return "\n".join(rows)


def recommend_optimal(results: list[BenchResult]) -> BenchResult | None:
    """Select the highest H/s/W result without throttling (fallback to highest H/s)."""
    non_throttled = [r for r in results if not r.throttling]
    pool = non_throttled if non_throttled else results
    if not pool:
        return None
    with_eff = [r for r in pool if r.efficiency_hs_per_w is not None]
    if with_eff:
        return max(with_eff, key=lambda r: r.efficiency_hs_per_w or 0.0)
    return max(pool, key=lambda r: r.hashrate_hs)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Sweep RandomX benchmarks on Apple Silicon M4 and measure H/s/W."
    )
    parser.add_argument(
        "--threads",
        nargs="+",
        type=int,
        default=[2, 4, 6],
        help="Thread counts to sweep (default: 2 4 6).",
    )
    parser.add_argument(
        "--xmrig-bin",
        default="xmrig",
        help="Path or binary name for xmrig (default: xmrig).",
    )
    parser.add_argument(
        "--algo",
        default="rx/0",
        help="XMRig benchmark algorithm (default: rx/0).",
    )
    parser.add_argument(
        "--bench-size",
        default="1M",
        help="XMRig --bench size (default: 1M).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=180,
        help="Timeout per benchmark run in seconds (default: 180).",
    )
    parser.add_argument(
        "--cooldown",
        type=float,
        default=5.0,
        help="Cooldown seconds between live runs (default: 5.0).",
    )
    parser.add_argument(
        "--use-powermetrics",
        action="store_true",
        help="Fallback to non-interactive `sudo -n powermetrics` if macmon is missing.",
    )
    parser.add_argument(
        "--mock",
        "--dry-run",
        dest="mock",
        action="store_true",
        help="Run offline with realistic M4 mock benchmark data (no xmrig/macmon needed).",
    )
    parser.add_argument(
        "--format",
        choices=("table", "json", "both"),
        default="both",
        help="Output format (default: both).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    for t in args.threads:
        if t < 1 or t > 16:
            print(f"Error: invalid thread count {t} (must be 1..16).", file=sys.stderr)
            return 2

    if not args.mock and shutil.which(args.xmrig_bin) is None:
        print(
            f"Error: '{args.xmrig_bin}' not found in PATH. Install via `brew install xmrig` "
            "or pass --mock / --dry-run for offline validation.",
            file=sys.stderr,
        )
        return 1

    results: list[BenchResult] = []
    for idx, threads in enumerate(args.threads):
        if args.mock:
            results.append(run_mock_benchmark(threads))
        else:
            try:
                results.append(
                    run_live_benchmark(
                        threads=threads,
                        xmrig_bin=args.xmrig_bin,
                        bench_algo=args.algo,
                        bench_size=args.bench_size,
                        timeout_s=args.timeout,
                        use_powermetrics=args.use_powermetrics,
                    )
                )
            except RuntimeError as exc:
                print(f"Benchmark error: {exc}", file=sys.stderr)
                return 1
            if idx + 1 < len(args.threads) and args.cooldown > 0:
                time.sleep(args.cooldown)

    best = recommend_optimal(results)
    if args.format in ("table", "both"):
        print(format_table(results))
        if best is not None:
            eff = f"{best.efficiency_hs_per_w:.2f} H/s/W" if best.efficiency_hs_per_w else f"{best.hashrate_hs:.2f} H/s"
            print(f"\nRecommended profile: threads={best.threads} ({eff}, throttling={best.throttling})")

    if args.format in ("json", "both"):
        payload = {
            "mode": "mock" if args.mock else "live",
            "recommended_threads": best.threads if best else None,
            "results": [asdict(r) for r in results],
        }
        if args.format == "both":
            print()
        print(json.dumps(payload, indent=2))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
