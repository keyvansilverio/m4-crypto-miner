# Binance Deposit Network & Permission Rules

- **Supported Preferred Targets:**
  - `SOL` on `SOL` (Solana): Base58 address (`^[1-9A-HJ-NP-Za-km-z]{32,44}$`).
  - `USDT` on `BSC` (BEP20) or `MATIC` (Polygon): EVM `0x` address (`^0x[a-fA-F0-9]{40}$`).
- **Blocked Coins:** `XMR` (delisted Feb 2024).
- **Required API Key Scope:** `enableReading: true` ONLY (`enableWithdrawals`, `enableSpotAndMarginTrading`, `enableFutures`, `enableMargin` must all be `false`).
- **Endpoints:**
  - `GET /sapi/v1/account/apiRestrictions`
  - `GET /sapi/v1/capital/config/getall`
  - `GET /sapi/v1/capital/deposit/address`
  - `GET /sapi/v1/capital/deposit/hisrec` (`status`: `0`=pending, `1`=success, `6`=credited)
