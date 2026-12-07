---
name: exchange-payout-automation
description: >-
  Validate Binance deposit readiness, network rules, memo/tag accuracy,
  depositDust vs pool payout threshold, delisted coin blocks (XMR), and
  minimum-privilege API key permissions via Binance Wallet SAPI. Use before
  starting a miner pointing at a Binance address or when reconciling payouts.
---

# Exchange Payout Automation (Binance Wallet SAPI)

Use this skill to enforce mandatory pre-flight safety checks before directing
pool payouts to a Binance deposit address and to reconcile credited deposits.

For SAPI authentication details and status codes, read
[binance-sapi.md](./references/binance-sapi.md).

## Mandatory Guardrails

1. **Delisted Coin Block:** Binance delisted Monero (`XMR`) in February 2024.
   Never configure `XMR` as a direct Binance deposit target; mine `rx/0` via an
   auto-exchange pool (e.g., unMineable/Zergpool) paying out in `LTC`, `TRX`,
   `SOL`, or `USDT` (`BSC`/`TRC20`), or use a local self-custody XMR wallet.
2. **Minimum-Privilege API Key (`enableWithdrawals == False`):**
   - Query `GET /sapi/v1/account/apiRestrictions` and **abort startup** if
     `enableWithdrawals` is `true`.
   - Enable **Reading** only (plus Spot Trading only if performing automated
     post-deposit conversions) and restrict the key with an **IP Whitelist**.
   - Supply `BINANCE_API_KEY` and `BINANCE_API_SECRET` solely via environment
     variables or macOS Keychain — never hardcode or log secrets.
3. **Strict Network, Memo/Tag, and Dust Checks:**
   - `GET /sapi/v1/capital/config/getall`: confirm `depositEnable == true` for
     the selected `coin` + `network` and verify `pool_threshold >= depositDust`
     (otherwise small pool payouts are silently lost as uncreditable dust).
   - `GET /sapi/v1/capital/deposit/address`: confirm the configured pool
     payout address and `tag` / `memo` exactly match Binance's returned values.
4. **Deposit Reconciliation:**
   - `GET /sapi/v1/capital/deposit/hisrec`: poll pending (`status=0`), credited
     (`status=6`), and successful (`status=1`) deposits by `coin` and time window.

## Procedure

1. **Offline mock validation:**
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/exchange-payout-automation/scripts/validate_binance_deposit.py \
     --coin LTC --network LTC --address ltc1qexamplebinancedeposit0001 --pool-threshold 0.00075 --mock
   ```
   Verify the delisted-coin guardrail blocks `XMR`:
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/exchange-payout-automation/scripts/validate_binance_deposit.py \
     --coin XMR --network XMR --address 44example --mock
   ```
2. **Live pre-flight check (requires `BINANCE_API_KEY` and `BINANCE_API_SECRET`):**
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/exchange-payout-automation/scripts/validate_binance_deposit.py \
     --coin LTC --network LTC --address "$POOL_PAYOUT_ADDRESS" --pool-threshold 0.00075 --check-history
   ```

## Validation

- Confirm `--mock` returns exit code `0` for `LTC`/`LTC` (`pool-threshold 0.00075`)
  and exits non-zero when `--coin XMR` or `--pool-threshold 0.00001` (below
  `depositDust`) is passed.
