---
name: unmineable-pool-tracker
description: >-
  Query and track unMineable v4 pool telemetry (`https://api.unmineable.com/v4/address/{ADDRESS}?coin={COIN}`),
  effective/reported hashrate, active workers, pending balance, percentage progress toward
  auto-payout, balance-drop payout detection, and `#REF_CODE` Stratum formatting for SOL and USDT.
---

# unMineable Pool Tracker

Use this skill to inspect unMineable RandomX (`rx/0` over TLS `stratum+ssl://rx.unmineable.com:443`) worker metrics, Stratum credential formatting, and auto-payout progress for **SOL** (Solana) or **USDT** (`BSC`/BEP20 or `MATIC`/Polygon).

For raw endpoint schemas, read [unmineable-v4.md](./references/unmineable-v4.md).

## Stratum User Format

Always format the XMRig `--user` string as:

```text
COIN:BINANCE_ADDRESS.WORKER_NAME#REF_CODE
```

Examples:
- `SOL:7xKp...9vQz.mac-mini-m4#abcd-1234`
- `USDT:0x1234...abcd.mac-mini-m4#abcd-1234` (requires `--tls` on `rx.unmineable.com:443`)

## Steps

1. **Offline / mock validation:**
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/unmineable-pool-tracker/scripts/track_unmineable.py --mock --coin SOL
   ```
2. **Live unMineable v4 query:**
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/unmineable-pool-tracker/scripts/track_unmineable.py --coin SOL --address "<SOLANA_ADDRESS>"
   ```
3. **Auto-payout balance-drop detection:**
   - Compare `balance` against the previous sample; when `balance` drops by >50%, trigger immediate reconciliation against `/v4/account/{uuid}/payments` and Binance `/sapi/v1/capital/deposit/hisrec`.

## Validation

- Verify `track_unmineable.py --mock --coin SOL` exits `0` and outputs valid JSON containing `payout_progress_pct`, `balance`, `payment_threshold`, and `payments`.
