---
name: binance-deposit-reconciler
description: >-
  Validate Binance deposit addresses, supported networks (`SOL` on Solana, `USDT` on
  `BSC`/BEP20 or `MATIC`/Polygon), strict Read-Only API key permissions (`Enable Reading`
  only, forbidding withdrawals/trading/internal & universal transfers), SQLite payout
  reconciliation, Hub-centralized Binance polling (`ROLE=hub` vs `ROLE=satellite`),
  and cross-host secret storage (macOS Keychain / Windows Credential Manager).
---

# Binance Deposit Reconciler

Use this skill before starting mining and during payout reconciliation to ensure funds
are never sent to a suspended network, wrong address format, or delisted coin (such
as `XMR`), and that Binance API credentials remain strictly **Read-Only** and
**IP-restricted**.

For network regex rules, SAPI permission checks, SQLite schema compatibility, and
cross-OS credential sharing, read [binance-networks.md](./references/binance-networks.md).

## Hub vs Satellite Rule (`ROLE=hub` vs `ROLE=satellite`)

- **Hub (`mac_mini_m4`, `ROLE=hub`):** Owns centralized Binance SAPI validation and
  `/sapi/v1/capital/deposit/hisrec` reconciliation, preventing rate-limit contention
  and duplicate ledger writes.
- **Satellite (`aokzoe_a1_pro`, `ROLE=satellite`):** Does **not** call Binance APIs.
  It runs local address-format regex validation (`SOL` Base58 / `USDT` EVM `0x`) and
  hardware/AC/Admin pre-flight only, reporting telemetry to the Hub on port `8788`.

## Mandatory Safety Rules

1. **Address Format Pre-Flight Regex:**
   - `SOL` / `SOLANA`: Base58 `^[1-9A-HJ-NP-Za-km-z]{32,44}$`
   - `USDT` (`BSC`/BEP20, `MATIC`/Polygon): EVM `^0x[a-fA-F0-9]{40}$`
2. **Strict Read-Only API Key + IP Restriction:**
   - Refuse execution unless `/sapi/v1/account/apiRestrictions` has `enableReading: true`
     and **all** sensitive flags are `false`: `enableWithdrawals`,
     `enableSpotAndMarginTrading`, `enableFutures`, `enableMargin`,
     `enableInternalTransfer`, `permitsUniversalTransfer`, and `enableVanillaOptions`.
   - Restrict the Binance API key to trusted Hub public IPv4 address(es) in Binance
     API Management (`Restrict access to trusted IPs only`).
3. **Network & Dust Guard:**
   - Check `/sapi/v1/capital/config/getall` for `depositEnable == true` and
     `pool_payout_threshold >= depositDust`.
4. **TXID Reconciliation & SQLite Persistence:**
   - Match pool payout `txid` values against `/sapi/v1/capital/deposit/hisrec` and
     record `credited` (`status` 1 or 6) or `exchange_pending` (`status` 0) in SQLite
     (`payout_events`), tagged with `--worker` (default `aokzoe_a1_pro`).

## Cross-Host Credential Sharing

- **Mac Mini M4 (Hub):** Store `BINANCE_API_KEY` / `BINANCE_API_SECRET` in **macOS
  Keychain** (or `.env` chmod `600`, never committed to Git).
- **AOKZOE A1 Pro (Satellite / Standalone Failover):** Use **Windows Credential
  Manager** via Python `keyring` (only `NODE_TOKEN` is needed in Satellite mode; if
  temporarily promoted to standalone, store Binance Read-Only keys in Windows
  Credential Manager, alongside shared `.env` keys such as `WORKER_NAME=aokzoe_a1_pro`).

## Steps

1. **Run offline mock validation (with optional SQLite persistence):**
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/binance-deposit-reconciler/scripts/reconcile_binance.py --mock --coin SOL --network SOL --address 11111111111111111111111111111111
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/binance-deposit-reconciler/scripts/reconcile_binance.py --mock --coin SOL --network SOL --worker aokzoe_a1_pro --sqlite-db /tmp/test_reconcile.db
   ```
2. **Run live reconciliation on Hub (`mac_mini_m4`):**
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/binance-deposit-reconciler/scripts/reconcile_binance.py --coin USDT --network BSC --address "0x..." --worker mac_mini_m4 --sqlite-db data/m4miner.db
   ```

## Validation

- Confirm `--mock --coin SOL --network SOL` exits `0`.
- Confirm invalid Base58/EVM addresses or `--coin XMR` fail immediately with exit code `1`.
- Confirm `--sqlite-db` writes reconciled rows into `payout_events` in both `--mock` and live modes.
