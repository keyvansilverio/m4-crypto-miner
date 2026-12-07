# M4 Crypto Miner

Multi-node cryptocurrency mining orchestrator combining a **Mac Mini M4 Hub** (`mac_mini_m4`, macOS ARM64) and an **AOKZOE A1 Pro Windows 11 Satellite** (`aokzoe_a1_pro`, packaged as `CryptoMiner.exe`), with a 5-view matte-dark Web Dashboard (`:8787`), unMineable (`SOL` / `USDT`) payout reconciliation, native macOS Menu Bar widget, and hardened OCI Always Free control-plane.

> **Compliance & Financial Safety Guardrails**
> - **100% Local Mining on User Hardware (Mac Mini M4 & AOKZOE A1 Pro):** Hashing (`xmrig` on macOS/Windows and optional `SRBMiner-MULTI` OpenCL on Radeon 780M) runs exclusively on your local machines. **Never** run crypto mining workloads on Oracle Cloud Infrastructure (OCI); the OCI VM hosts only the remote observability control-plane and encrypted ledger backup bucket.
> - **Centralized Hub Reconciliation:** Only the Hub (`mac_mini_m4`) holds Binance Read-Only credentials and polls unMineable/Binance APIs; Windows Satellites (`ROLE=satellite`) never store or invoke exchange keys.
> - **Binance XMR Delisting Guard:** Binance delisted Monero (`XMR`) in February 2024. The system enforces pre-flight address Regex validation (`Base58` for `SOL`, `0x...` EVM for `USDT` on `BSC`/BEP20 or `MATIC`/Polygon) and blocks `XMR -> Binance` configurations at startup.
> - **Strict Read-Only Exchange Key:** Startup refuses any Binance API key with `enableWithdrawals`, `enableSpotAndMarginTrading`, `enableFutures`, or transfer permissions enabled — only `Enable Reading` is permitted.

---

## Visual Preview

### Consolidated Hub Dashboard (`http://127.0.0.1:8787` & OCI HTTPS Control-Plane)
The Hub dashboard uses a matte charcoal/emerald 5-view SPA (`Dashboard`, `Mining Tracker`, `Pool Explorer`, `History`, `Assistant`) served 100% locally under strict `Content-Security-Policy` (`script-src 'self'`), with live `USD`/`BRL` currency switching and cached Binance Spot market quotes (`/api/v1/market`).

![Crypto Miner Hub Dashboard](docs/images/dashboard.png)

### Mining Tracker — Live Multi-Node Fleet (`mac_mini_m4` + `aokzoe_a1_pro`)
Real-time comparative fleet table (`GET /api/cluster`) alongside separated per-worker `Hashrate (H/s)` and `SoC Temp / Power` SVG curves:

![Mining Tracker Fleet & Curves](docs/images/mining-tracker.png)

### Native macOS Menu Bar Widget (`M4MinerWidget.app`)
![M4MinerWidget Menu Bar Popover](docs/images/widget-popover.png)

---

## System Architecture

```mermaid
flowchart LR
    subgraph M4["Mac Mini M4 (macOS ARM64 - Local Execution)"]
        XMRIG["XMRig ARM64 (rx/0 TLS)<br/>127.0.0.1:18088 JSON-RPC"]
        TELEM["Telemetry Providers<br/>macmon pipe + pmset -g therm"]
        ORCH["m4miner Orchestrator<br/>Thermal Hysteresis + Watchdog"]
        SQLITE["SQLite WAL Ledger<br/>telemetry / payouts / audits"]
        KEYCHAIN["macOS Keychain<br/>BINANCE_* / CONTROL_PLANE_TOKEN / NODE_TOKEN"]
        LOCALUI["Hub FastAPI Dashboard<br/>127.0.0.1:8787 (5-View SPA)"]
        WIDGET["M4MinerWidget.app<br/>SwiftUI MenuBarExtra"]
    end

    subgraph EXT["Pool & Exchange (External APIs)"]
        POOL["unMineable<br/>stratum+ssl://rx.unmineable.com:443<br/>REST v4 API"]
        BINANCE["Binance Wallet SAPI<br/>Read-Only: config / address / hisrec"]
    end

    subgraph OCI["OCI Always Free (us-ashburn-1 - Control Plane Only)"]
        CADDY["Caddy TLS Reverse Proxy<br/>Let's Encrypt + OWASP Headers"]
        CTRL["m4miner control-plane<br/>Non-root UID 10001 + read_only"]
        BUCKET["OCI Object Storage<br/>m4-crypto-miner-backups (AES-256)"]
    end

    ORCH -->|"Spawn + JSON-RPC pause/resume"| XMRIG
    TELEM -->|"SoC °C / Watts / Throttling"| ORCH
    KEYCHAIN -->|"Signed HMAC & Bearer"| ORCH
    ORCH -->|"Poll stats & balance drops"| POOL
    ORCH -->|"Pre-flight + TXID reconcile"| BINANCE
    ORCH --> SQLITE
    ORCH --> LOCALUI
    WIDGET -->|"5s Polling + Keychain Bearer"| LOCALUI
    XMRIG -->|"Stratum TLS rx/0"| POOL
    ORCH -->|"HTTPS Telemetry Push"| CADDY
    CADDY --> CTRL
    SQLITE -->|"backup-ledger.sh (PBKDF2)"| BUCKET
```

