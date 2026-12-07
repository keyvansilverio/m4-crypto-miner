---
name: windows-exe-packager-qa
description: >-
  Build, package, and QA the portable Windows 11 executable CryptoMiner.exe
  (PyInstaller/Nuitka) with UAC requireAdministrator manifest, Satellite mode
  (ROLE=satellite, port 8788, X-Node-Token, LAN-only Windows Firewall), SHA-pinned
  GitHub Actions windows-latest CI, pytest mock suite, and Task Scheduler / NSSM
  persistence on AOKZOE A1 Pro.
---

# Windows 11 Executable Packager & QA

Use this skill to package `CryptoMiner.exe` for **AOKZOE A1 Pro (Windows 11)**,
enforce UAC elevation (`requireAdministrator`), validate the `ROLE=satellite`
FastAPI telemetry endpoint (`8788` with `X-Node-Token` + LAN-only firewall),
run cross-platform `pytest` suites with mocks, and configure startup persistence.

For `.spec`, UAC manifest XML, Task Scheduler XML, `NSSM`, Firewall rules, and
SmartScreen/Defender guidance, read
[pyinstaller-uac-windows.md](./references/pyinstaller-uac-windows.md).

## Packaging Modes: PyInstaller vs Nuitka

| Aspect | PyInstaller (`--onefile` / `.spec`) | Nuitka (`--onefile --standalone`) |
| :--- | :--- | :--- |
| **Build Speed (CI)** | Fast (~1–2 min on `windows-latest`) | Slow (~8–15 min MSVC C compilation) |
| **UAC Elevation** | `uac_admin=True` + external `.manifest` | `--windows-uac-admin` |
| **Startup Latency** | Unpacks `_MEI*` temp dir (~0.5–1.5 s) | Native binary, fast startup |
| **AV False Positives** | Common without Authenticode signing | Lower, but unsigned EXEs still need exclusion |

**Default choice:** PyInstaller via `windows/packaging/CryptoMiner.spec` built on
**GitHub Actions `windows-latest`** (since local dev host may be macOS ARM64).

## Satellite Mode & LAN-Only Security (`ROLE=satellite`)

- On AOKZOE A1 Pro, set `ROLE=satellite`, `WORKER_NAME=aokzoe_a1_pro`, and
  `SATELLITE_PORT=8788`.
- `CryptoMiner.exe` exposes only `GET /telemetry` on port `8788`, authenticated via
  `X-Node-Token` (`hmac.compare_digest`), for the Hub (`mac_mini_m4`, port `8787`).
- Restrict Windows Defender Firewall to private/LAN subnets (`LocalSubnet`) so
  port `8788` is never reachable from public networks.
- Satellite nodes do **not** call Binance SAPI directly (centralized on the Hub).

## QA & Pre-Release Checklist

1. **Cross-platform unit & mock tests (`pytest`):**
   - Mock `wmi` / `LibreHardwareMonitor`, `GetSystemPowerStatus`, `unMineable`, and
     `BinanceClient` so full CI passes on both `ubuntu-latest` and `windows-latest`:
     ```bash
     pytest -v
     ruff check src tests
     bandit -r src -ll
     ```
2. **GitHub Actions CI (`windows-latest`):**
   - Pin **every** `uses:` action to a full 40-char commit SHA (never `@v4` or `@main`).
   - Run `pyinstaller --clean --noconfirm windows/packaging/CryptoMiner.spec`.
   - Smoke-test `dist/CryptoMiner.exe --help` and dry-run `--mock` / `--version`.
3. **Offline artifact & spec verification:**
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/windows-exe-packager-qa/scripts/verify_win_build_spec.py --mock
   ```
   Or validate real repository files:
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/windows-exe-packager-qa/scripts/verify_win_build_spec.py \
     --spec windows/packaging/CryptoMiner.spec \
     --manifest windows/packaging/CryptoMiner.exe.manifest \
     --task-xml windows/packaging/CryptoMiner-Task.xml \
     --workflow .github/workflows/build-windows-exe.yml
   ```
4. **Windows 11 Persistence:**
   - Preferred for UAC + AC-only policy: **Task Scheduler** (`HighestAvailable`,
     `DisallowStartIfOnBatteries=true`, `StopIfGoingOnBatteries=true`).
   - Alternative for headless service restarts: **NSSM** (`nssm install CryptoMiner`).

## Validation

- Confirm `verify_win_build_spec.py --mock` exits `0` with `"valid": true` in JSON.
- Confirm any unpinned GitHub Action tag (`@v4`) or non-`requireAdministrator`
  manifest causes `verify_win_build_spec.py` to exit `1`.
