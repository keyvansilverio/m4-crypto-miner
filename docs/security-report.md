# Security & QA Verification Report — M4 Crypto Miner

## 1. Architecture & Trust Boundaries

- **Local Mining Plane (Mac Mini M4, macOS):** Executes `xmrig` strictly locally on Apple Silicon (no mining workloads on cloud instances). All secrets (`BINANCE_API_KEY`, `BINANCE_API_SECRET`, `CONTROL_PLANE_TOKEN`, `XMRIG_API_TOKEN`, webhook tokens) are resolved via macOS Keychain (`security` CLI with argv-safe `subprocess.run`) before falling back to environment / `.env`, and redacted from logs by `SecretRedactingFilter`.
- **Control-Plane Plane (OCI Always Free):** Runs only the FastAPI observability/ingestion server (`m4miner control-plane`) behind Caddy TLS reverse proxy (`infra/docker/Caddyfile`, `infra/compose/docker-compose.oci.yml`), strictly compliant with OCI Acceptable Use Policy (no mining software installed in `infra/docker/control-plane.Dockerfile`).
- **Backup Plane:** `infra/oci/backup-ledger.sh` performs a consistent SQLite WAL snapshot, compresses, encrypts client-side (`openssl enc -aes-256-cbc -pbkdf2 -iter 100000 -salt -pass env:BACKUP_ENCRYPTION_KEY`), and uploads to a private (`NoPublicAccess`) versioned OCI Object Storage bucket.

---

## 2. STRIDE Threat Model

| Category | Threat | Control Implemented | Verification |
| :--- | :--- | :--- | :--- |
| **Spoofing** | Unauthorized caller injects fake telemetry or pauses/resumes miner via Control-Plane API | Constant-time Bearer token check (`secrets.compare_digest`) on `/api/v1/telemetry/ingest` and `/api/v1/control/*`; local `xmrig` HTTP API bound to `127.0.0.1` with `--http-access-token` | `test_security_api.py::test_bearer_auth_enforced_on_ingest_and_control` |
| **Tampering** | Compromised API key triggers Binance withdrawals; pool/deposit address mismatch diverts payouts; supply-chain tag poisoning in CI | Pre-flight `BinanceClient.validate_deposit_target()` refuses `enableWithdrawals=True`, delisted coins (`XMR`), disabled deposits, `pool_payout_threshold < depositDust`, and address/memo mismatches; all GitHub Actions pinned to 40-char commit SHAs | `test_binance_client.py`, `test_config_and_secrets.py`, `checkov -d .github/workflows` |
| **Repudiation** | Silent payout discrepancies or missing thermal/watchdog history | Auditable SQLite WAL ledger (`telemetry_samples`, `payout_events`, `audit_events`) reconciling pool TXIDs against Binance `/sapi/v1/capital/deposit/hisrec` | `test_binance_client.py::test_txid_reconciliation_in_sqlite_ledger` |
| **Information Disclosure** | Secret leakage in logs, Swagger/OpenAPI exposure in production, raw SQLite error/stacktrace leaks, public Object Storage bucket | `SecretRedactingFilter` masks secrets/tokens/webhooks in logs; `APP_ENV=production` disables `/docs`, `/redoc`, `/openapi.json`; `/health/ready` and global exception handler return sanitized messages; OCI bucket `NoPublicAccess` + client-side AES-256-CBC-PBKDF2 encryption | `test_config_and_secrets.py`, `test_security_api.py`, `checkov -d infra/oci/terraform` |
| **Denial of Service** | Oversized HTTP payloads, endpoint flooding, Apple M4 thermal runaway, pool/network outages | `BodySizeLimitMiddleware` (`1 MiB` / `413`), `RateLimitMiddleware` (`429` + `Retry-After`), Caddy `request_body { max_size 1MB }`, `ThermalController` hysteresis (`NORMAL -> THROTTLED -> PAUSED -> COOLDOWN`), exponential restart backoff, `503`/timeout resilience | `test_security_api.py`, `test_thermal_controller.py`, `test_chaos_and_watchdog.py` |
| **Elevation of Privilege** | Container escape on OCI VM, SSH brute-force, legacy IMDS SSRF | Non-root `appuser` (UID `10001`), `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`; OCI `are_legacy_imds_endpoints_disabled = true`, `is_pv_encryption_in_transit_enabled = true`; SSH key-only (`PermitRootLogin no`, `PasswordAuthentication no`), port `22` restricted to `var.ssh_allowed_cidr` | `trivy config infra`, `checkov -d infra/oci/terraform`, `infra/oci/terraform/cloud-init.yaml` |