### Repository Structure

- **`src/m4miner/config.py`**: Pydantic v2 strict models (`1 <= threads <= 32`, `ClusterConfig`, `WindowsHardwareConfig`, thermal hysteresis `resume < max < critical`, Base58/EVM pre-flight regex, delisted-coin guard).
- **`src/m4miner/security/secrets.py`**: macOS Keychain (`security` CLI via argv list), Windows Credential Manager via `keyring`, `.env` fallback, and `SecretRedactingFilter` (including `X-Node-Token`).
- **`src/m4miner/adapters/miner/`**: `MinerAdapter` ABC, `XMRigAdapter` (ephemeral loopback HTTP access token, TLS Stratum formatting `COIN:ADDRESS.WORKER#REF_CODE`), and `SimulatedMinerAdapter`.
- **`src/m4miner/adapters/telemetry/macos.py`**: Rootless Apple Silicon telemetry via `macmon pipe -s 1` (null-safe for M4 sensors), `pmset -g therm` throttling detection, and optional `powermetrics`.
- **`src/m4miner/adapters/pool/`**: `UnmineableAdapter` (v4 summary, stats, payments), `MoneroOceanAdapter`, `TwoMinersAdapter`, and `ZergpoolAdapter`.
- **`src/m4miner/adapters/exchange/binance.py`**: Signed Binance Wallet SAPI client verifying strict Read-Only permissions, `depositEnable`, `payout_threshold >= depositDust`, address/memo match, and TXID reconciliation (`/sapi/v1/capital/deposit/hisrec`).
- **`src/m4miner/core/`**: SQLite WAL `Ledger`, `ThermalController`, `Scheduler`, and `Orchestrator` (auto-payout balance-drop detection, share-rejection watchdog, exponential backoff).
- **`src/m4miner/observability/`**: Hardened FastAPI dashboard/control-plane (`BodySizeLimitMiddleware` 1 MiB -> `413`, `RateLimitMiddleware` -> `429`, `CSP` `script-src 'self'`, `HSTS`, `/docs` disabled in production, `/api/cluster` multi-worker aggregation, `/api/v1/market` cached spot ticker, matte dark/emerald 5-view SPA via `static/dashboard.css` + `static/dashboard.js`) + macOS/Windows/Telegram/Discord notifiers.
- **`macos-widget/`**: Native SwiftUI Menu Bar popover (`M4MinerWidget.app`) with live `Canvas` sparkline, M4 vitals, payout progress, and Keychain-authenticated pause/resume controls.
- **`src/m4miner/cluster/` & `src/m4miner/windows/`**: Hub (`:8787`) & Satellite (`:8788`) fleet orchestration, `RyzenAdjController`, `WindowsDisplayController`, `run_windows_preflight`, `WindowsTelemetryProvider` (LibreHardwareMonitor WMI + `GetSystemPowerStatus`), and `SRBMinerAdapter` for Radeon 780M iGPU.
- **`windows/`**: PyInstaller `--onefile` build spec (`windows/packaging/CryptoMiner.spec`), UAC `requireAdministrator` manifest (`app.manifest`), Task Scheduler XML (`CryptoMinerTask.xml`), and PowerShell deployment/firewall scripts (`windows/scripts/`).
- **`infra/`**: Hardened OCI Always Free Terraform (`infra/oci/terraform/`), multi-stage non-root Docker + Caddy TLS stack (`infra/docker/`, `infra/compose/`), and client-side encrypted ledger backup (`infra/oci/backup-ledger.sh`).

---

## Hub & Satellite Fleet Architecture (Mac Mini M4 + AOKZOE A1 Pro)

