---
name: mining-pool-orchestrator
description: >-
  Query and normalize mining pool API telemetry across unMineable, Zergpool,
  MoneroOcean, 2Miners, HeroMiners, and ViaBTC/F2Pool. Use when checking
  effective hashrate, accepted vs rejected shares, pending balance, or payout
  threshold progress before reconciling exchange deposits.
---

# Mining Pool Orchestrator

Use this skill to integrate and inspect pool API metrics, detect elevated share
rejection rates, and monitor progress toward minimum payout thresholds.

For exact REST endpoints and payload normalization rules, read
[pool-endpoints.md](./references/pool-endpoints.md).

## Supported Pool Strategies

- **Auto-exchange direct to exchange-supported asset (Option A — recommended for Binance):**
  - **unMineable (`unmineable`):** Mine `rx/0` (RandomX) and auto-convert to `LTC`,
    `TRX`, `SOL`, or `USDT` (BEP20) with flat 1% fee and low minimum thresholds.
  - **Zergpool (`zergpool`):** Multi-algo pool supporting `rx/0` with auto-exchange
    to `LTC`, `BTC`, `DOGE`, or `USDT` (0.5% base fee).
- **Direct coin / algo-switching pools (Option B — local intermediate wallet):**
  - **MoneroOcean (`moneroocean`):** Profit-switching RandomX/variants paying in `XMR`
    to a local self-custody wallet (do NOT point `XMR` directly at Binance).
  - **2Miners (`2miners`) & HeroMiners (`herominers`):** Coin-specific Stratum/API
    pools (e.g., `RVN`, `ERG`, `XMR`, `ZEPH`).
- **Large multi-coin pools (`ViaBTC` / `F2Pool`):** Primarily suited for ASIC
  (`BTC`, `LTC`, `KAS`) or GPU (`RVN`, `ETC`) rigs; require authenticated API keys
  for detailed worker/earning queries and are not optimal for Apple M4 CPU mining.

## Procedure

1. **Offline mock validation** (verifies parser and output schema without network):
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/mining-pool-orchestrator/scripts/check_pool.py --pool unmineable --coin LTC --address ltc1qexampleaddress --mock
   ```
2. **Live pool query:**
   ```bash
   /opt/homebrew/bin/python3.12 /Volumes/Keyvan_500GB_m2/.agents/skills/mining-pool-orchestrator/scripts/check_pool.py --pool moneroocean --coin XMR --address <WALLET_ADDRESS> --json
   ```
3. **Evaluate health & payout readiness:**
   - **Effective hashrate:** Verify reported pool hashrate tracks within ~15% of local
     `xmrig` 15m average (`~4.0–4.4 kH/s` on M4 P-cores).
   - **Share rejection rate:** Alert if `rejected / (accepted + rejected) > 5%`
     and trigger watchdog failover if `> 20%`.
   - **Payout threshold:** Confirm `payout_threshold >= exchange_depositDust`
     before enabling automatic payouts.

## Validation

- Run [check_pool.py](./scripts/check_pool.py) with `--mock` against all five
  pools (`unmineable`, `zergpool`, `moneroocean`, `2miners`, `herominers`) and
  confirm exit code `0` and valid JSON output.
