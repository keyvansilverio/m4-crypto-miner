---
name: unmineable-pool-tracker
description: >-
  Query and track unMineable v4 pool telemetry (`https://api.unmineable.com/v4/address/{ADDRESS}?coin={COIN}`,
  `/v4/account/{uuid}/workers`, `/v4/account/{uuid}/stats`), multi-algorithm worker aggregation
  (CPU randomx + iGPU autolykos/kawpow/karlsenhash for mac_mini_m4 and aokzoe_a1_pro),
  rewarded 24h/7d/30d stats, auto-payout progress, and Stratum `#REF_CODE` formatting.
---

# unMineable Pool Tracker

Use this skill to inspect unMineable v4 telemetry for CPU (`rx/0`) and Radeon 780M
iGPU (`autolykos`, `kawpow`, `karlsenhash`) workers across **Mac Mini M4 Hub**
(`mac_mini_m4` / `mac-mini-m4`, port `8787`) and **AOKZOE A1 Pro Satellite**
(`aokzoe_a1_pro`), sharing the same payout wallet for **SOL** (Solana) or
**USDT** (`BSC`/BEP20 or `MATIC`/Polygon).

> **Host spelling notice:** Always use `https://api.unmineable.com` (with **two**
> `e`s: `un-mine-able`). Never use `unminable.com`.

For raw endpoint schemas and multi-algo Stratum endpoints, read
[unmineable-v4.md](./references/unmineable-v4.md).

## Stratum Endpoints & User Format

- **CPU (`RandomX`):** `stratum+ssl://rx.unmineable.com:443` (`--tls`)
- **iGPU (`Autolykos2`):** `stratum+ssl://autolykos.unmineable.com:443`
- **iGPU (`KawPow`):** `stratum+ssl://kp.unmineable.com:443`
- **iGPU (`KarlsenHash`):** `stratum+ssl://karlsenhash.unmineable.com:443`

Always format the miner `--user` / `--wallet` string as:

```text
COIN:BINANCE_ADDRESS.WORKER_NAME#REF_CODE
```

Examples:
- `SOL:7xKp...9vQz.aokzoe_a1_pro#abcd-1234`
- `SOL:7xKp...9vQz.mac_mini_m4#abcd-1234`
- `USDT:0x1234...abcd.aokzoe_a1_pro#abcd-1234`

## Steps

1. **Offline / mock validation (backward compatible & worker-filtered):**
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/unmineable-pool-tracker/scripts/track_unmineable.py --mock --coin SOL
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/unmineable-pool-tracker/scripts/track_unmineable.py --mock --coin SOL --worker aokzoe_a1_pro
   ```
2. **Live unMineable v4 query (centralized on Hub `mac_mini_m4`):**
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/unmineable-pool-tracker/scripts/track_unmineable.py --coin SOL --address "<SOLANA_ADDRESS>" --worker aokzoe_a1_pro
   ```
3. **Auto-payout balance-drop detection:**
   - Compare `balance` against the previous sample; when `balance` drops by >50%,
     trigger immediate Hub reconciliation against `/v4/account/{uuid}/payments`
     and Binance `/sapi/v1/capital/deposit/hisrec`.

## Validation

- Verify `track_unmineable.py --mock --coin SOL` exits `0` and outputs valid JSON
  containing `payout_progress_pct`, `balance`, `payment_threshold`, `payments`,
  `rewarded` (`past_24h`, `past_7d`, `past_30d`), and `worker_aggregates`.
- Verify `--worker aokzoe_a1_pro` aggregates both CPU (`randomx`) and iGPU
  (`autolykos`/`kawpow`/`karlsenhash`) entries for that worker.