The system supports a multi-node **Hub & Satellite** topology across macOS and Windows 11 while keeping all exchange credentials and payout reconciliation strictly centralized on the Hub:

```mermaid
flowchart LR
    subgraph WIN["AOKZOE A1 Pro (Windows 11 Satellite - CryptoMiner.exe)"]
        XMRIG_W["XMRig (rx/0, 8T)"]
        SRB["SRBMiner-MULTI (--disable-cpu)<br/>Radeon 780M iGPU (:21550)"]
        RYZEN["RyzenAdj TDP Guard<br/>25W STAPM / 85°C Tctl"]
        SAT_API["Satellite FastAPI (:8788)<br/>GET /telemetry (X-Node-Token)"]
    end

    subgraph MAC["Mac Mini M4 (Hub - mac_mini_m4)"]
        ORCH_H["Hub Orchestrator + SatellitePoller (2s timeout)"]
        HUB_UI["Hub Dashboard (:8787)<br/>/api/cluster + Fleet Table"]
        BINANCE_H["Binance Wallet SAPI<br/>(Centralized Read-Only Only)"]
    end

    ORCH_H -->|"LAN HTTP + X-Node-Token (TCP 8788 Private)"| SAT_API
    ORCH_H --> BINANCE_H
    ORCH_H --> HUB_UI
```

- **Hub (`ROLE=hub`, `WORKER_NAME=mac_mini_m4`, port `8787`):** Mines locally on Apple Silicon M4, polls unMineable v4 stats/payouts, reconciles TXIDs with Binance Read-Only SAPI, polls Satellite nodes concurrently every cycle (`SatellitePoller`, `2.0s` timeout with graceful offline fallback), persists multi-worker samples in SQLite WAL (`worker_name` indexed), and serves the consolidated fleet dashboard at `http://127.0.0.1:8787`.
- **Satellite (`ROLE=satellite`, `WORKER_NAME=aokzoe_a1_pro`, port `8788`):** Runs `CryptoMiner.exe` on Windows 11, exposes only `/health/live` and `X-Node-Token`-authenticated `GET /telemetry` (Windows Firewall restricted to `-Profile Private -RemoteAddress LocalSubnet`), and **never** calls Binance SAPI or polls unMineable directly.

---

## Windows 11 / AOKZOE A1 Pro Edition (`CryptoMiner.exe`)

### Ryzen 7 7840U & Radeon 780M Optimization
- **CPU RandomX (`rx/0`):** Configures `8` threads (`max_threads_hint: 50`) to match the 7840U's 8 physical Zen 4 cores and 16 MB shared L3 cache (`2 MB L3/thread`), with `cpu_only`, `dual_hybrid` (XMRig + `SRBMiner-MULTI.exe --disable-cpu`), or `alternating` modes in `config/settings.aokzoe.example.yaml`.
- **TDP & Thermal Envelope (`RyzenAdjController`):** Applies `25000 mW` STAPM / `30000 mW` Fast / `28000 mW` Slow / `85 °C` Tctl in normal mode, throttling down to `18000 mW` STAPM (`4` threads) at `88 °C` and pausing at `93 °C` until cooled to `75 °C`.
- **AC-Only Battery Guard (`PAUSED_BATTERY`):** Monitors `Win32 GetSystemPowerStatus` and immediately pauses both CPU and iGPU miners if the AOKZOE A1 Pro is unplugged from AC power, automatically resuming once AC is restored.
- **Huge Pages & HVCI Fallback:** `setup_windows.ps1 -GrantHugePages` assigns `SeLockMemoryPrivilege` for RandomX uplift; `run_windows_preflight` checks Windows 11 Core Isolation (HVCI) and gracefully falls back to `--no-msr` (`msr_recommended=false`) instead of failing startup if WinRing0 is blocked.

### Building `CryptoMiner.exe`
- **GitHub Actions (`windows-latest`, recommended):** Workflow [`.github/workflows/build-windows-exe.yml`](.github/workflows/build-windows-exe.yml) runs `ruff`, `bandit`, `pytest`, `verify_win_build_spec.py`, builds `dist/CryptoMiner.exe` via PyInstaller (`windows/packaging/CryptoMiner.spec` with UAC `requireAdministrator` manifest `windows/packaging/app.manifest`), smoke-tests `--help`, generates `dist/CryptoMiner.exe.sha256`, and uploads the artifact.
- **Local Windows 11 PowerShell build:**
  ```powershell
  .\windows\scripts\build_exe.ps1
  ```