---

## 3. OWASP API Security Top 10 Compliance

| OWASP API Risk | Status | Implemented Safeguards |
| :--- | :--- | :--- |
| **API1:2023 Broken Object Level Authorization** | Mitigated | Control-plane exposes single-tenant telemetry/control endpoints gated by constant-time Bearer token authentication (`verify_bearer`); no user-supplied object IDs bypass authorization. |
| **API2:2023 Broken Authentication** | Mitigated | `secrets.compare_digest` Bearer validation on ingest/control routes (`401` on missing/malformed/invalid token, `503` if token unconfigured); Binance SAPI requests signed with HMAC-SHA256 (`timestamp`, `recvWindow`). |
| **API3:2023 Broken Object Property Level Authorization** | Mitigated | Strict Pydantic v2 schema validation (`TelemetryIngestPayload`, `AppSettings`); HTML dashboard escapes all dynamic values via `html.escape`. |
| **API4:2023 Unrestricted Resource Consumption** | Mitigated | `BodySizeLimitMiddleware` enforces `1 MiB` max request size (`HTTP 413`); `RateLimitMiddleware` enforces per-client sliding window (`HTTP 429` + `Retry-After`); Docker limits (`384m` / `0.75` CPU). |
| **API5:2023 Broken Function Level Authorization** | Mitigated | Read-only `/health/live`, `/health/ready`, `/api/v1/status` separated from privileged `POST /api/v1/telemetry/ingest` and `POST /api/v1/control/{pause,resume}`. |
| **API6:2023 Unrestricted Access to Sensitive Business Flows** | Mitigated | Pre-flight Binance checks block mining startup if `enableWithdrawals=True`, `depositEnable=False`, `XMR` targeted to Binance, or `payout_threshold < depositDust`. |
| **API7:2023 Server Side Request Forgery (SSRF)** | Mitigated | Outbound URLs strictly constrained by Pydantic validators (`exchange.base_url` and `oci_push.url` require `https://`; `miner.http_host` restricted to loopback `127.0.0.1`/`localhost`/`::1`); IMDSv1 disabled on OCI (`are_legacy_imds_endpoints_disabled = true`). |
| **API8:2023 Security Misconfiguration** | Mitigated | `APP_ENV=production` disables `/docs`, `/redoc`, `/openapi.json` (`404`); `SecurityHeadersMiddleware` outermost layer sets `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Content-Security-Policy`, `Cache-Control: no-store`, `Referrer-Policy: no-referrer`; sanitized `500`/`503` errors. |
| **API9:2023 Improper Inventory Management** | Mitigated | Minimal explicit FastAPI route surface (`/health/live`, `/health/ready`, `/`, `/api/v1/status`, `/api/v1/telemetry/ingest`, `/api/v1/control/pause`, `/api/v1/control/resume`). |
| **API10:2023 Unsafe Consumption of APIs** | Mitigated | Pool and Binance `httpx.AsyncClient` calls enforce bounded timeouts (`10s`–`15s`), explicit status checks (`raise_for_status()`), and exception-isolated resilience in `Orchestrator`. |

---

## 4. OCI Always Free & IaC Hardening Summary

