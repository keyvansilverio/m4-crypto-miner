---
name: amd-7840u-tuning-bench
description: >-
  Run and analyze CPU/iGPU mining benchmarks and thermal tuning on the AOKZOE A1 Pro
  (AMD Ryzen 7 7840U Zen 4 8C/16T + Radeon 780M gfx1103) under Windows 11. Covers
  Huge Pages (SeLockMemoryPrivilege), WinRing0 MSR Mod (with HVCI/Defender notes),
  RyzenAdj 25W/28W/30W TDP profiles, OpenCL iGPU mining, LibreHardwareMonitor WMI
  telemetry, and >88 C / <75 C thermal hysteresis.
---

# AMD Ryzen 7 7840U & Radeon 780M Tuning Benchmark

Use this skill to configure Windows 11 privileges, apply `RyzenAdj` TDP envelopes,
benchmark RandomX (`rx/0`) on XMRig and OpenCL iGPU workloads (`gfx1103`) on
**AOKZOE A1 Pro**, and select the safest `H/s/W` operating profile under the shared
1-fan handheld thermal envelope.

For L3 cache math, `RyzenAdj` flags, WMI queries, and TDP trade-offs, read
[7840u-zen4-tuning.md](./references/7840u-zen4-tuning.md).

## Hardware Baseline (AOKZOE A1 Pro)

- **CPU:** AMD Ryzen 7 7840U (Zen 4, Phoenix, 8 cores / 16 threads, 16 MB shared L3,
  AVX-512 / VAES).
- **iGPU:** AMD Radeon 780M (RDNA 3, `gfx1103`, 12 CUs).
- **RAM:** 64 GB LPDDR5X-7500 (shared across CPU RandomX 2.35 GB dataset and iGPU VRAM).
- **Thermal / Power:** Single-fan heatsink, 65 W GaN PD AC adapter; sustained safe
  APU STAPM envelope is **25–30 W** (never mine on battery).

## Prerequisites (Windows 11)

1. **Huge Pages (`SeLockMemoryPrivilege`):**
   - Open `secpol.msc` -> **Local Policies** -> **User Rights Assignment** ->
     **Lock pages in memory** -> add your Windows account (or run elevated).
   - Sign out/reboot so the token takes effect.
   - In XMRig `config.json`, set `"huge-pages": true` and `"1gb-pages": false`
     (1 GB huge pages are Linux-only).
2. **Zen 4 MSR Mod via WinRing0 (and HVCI/Defender Reality):**
   - XMRig uses `WinRing0x64.sys` for Zen 4 hardware prefetcher MSR tuning (~5–10%
     RandomX gain) and requires an **Administrator** shell.
   - **Windows 11 HVCI / Core Isolation & Defender:** Microsoft's Vulnerable Driver
     Blocklist and **Memory Integrity (HVCI)** block `WinRing0x64.sys` (`error 183` /
     `MSR FAILED TO APPLY`), and Windows Defender may quarantine the `.sys` file.
   - **Safe fallback (recommended for shared-use machines):** Keep **Memory Integrity**
     enabled and accept the ~5–10% lower CPU hashrate without MSR mod.
   - **Dedicated rig option:** Only on a dedicated mining device, add a Windows Defender
     folder exclusion for the miner directory, disable **Core Isolation -> Memory
     integrity**, and reboot before running elevated.
3. **LibreHardwareMonitor WMI Telemetry:**
   - Run **LibreHardwareMonitor** as Administrator with **Options -> Enable WMI**
     checked to expose `root\LibreHardwareMonitor` (`Sensor` class) for `CPU (Tctl/Tdie)`
     and `CPU Package` / `GPU` power sensors.
4. **RyzenAdj TDP Profiles (Phoenix):**
   - `25W` sustained: `ryzenadj.exe --stapm-limit=25000 --fast-limit=30000 --slow-limit=25000 --tctl-temp=88`
   - `28W` balanced: `ryzenadj.exe --stapm-limit=28000 --fast-limit=35000 --slow-limit=28000 --tctl-temp=88`
   - `30W` max AC: `ryzenadj.exe --stapm-limit=30000 --fast-limit=38000 --slow-limit=30000 --tctl-temp=88`
   - Note: `RyzenAdj` settings reset on reboot or sleep; re-apply at startup/resume.

## Thermal Hysteresis & AC Guard

- **Step-down trigger:** If `Tctl/Tdie > 88 °C`, step down one TDP tier (e.g., `30W -> 25W`)
  or reduce XMRig threads (`12 -> 8`) and pause iGPU if in `dual` mode.
- **Restore trigger:** Only restore full profile after `Tctl/Tdie < 75 °C` for at least
  60 seconds.
- **Battery guard:** Immediately pause all miners if `ACLineStatus == 0` (`Win32_Battery`
  / `GetSystemPowerStatus`).

## Benchmark Procedure

1. **Offline / mock validation (cross-platform, macOS/Linux/Windows):**
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/amd-7840u-tuning-bench/scripts/bench_7840u.py --mock --threads 8,12,16 --tdp 25,28,30 --mode cpu
   ```
2. **Dual (CPU + Radeon 780M OpenCL) or alternating simulation:**
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/amd-7840u-tuning-bench/scripts/bench_7840u.py --mock --threads 8,12,16 --tdp 25,28,30 --mode dual
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/amd-7840u-tuning-bench/scripts/bench_7840u.py --mock --threads 8,12,16 --tdp 25,28,30 --mode alternating
   ```
3. **Live Windows 11 sweep (Administrator PowerShell on AOKZOE A1 Pro):**
   ```powershell
   python .\scripts\bench_7840u.py --threads 8,12,16 --tdp 25,28,30 --mode cpu
   ```
   For iGPU OpenCL mining (`gfx1103`), benchmark **SRBMiner-MULTI** (`--algorithm autolykos2` /
   `kawpow` / `karlsenhashv2`) or **lolMiner** (`--algo AUTOLYKOS2` / `KARLSEN`).

## Validation

- Confirm `bench_7840u.py --mock --threads 8,12,16 --tdp 25,28,30 --mode cpu` exits `0`
  and outputs valid JSON with `profiles` and `best_profile`.
- Verify `best_profile` excludes any profile with `tctl_temp_c > 88.0` or `throttled: true`.