### Installing & Running Satellite Mode on AOKZOE A1 Pro
1. Generate a shared 64-char hex `NODE_TOKEN` in PowerShell:
   ```powershell
   $b = New-Object byte[] 32
   [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
   ($b | ForEach-Object ToString x2) -join ''
   ```
2. Prepare `C:\CryptoMiner`, `ROLE=satellite`, Huge Pages, and scoped Defender exclusion (elevated PowerShell):
   ```powershell
   .\windows\scripts\setup_windows.ps1 -InstallDir C:\CryptoMiner -GrantHugePages -ConfigureDefenderExclusion
   ```
3. Switch the Windows network profile to `Private`, apply the LAN-only firewall rule (`TCP 8788`, `-Profile Private -RemoteAddress LocalSubnet`), and register the AC-only `HighestAvailable` logon task (`windows/packaging/CryptoMinerTask.xml`):
   ```powershell
   Get-NetConnectionProfile | Set-NetConnectionProfile -NetworkCategory Private
   .\windows\scripts\install_task_scheduler.ps1 -InstallDir C:\CryptoMiner
   ```
   *(Optional telemetry note: keep **LibreHardwareMonitor** running as Administrator with WMI/Remote Server enabled so the AOKZOE reports live `Tctl` temperature and `Watts` alongside hashrate and battery %.)*
   *(Task Scheduler with `InteractiveToken` is preferred over NSSM Session 0 services because Session 0 lacks interactive DPAPI Windows Credential Manager access and desktop `PostMessageW` display-off control.)*

### Shared `.env` Configuration (Hub & Satellite)
Use `.env.example` as the shared template on both hosts (secrets can also live in macOS Keychain or Windows Credential Manager via `keyring`):
```ini
# Mac Mini M4 (Hub)
ROLE=hub
WORKER_NAME=mac_mini_m4
HUB_PORT=8787
NODE_TOKEN=<shared-64-hex-token>
SATELLITE_NODES=http://<AOKZOE_LAN_IP>:8788

# AOKZOE A1 Pro (Satellite)
ROLE=satellite
WORKER_NAME=aokzoe_a1_pro
SATELLITE_PORT=8788
NODE_TOKEN=<same-shared-64-hex-token>
```

---

## Dashboard Views Overview

- **`Dashboard`:** Combined fleet hashrate, fleet online count (`2/2 nodes online`), thermal/power status, pool unpaid progress bar, `Your Mining` (`24h / 7d / 30d`), `Profitability` (`Revenue`, `Electricity`, `Net Profit`), and `Market & Efficiency` (`USD` / `BRL` / `24h Change` / `H/s/W`).
- **`Mining Tracker`:** Real-time Hub + Satellite comparison table (`mac_mini_m4` & `aokzoe_a1_pro`) and separated multi-worker SVG charts (`Hashrate` & `SoC Temp / Power`).
- **`Pool Explorer`:** unMineable v4 stats, horizontal `Worker Distribution` bars, `Expected at Your Hashrate`, live pool workers, and `Conciliated Payouts` (Binance Read-Only).
- **`History`:** SQLite watchdog/security audit feed, reward summary, bucketed hashrate timeline bars, and daily/weekly/monthly/auto-payout ETA projections.
- **`Assistant`:** Editable setup inputs (`Hashrate`, `Power`, electricity `kWh` in `USD`/`BRL`, `Pool Fee`, optional hardware cost) persisted in `localStorage`, paired with live break-even, `#REF_CODE`, and fleet health analysis.

---

## How Earnings & Payouts Work (unMineable -> Binance)

Yes — **your mined earnings are sent directly to your Binance Spot account** with no intermediary wallet required, once the pool's minimum auto-payout threshold is reached:

1. **Local Hashing (`XMRig` -> unMineable):** `XMRig` mines RandomX (`rx/0`) locally on the Mac Mini M4 and submits accepted shares over TLS (`stratum+ssl://rx.unmineable.com:443`) using the Stratum user format `COIN:BINANCE_DEPOSIT_ADDRESS.WORKER#REF_CODE`.
2. **Pool Auto-Conversion (`unMineable`):** unMineable uses your Binance deposit address directly as your pool account identifier (no separate pool registration required) and continuously converts your RandomX shares into your chosen payout coin (`SOL` on Solana, or `USDT` on `BSC`/BEP20 or `MATIC`/Polygon).
3. **Balance Accumulation & Minimum Threshold:** Earnings accumulate in unMineable's pending pool balance (`balance`) until reaching the minimum payout threshold (`0.05 SOL`, or `1.5 USDT` on `BSC`/`MATIC`). You can track real-time progress in the local/OCI dashboard, the macOS Menu Bar widget, or directly at `https://unmineable.com/coins/SOL/address/<YOUR_ADDRESS>`.
   - **Fees:** unMineable charges **1.0%** by default, or **0.75%** when `pool.referral_code` (`#REF_CODE`) is configured (network transfer fee is included by unMineable).
   - **Dust & Network Guardrail:** Before starting `XMRig`, `m4miner` verifies via Binance SAPI that `depositEnable == true` and `payout_threshold >= depositDust` (e.g., `0.05 SOL >= 0.00099 SOL`) so Binance never rejects or drops a payout as dust.