- **Always Free Guardrails (`infra/oci/terraform/variables.tf`):**
  - `deployment_mode` restricted to `["micro_single", "ampere_single"]` (default `"micro_single"`).
  - `boot_volume_size_in_gbs` bounded `[50, 200]` (default `50`).
  - `instance_ocpus` integer bounded `[1, 4]` (default `2`) and `instance_memory_in_gbs` bounded `[1, 24]` (default `12`).
  - `ssh_allowed_cidr` validated as valid CIDR and prohibited from `"0.0.0.0/0"` (default `"203.0.113.0/32"`).
- **Network & Instance Hardening (`infra/oci/terraform/main.tf` & `cloud-init.yaml`):**
  - Dedicated VCN `10.0.0.0/16` (`10.0.20.0/24` subnet, `dns_label = "m4miner"`), stateless ingress Security List (`22` restricted to `var.ssh_allowed_cidr`, `80`/`443` public for Caddy ACME/HTTPS), explicit egress rules (no unrestricted `protocol = "all"`).
  - `is_pv_encryption_in_transit_enabled = true` and `are_legacy_imds_endpoints_disabled = true` on all compute shapes.
  - `cloud-init.yaml` configures SSH hardening (`/etc/ssh/sshd_config.d/99-hardening.conf`), `unattended-upgrades`, 2 GB `/swapfile` (`0600`), Docker Engine + Compose plugin, and OCI Ubuntu `iptables` rules inserted before `REJECT`.
- **Object Storage Backup (`oci_objectstorage_bucket.backups`):**
  - `access_type = "NoPublicAccess"`, `versioning = "Enabled"`, `object_events_enabled = true`, and 30-day lifecycle expiration for `previous-object-versions`.
  - `#checkov:skip=CKV_OCI_9`: OCI Vault CMK requires paid KMS resources beyond Always Free scope; mitigated by Oracle-managed encryption at rest plus client-side `openssl enc -aes-256-cbc -pbkdf2` encryption in `infra/oci/backup-ledger.sh`.

---

## 5. Windows 11 / AOKZOE A1 Pro & Hub-Satellite Security Architecture

- **Hub & Satellite Trust Boundary:**
  - **Hub (`mac_mini_m4`, `:8787`):** Retains sole possession of `BINANCE_API_KEY` / `BINANCE_API_SECRET` (strict Read-Only) and executes all unMineable pool polling and Binance deposit reconciliation. Polls Satellite nodes via `SatellitePoller` (`httpx.AsyncClient`, bounded `2.0s` timeout, graceful offline fallback preserving `last_seen_at`).
  - **Satellite (`aokzoe_a1_pro`, `:8788`, `CryptoMiner.exe`):** Runs `ROLE=satellite` with `BinanceClient` explicitly disabled (`cli.py` sets `binance=None` and `Orchestrator.preflight()`/`reconcile_payouts()` short-circuit without calling Binance or Pool APIs). Exposes only `/health/live` and `/telemetry` authenticated with `X-Node-Token` (`secrets.compare_digest`), wrapped in `BodySizeLimitMiddleware` (`1 MiB`), `RateLimitMiddleware`, and `SecurityHeadersMiddleware` (`script-src 'self'`).
