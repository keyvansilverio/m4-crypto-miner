# M4 Crypto Miner

Modular Python 3.12+ mining orchestrator, Apple Silicon M4 thermal/power guard, pool-to-Binance deposit validator, and hardened OCI control-plane.

> **Important Compliance & Exchange Notes**
> - **100% Local Mining on Mac Mini M4**: Hashing (`xmrig`) runs exclusively on your local Mac Mini M4 (defaulting to 4 threads pinned to the 4 Performance cores with 16 MB shared L2 cache). **Never** run crypto mining workloads on Oracle Cloud Infrastructure (OCI).
> - **Binance XMR Delisting Guardrail**: Binance delisted Monero (`XMR`) in February 2024. The default pipeline mines RandomX (`rx/0`) via an auto-exchange pool (`unMineable` or `Zergpool`) paying out in `LTC` on the `LTC` network to a validated Binance deposit address. Direct `XMR -> Binance` configurations are rejected at validation time.

## Architecture

- **`src/m4miner/config.py`**: Pydantic v2 strict configuration models (`1 <= threads <= 10`, `resume_temp_c < max_temp_c < critical_temp_c`, delisted-coin validator).
- **`src/m4miner/security/secrets.py`**: macOS Keychain integration (`security` CLI via argv list), `.env` fallback, and `SecretRedactingFilter`.
- **`src/m4miner/adapters/miner/`**: `XMRigAdapter` (`asyncio.create_subprocess_exec` + `127.0.0.1` HTTP API) and `SimulatedMinerAdapter` for dry-runs/tests.
- **`src/m4miner/adapters/telemetry/macos.py`**: Rootless Apple Silicon telemetry via `macmon pipe -s 1` (null-safe for M4) + `pmset -g therm` throttling detection + optional `powermetrics`.
- **`src/m4miner/adapters/pool/`**: `UnmineableAdapter`, `MoneroOceanAdapter`, `TwoMinersAdapter`, and `ZergpoolAdapter`.
- **`src/m4miner/adapters/exchange/binance.py`**: Signed Binance Wallet SAPI client verifying `enableWithdrawals == False`, `depositEnable == True`, `payout_threshold >= depositDust`, address/memo match, and deposit reconciliation (`/sapi/v1/capital/deposit/hisrec`).
- **`src/m4miner/core/`**: SQLite audit `Ledger`, `ThermalController` hysteresis (`NORMAL`/`THROTTLED`/`PAUSED`/`COOLDOWN`), `Scheduler`, and `Orchestrator`.
- **`src/m4miner/observability/`**: Hardened FastAPI dashboard/control-plane (`BodySizeLimitMiddleware` 1 MiB -> `413`, `RateLimitMiddleware` -> `429`, security headers, constant-time Bearer auth) + macOS/Telegram/Discord notifiers.

## Quick Start (macOS Apple Silicon M4)

```bash
chmod +x scripts/setup_macos.sh
./scripts/setup_macos.sh
source .venv/bin/activate
```

Store secrets securely in macOS Keychain:

```bash
m4miner keychain-set BINANCE_API_KEY
m4miner keychain-set BINANCE_API_SECRET
```

Validate Binance deposit target before mining:

```bash
m4miner validate-exchange --config config/settings.yaml
```

Run in dry-run simulation mode or production mode:

```bash
m4miner run --dry-run
# or with real XMRig:
m4miner run --config config/settings.yaml
```

Local dashboard runs on `http://127.0.0.1:8765`.