4. **Automatic On-Chain Transfer to Binance:** As soon as `balance >= payout_threshold`, unMineable triggers an automatic on-chain transaction directly to your Binance deposit address.
5. **Automated TXID Reconciliation (`m4miner` -> SQLite):** `Orchestrator` detects pending-balance drops (`auto_payout_detected`), retrieves the on-chain `TXID` from unMineable `/payments`, polls Binance's `/sapi/v1/capital/deposit/hisrec` until the deposit reaches `status = 1` or `6` (`credited`), and persists the audit trail in SQLite (`payout_events`) and the Dashboard table.

### Strict Read-Only Exchange Boundary

Your Binance API key is configured with **`Enable Reading` only** — `m4miner` **cannot** execute trades, internal transfers, or withdrawals on your Binance account. It only validates deposit readiness and confirms when pool payouts are credited.

### macOS `launchd` Power & Hashrate Profile (`ProcessType`)

By default, `launchd/com.m4miner.orchestrator.plist` runs with `ProcessType = Background`. On Apple Silicon, macOS schedules `Background` QoS processes primarily onto Efficiency cores — delivering whisper-quiet operation (~`600–700 H/s` at ~`2–3 W` and ~`45 °C`). If you want full Performance-core throughput (`~3,500–4,200 H/s` at ~`20–30 W`, automatically protected by `ThermalController`), switch `ProcessType` to `Standard` in `launchd/com.m4miner.orchestrator.plist` and re-run `./scripts/install_launchd.sh`.

---

## Workspace Skills (`.agents/skills/`)

- **`apple-silicon-miner-bench`**: Benchmark RandomX thread sweeps (`4`, `6`, `8` with `--cpu-max-threads-hint=75`), SoC temperature, Watts, and `H/s/W` efficiency on Apple M4.
- **`amd-7840u-tuning-bench`**: Huge Pages, Zen 4 MSR tweaks (with Windows 11 HVCI fallback), `RyzenAdj` 25W/28W/30W TDP profiles, 8 vs 12 vs 16 thread sweeps, Radeon 780M OpenCL, and LHM WMI telemetry.
- **`windows-exe-packager-qa`**: Validate PyInstaller `.spec`, UAC `requireAdministrator` manifest, Task Scheduler XML, SHA-pinned `windows-latest` CI, and LAN-only port `8788` firewall rules.
- **`unmineable-pool-tracker`**: Query unMineable v4 multi-worker/multi-algorithm telemetry (`mac_mini_m4` + `aokzoe_a1_pro`), `#REF_CODE` formatting, pending balance %, and `24h/7d/30d` rewarded stats.
- **`binance-deposit-reconciler`**: Pre-flight Base58/EVM regex checks, strict Read-Only API key enforcement (centralized on Hub), `depositEnable`/`depositDust` checks, and TXID reconciliation.
- **`mining-pool-orchestrator`**: Multi-pool telemetry normalization (`unMineable`, `Zergpool`, `MoneroOcean`, `2Miners`, `HeroMiners`).
- **`exchange-payout-automation`**: Exchange deposit readiness and dust-threshold validation.
- **`miner-watchdog-qa`**: Automated pytest fault simulations, static security gating, and macOS `launchd` plist validation.

---

## Quick Start (macOS Apple Silicon M4)

1. **Install dependencies (`xmrig`, `macmon`, Python 3.12 `.venv`):**
   ```bash
   chmod +x scripts/setup_macos.sh
   ./scripts/setup_macos.sh
   source .venv/bin/activate
   ```

2. **Configure `config/settings.yaml`:**
   ```bash
   cp config/settings.example.yaml config/settings.yaml
   ```
   Edit `pool.coin`, `pool.network` (`SOL` on `SOL`, or `USDT` on `BSC` / `MATIC`), `pool.address`, and optional `pool.referral_code`.

