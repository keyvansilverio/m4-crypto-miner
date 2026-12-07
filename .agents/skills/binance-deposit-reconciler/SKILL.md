---
name: binance-deposit-reconciler
description: >-
  Validate Binance deposit addresses, supported networks (`SOL` on Solana, `USDT` on
  `BSC`/BEP20 or `MATIC`/Polygon), Read-Only API key permissions (`Enable Reading` only),
  and reconcile unMineable payouts with `/sapi/v1/capital/deposit/hisrec`.
---

# Binance Deposit Reconciler

Use this skill before starting mining and during payout reconciliation to ensure funds are never sent to a suspended network, wrong address format, or delisted coin (such as XMR), and that Binance API credentials remain strictly **Read-Only**.

For network regex rules and Binance SAPI details, read [binance-networks.md](./references/binance-networks.md).

## Mandatory Safety Rules

1. **Address Format Pre-Flight Regex:**
   - `SOL` / `SOLANA`: Base58 `^[1-9A-HJ-NP-Za-km-z]{32,44}$`
   - `USDT` (`BSC`/BEP20, `MATIC`/Polygon): EVM `^0x[a-fA-F0-9]{40}$`
2. **Strict Read-Only API Key:**
   - Refuse execution unless `/sapi/v1/account/apiRestrictions` has `enableReading: true` and **all** withdrawal/trading permissions (`enableWithdrawals`, `enableSpotAndMarginTrading`, `enableFutures`, `enableMargin`) set to `false`.
3. **Network & Dust Guard:**
   - Check `/sapi/v1/capital/config/getall` for `depositEnable == true` and `pool_payout_threshold >= depositDust`.
4. **TXID Reconciliation:**
   - Match pool payout `txid` values against `/sapi/v1/capital/deposit/hisrec` and record `credited` (`status` 1 or 6) or `exchange_pending` (`status` 0) in SQLite.

## Steps

1. **Run offline mock validation:**
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/binance-deposit-reconciler/scripts/reconcile_binance.py --mock --coin SOL --network SOL --address 11111111111111111111111111111111
   ```
2. **Run live reconciliation using env/Keychain secrets:**
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/binance-deposit-reconciler/scripts/reconcile_binance.py --coin USDT --network BSC --address "0x..."
   ```

## Validation

- Confirm `--mock --coin SOL --network SOL` exits `0`.
- Confirm invalid Base58/EVM addresses or `--coin XMR` fail immediately with exit code `1`.