- **Windows 11 STRIDE Controls:**
  - **Spoofing:** `X-Node-Token` constant-time header verification (`401` on missing/invalid, `503` if unconfigured) paired with `windows/scripts/firewall_satellite.ps1` restricting inbound TCP `8788` to `-Profile Private -RemoteAddress LocalSubnet` (never `RemoteAddress Any` or Public profiles).
  - **Tampering & CI Supply Chain:** `.github/workflows/build-windows-exe.yml` enforces `permissions: contents: read` at workflow & job scopes and pins **all** actions (`actions/checkout`, `actions/setup-python`, `actions/upload-artifact`) to full 40-char commit SHAs. `RyzenAdjController` enforces strict integer bounds (`stapm/fast/slow` `[8000, 54000] mW`, `tctl_c` `[60, 100] °C`, rejecting booleans) and argv-safe `create_subprocess_exec` (`shell=False`).
  - **Information Disclosure (DPAPI / `keyring`):** `SecretManager` resolves `NODE_TOKEN` / `XMRIG_API_TOKEN` from Windows Credential Manager (DPAPI-encrypted user vault via `keyring`) before environment / `.env`, with `SecretRedactingFilter` masking `X-Node-Token` headers in logs. If run headless in Session 0 where DPAPI user vault is unavailable, `get_windows_credential()` degrades safely to `None` and falls back to ACL-restricted `.env`.
  - **Denial of Service & Battery Safety:** `WindowsTelemetryProvider` polls `GetSystemPowerStatus` and transitions `ThermalController` to `PAUSED_BATTERY` whenever AC power is lost, pausing both CPU (`XMRigAdapter`) and iGPU (`SRBMinerAdapter` on `127.0.0.1:21550`) until AC is restored. Thermal hysteresis throttles at `88 °C` (`4` threads, `18W` STAPM) and pauses at `93 °C` (`75 °C` resume).
  - **Elevation of Privilege & HVCI:** `windows/packaging/app.manifest` and `CryptoMiner.spec` enforce `requestedExecutionLevel level="requireAdministrator"` (`uac_admin=True`, `upx=False`) for `SeLockMemoryPrivilege` (Huge Pages) and `RyzenAdj`. `windows/packaging/CryptoMinerTask.xml` uses `InteractiveToken` + `HighestAvailable` + `DisallowStartIfOnBatteries=true`. When Windows 11 Memory Integrity (HVCI) blocks `WinRing0` MSR writes, `run_windows_preflight` logs a non-fatal advisory and falls back to `--no-msr` (`msr_recommended=false`). Defender exclusions in `setup_windows.ps1` are strictly scoped to `$InstallDir` (e.g., `C:\CryptoMiner`).

---

## 6. Exact Observed Verification Results

All checks executed locally against `/Volumes/Keyvan_500GB_m2/m4-crypto-miner`:

| Tool / Gate | Command | Observed Result |
| :--- | :--- | :--- |
| **Pytest QA Suite** | `.venv/bin/pytest -v` | **74 passed**, 0 failed |
| **Ruff Linter** | `.venv/bin/ruff check src tests` | **All checks passed!** (0 errors) |
| **Bandit SAST** | `.venv/bin/bandit -r src -ll` | **No issues identified** (0 Medium/High across 5,994 LOC) |
| **macOS Plists** | `plutil -lint launchd/*.plist macos-widget/Info.plist` | **OK** (3/3 valid) |
| **Windows Build Spec & CI Gate** | `python3.12 .agents/skills/windows-exe-packager-qa/scripts/verify_win_build_spec.py --spec windows/packaging/CryptoMiner.spec --manifest windows/packaging/app.manifest --task-xml windows/packaging/CryptoMinerTask.xml --workflow .github/workflows/build-windows-exe.yml --firewall-ps1 windows/scripts/firewall_satellite.ps1` | **`"valid": true`** (5/5 checks passed) |
| **Terraform Format** | `terraform -chdir=infra/oci/terraform fmt -check` | **Exit 0** (clean) |
| **Terraform Validate** | `terraform -chdir=infra/oci/terraform validate` | **Success! The configuration is valid.** |
| **Checkov (Terraform)** | `checkov -d infra/oci/terraform --compact --quiet` | **Passed: 11, Failed: 0, Skipped: 1** (`CKV_OCI_9`) |
| **Checkov (CI/CD)** | `checkov -d .github/workflows --compact --quiet` | **Passed: 134, Failed: 0, Skipped: 0** |
| **Trivy Config (IaC)** | `trivy config infra --severity HIGH,CRITICAL` | **0 misconfigurations** (`control-plane.Dockerfile`: 0, `oci/terraform`: 0) |
| **Trivy FS Scan** | `trivy fs --scanners vuln,misconfig,secret --skip-dirs .venv --skip-dirs infra/oci/terraform/.terraform --severity HIGH,CRITICAL .` | **0 vulnerabilities, 0 misconfigurations, 0 secrets** |
| **Consolidated Gate** | `./scripts/security-audit.sh --strict` | **PASS: 15 \| FAIL: 0 \| SKIP: 0** |