3. **Store secrets securely in macOS Keychain:**
   ```bash
   m4miner keychain-set BINANCE_API_KEY
   m4miner keychain-set BINANCE_API_SECRET
   m4miner keychain-set CONTROL_PLANE_TOKEN
   m4miner keychain-set NODE_TOKEN
   ```

4. **Validate Binance deposit target before mining:**
   ```bash
   m4miner validate-exchange --config config/settings.yaml
   ```

5. **Run interactively (dry-run simulation or Hub/XMRig):**
   ```bash
   m4miner run --dry-run
   # or with real XMRig (Hub on :8787):
   m4miner run --config config/settings.yaml
   ```
   Open the consolidated Hub dashboard at `http://127.0.0.1:8787`.

---

## Native macOS Menu Bar Widget

Build and launch `M4MinerWidget.app` in the top-right macOS menu bar (pointing it to Hub port `8787`):

```bash
chmod +x scripts/build_widget.sh
./scripts/build_widget.sh
defaults write com.m4miner.widget m4miner.endpoint "http://127.0.0.1:8787"
open macos-widget/build/M4MinerWidget.app
```

---

## Background Daemon (`launchd`) & Operational Commands

Because macOS TCC (`SystemPolicyRemovableVolumes`) restricts `launchd` agents from reading external USB `/Volumes/...` paths directly, `scripts/install_launchd.sh` stages the Python runtime, wheel, config, and logs into standard internal APFS directories (`~/Library/Application Support/m4miner` and `~/Library/Logs/m4miner`):

```bash
chmod +x scripts/install_launchd.sh
./scripts/install_launchd.sh
```

Common `launchd` management commands:

```bash
# Follow live orchestrator, XMRig, and OCI push logs
tail -f ~/Library/Logs/m4miner/orchestrator.stderr.log

# Inspect service state and PID
launchctl print gui/$(id -u)/com.m4miner.orchestrator | grep -E "state =|pid =|last exit code"

# Restart orchestrator cleanly after config updates
./scripts/install_launchd.sh
launchctl kickstart -k gui/$(id -u)/com.m4miner.orchestrator

# Stop background daemon
launchctl bootout gui/$(id -u)/com.m4miner.orchestrator
```

To also auto-start `M4MinerWidget.app` on login via `launchd`:

```bash
cp -R macos-widget/build/M4MinerWidget.app ~/Library/Application\ Support/m4miner/M4MinerWidget.app
sed "s|__PROJECT_DIR__/macos-widget/build/M4MinerWidget.app|${HOME}/Library/Application Support/m4miner/M4MinerWidget.app|g" \
  launchd/com.m4miner.widget.plist > ~/Library/LaunchAgents/com.m4miner.widget.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.m4miner.widget.plist
```

---

## OCI Always Free Control-Plane & Encrypted Backup

See [docs/oci-always-free-deploy.md](docs/oci-always-free-deploy.md) for the full deployment runbook. Quick summary:

1. **Provision Always Free OCI VM & private Object Storage bucket:**
   ```bash
   oci session authenticate --region us-ashburn-1 --profile-name compara-food
   cd infra/oci/terraform
   cp terraform.tfvars.example terraform.tfvars   # set compartment_ocid & ssh_allowed_cidr (/32)
   terraform init
   terraform apply
   ```
2. **Start hardened Control-Plane + Caddy TLS on the OCI VM:**
   ```bash
   docker compose --env-file .env -f infra/compose/docker-compose.oci.yml up -d --build
   ```
3. **Run client-side encrypted SQLite ledger backup to OCI Object Storage (`AES-256-CBC` + `PBKDF2`):**
   ```bash
   BACKUP_ENCRYPTION_KEY="<strong-passphrase>" \
     OCI_PROFILE="compara-food" \
     ./infra/oci/backup-ledger.sh \
     ~/Library/Application\ Support/m4miner/data/m4miner.db \
     m4-crypto-miner-backups
   ```

---

## Testing & Continuous Security Audit

Run the full automated 15-gate verification suite (Ruff, Bandit, 75 Pytest chaos/mock tests, `plutil -lint`, Windows PyInstaller/UAC/CI spec verification, Git secret hygiene, Terraform `fmt`/`validate`, Docker Compose validation, Checkov, and Trivy):

```bash
./scripts/security-audit.sh --strict
```

See [docs/security-report.md](docs/security-report.md) for the STRIDE threat model, OWASP API Top 10 compliance matrix, and observed scan results.
