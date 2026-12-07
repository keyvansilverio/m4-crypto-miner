# Binance Deposit Network, Permission & Credential Reference

## 1. Supported Targets & Delisted Blocks

- **Supported Preferred Targets:**
  - `SOL` on `SOL` (Solana): Base58 address (`^[1-9A-HJ-NP-Za-km-z]{32,44}$`).
  - `USDT` on `BSC` (BEP20) or `MATIC` (Polygon): EVM `0x` address (`^0x[a-fA-F0-9]{40}$`).
- **Blocked Coins:** `XMR` (delisted Feb 2024; must exit `1` immediately).

## 2. Strict Read-Only API Key Scope & IP Restriction

- Required: `enableReading: true`.
- Must **all** be `false` in `GET /sapi/v1/account/apiRestrictions`:
  - `enableWithdrawals`
  - `enableSpotAndMarginTrading`
  - `enableMargin`
  - `enableFutures`
  - `enableInternalTransfer`
  - `permitsUniversalTransfer`
  - `enableVanillaOptions`
- **IP Restriction:** Bind the Binance Read-Only API key to the Hub's public IPv4
  address in Binance API Management (`Restrict access to trusted IPs only`).

## 3. Hub & Satellite Architecture Policy

- **`ROLE=hub` (`mac_mini_m4`):** Holds Binance Read-Only credentials, polls
  `/sapi/v1/capital/deposit/hisrec`, and updates SQLite `payout_events`.
- **`ROLE=satellite` (`aokzoe_a1_pro`):** Does **not** query Binance APIs (prevents
  duplicate reconciliation & IP/rate-limit issues). Uses `NODE_TOKEN` + local address
  regex pre-flight only.

## 4. Credential Sharing (Mac Mini M4 & AOKZOE A1 Pro)

- **macOS (Mac Mini M4):** `security add-generic-password` / `keyring` backed by
  **macOS Keychain**.
- **Windows 11 (AOKZOE A1 Pro):** `keyring` backed by **Windows Credential Manager**
  (`keyring.backends.Windows.WinVaultKeyring`), paired with non-secret `.env` settings
  (`ROLE=satellite`, `WORKER_NAME=aokzoe_a1_pro`, `SATELLITE_PORT=8788`). Never commit
  `.env` or API secrets into Git or PyInstaller bundles.

## 5. Binance SAPI Endpoints & SQLite Mapping

- `GET /sapi/v1/account/apiRestrictions`
- `GET /sapi/v1/capital/config/getall`
- `GET /sapi/v1/capital/deposit/address`
- `GET /sapi/v1/capital/deposit/hisrec` (`status`: `0`=pending -> `exchange_pending`,
  `1`=success / `6`=credited -> `credited`, `7`=wrong_deposit, `8`=waiting_user_confirm)
- **SQLite (`payout_events`):** Stores `txid`, `pool_provider`, `coin`, `network`,
  `amount`, `status`, `exchange_status_code`, `pool_seen_at`, `exchange_seen_at`,
  `credited_at`, `notes`, and backwards-compatible `worker_name`.
