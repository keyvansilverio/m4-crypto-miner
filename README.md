# M4 Crypto Miner

Automated cryptocurrency mining orchestrator, Apple Silicon M4 thermal/power guard, unMineable (`SOL` / `USDT`) payout reconciler, native macOS Menu Bar widget, and hardened OCI Always Free control-plane.

> **Compliance & Financial Safety Guardrails**
> - **100% Local Mining on Mac Mini M4:** Hashing (`xmrig` ARM64 RandomX `rx/0` over TLS) runs exclusively on your local Mac Mini M4. **Never** run crypto mining workloads on Oracle Cloud Infrastructure (OCI); the OCI VM hosts only the remote observability control-plane and encrypted ledger backup bucket.
> - **Binance XMR Delisting Guard:** Binance delisted Monero (`XMR`) in February 2024. The system enforces pre-flight address Regex validation (`Base58` for `SOL`, `0x...` EVM for `USDT` on `BSC`/BEP20 or `MATIC`/Polygon) and blocks `XMR -> Binance` configurations at startup.
> - **Strict Read-Only Exchange Key:** Startup refuses any Binance API key with `enableWithdrawals`, `enableSpotAndMarginTrading`, `enableFutures`, or transfer permissions enabled — only `Enable Reading` is permitted.

---

## Visual Preview

### Live Web Dashboard (`http://127.0.0.1:8765` & OCI HTTPS Control-Plane)
![M4 Crypto Miner Live Dashboard](docs/images/dashboard.png)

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
        KEYCHAIN["macOS Keychain<br/>BINANCE_* / CONTROL_PLANE_TOKEN"]
        LOCALUI["FastAPI Dashboard<br/>127.0.0.1:8765"]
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

- **`src/m4miner/config.py`**: Pydantic v2 strict models (`1 <= threads <= 10`, `--cpu-max-threads-hint`, thermal hysteresis `resume < max < critical`, Base58/EVM pre-flight regex, delisted-coin guard).
- **`src/m4miner/security/secrets.py`**: macOS Keychain (`security` CLI via argv list), `.env` fallback, and `SecretRedactingFilter`.
- **`src/m4miner/adapters/miner/`**: `MinerAdapter` ABC, `XMRigAdapter` (ephemeral loopback HTTP access token, TLS Stratum formatting `COIN:ADDRESS.WORKER#REF_CODE`), and `SimulatedMinerAdapter`.
- **`src/m4miner/adapters/telemetry/macos.py`**: Rootless Apple Silicon telemetry via `macmon pipe -s 1` (null-safe for M4 sensors), `pmset -g therm` throttling detection, and optional `powermetrics`.
- **`src/m4miner/adapters/pool/`**: `UnmineableAdapter` (v4 summary, stats, payments), `MoneroOceanAdapter`, `TwoMinersAdapter`, and `ZergpoolAdapter`.
- **`src/m4miner/adapters/exchange/binance.py`**: Signed Binance Wallet SAPI client verifying strict Read-Only permissions, `depositEnable`, `payout_threshold >= depositDust`, address/memo match, and TXID reconciliation (`/sapi/v1/capital/deposit/hisrec`).
- **`src/m4miner/core/`**: SQLite WAL `Ledger`, `ThermalController`, `Scheduler`, and `Orchestrator` (auto-payout balance-drop detection, share-rejection watchdog, exponential backoff).
- **`src/m4miner/observability/`**: Hardened FastAPI dashboard/control-plane (`BodySizeLimitMiddleware` 1 MiB -> `413`, `RateLimitMiddleware` -> `429`, `CSP` `script-src 'self'`, `HSTS`, `/docs` disabled in production, live SVG charts via `static/dashboard.js`) + macOS/Telegram/Discord notifiers.
- **`macos-widget/`**: Native SwiftUI Menu Bar popover (`M4MinerWidget.app`) with live `Canvas` sparkline, M4 vitals, payout progress, and Keychain-authenticated pause/resume controls.
- **`infra/`**: Hardened OCI Always Free Terraform (`infra/oci/terraform/`), multi-stage non-root Docker + Caddy TLS stack (`infra/docker/`, `infra/compose/`), and client-side encrypted ledger backup (`infra/oci/backup-ledger.sh`).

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
- **`unmineable-pool-tracker`**: Query unMineable v4 stats, `#REF_CODE` formatting, pending balance %, and balance-drop auto-payout triggers.
- **`binance-deposit-reconciler`**: Pre-flight Base58/EVM regex checks, Read-Only API key enforcement, `depositEnable`/`depositDust` checks, and TXID reconciliation.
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
   ```

4. **Validate Binance deposit target before mining:**
   ```bash
   m4miner validate-exchange --config config/settings.yaml
   ```

5. **Run interactively (dry-run simulation or real XMRig):**
   ```bash
   m4miner run --dry-run
   # or with real XMRig:
   m4miner run --config config/settings.yaml
   ```
   Open the local dashboard at `http://127.0.0.1:8765`.

---

## Native macOS Menu Bar Widget

Build and launch `M4MinerWidget.app` in the top-right macOS menu bar:

```bash
chmod +x scripts/build_widget.sh
./scripts/build_widget.sh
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

Run the full automated verification gate (Ruff, Bandit, Pytest chaos/mock suite, `plutil -lint`, Git secret hygiene, Terraform `fmt`/`validate`, Docker Compose validation, Checkov, and Trivy):

```bash
./scripts/security-audit.sh --strict
```

See [docs/security-report.md](docs/security-report.md) for the STRIDE threat model, OWASP API Top 10 compliance matrix, and observed scan results.
