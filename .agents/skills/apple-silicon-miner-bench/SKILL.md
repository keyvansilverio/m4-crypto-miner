---
name: apple-silicon-miner-bench
description: >-
  Run and analyze RandomX CPU hashrate benchmarks on Apple Silicon Mac Mini M4
  (4 P-cores, 6 E-cores, 16 GB RAM), measuring SoC temperature, package power
  in Watts, thermal throttling, and H/s/W efficiency. Use when tuning thread
  counts, verifying XMRig builds on macOS ARM64, or profiling thermal headroom.
---

# Apple Silicon M4 Miner Benchmark

Use this skill to compile or install `xmrig` on an Apple M4 Mac Mini, sweep
thread counts (`4`, `6`, `8` with `--cpu-max-threads-hint=75`), monitor power/thermals without `sudo` when
possible, and pick the optimal `H/s/W` operating point.

For hardware cache topology and RandomX dataset sizing details, read
[m4-tuning.md](./references/m4-tuning.md).

## Prerequisites

1. Verify Homebrew tools (no `sudo` required for `macmon`):
   ```bash
   brew install xmrig macmon
   ```
   If building `xmrig` from source for Apple Clang / M4 JIT tuning:
   ```bash
   brew install cmake libuv openssl hwloc
   git clone https://github.com/xmrig/xmrig.git && cd xmrig && mkdir build && cd build
   cmake .. -DOPENSSL_ROOT_DIR="$(brew --prefix openssl)"
   make -j"$(sysctl -n hw.ncpu)"
   ```
2. Confirm Python 3.12+ is available:
   ```bash
   /opt/homebrew/bin/python3.12 --version
   ```

## Telemetry Strategy

- **Primary (no `sudo`):** `macmon pipe -s 1 -i 1000` (reads `IOReport` and SMC
  sensors for CPU/GPU/package Watts and SoC temperatures in °C).
- **Thermal throttling check (no `sudo`):** `pmset -g therm` (flags throttling
  when `CPU_Speed_Limit < 100` or `Thermal_Level > 0`).
- **Optional fallback (`sudo`):** `sudo powermetrics --samplers cpu_power,thermal -n 1 -i 1000`
  if `macmon` is not installed and elevated privileges are permitted.

## Benchmark Procedure

1. **Dry-run / offline validation** (safe when `xmrig` or `macmon` are not yet installed):
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/apple-silicon-miner-bench/scripts/bench_m4.py --mock --threads 2 4 6
   ```
2. **Real hardware benchmark sweep** (runs `xmrig --bench=1M` per thread count):
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/apple-silicon-miner-bench/scripts/bench_m4.py --threads 2 4 6 --format both
   ```
3. **Evaluate results:**
   - Compare `H/s/W` across `2`, `4`, and `6` threads.
   - Prefer `4` threads (matching the 4 P-cores and 16 MB shared L2 cache) unless
     `6` threads improve `H/s/W` without triggering `CPU_Speed_Limit < 100` or
     exceeding `82 °C`.
   - Reject any configuration showing `throttling=true` or sustained SoC
     temperature `>= 85 °C`.

## Validation

- Confirm [bench_m4.py](./scripts/bench_m4.py) executes cleanly in `--mock` mode
  and outputs valid JSON with `--format json`.
- In real mode, verify `xmrig --bench=1M` reports non-zero `H/s` and `macmon`
  or `pmset -g therm` reports live telemetry without `sudo` prompts.
