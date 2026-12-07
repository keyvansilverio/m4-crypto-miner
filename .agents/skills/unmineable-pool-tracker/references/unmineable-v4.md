# unMineable v4 REST API & Stratum Reference

> **Canonical Host:** `https://api.unmineable.com` (**two `e`s** — do not drop the `e` in `mine`).

## 1. REST API v4 Endpoints

- **Account Summary:** `GET https://api.unmineable.com/v4/address/{ADDRESS}?coin={COIN}`
  - Key fields under `data`: `uuid`, `balance`, `payment_threshold`, `total_paid`,
    `network`, `auto`, `mining_fee`.
- **Account Stats & Rewarded Windows:** `GET https://api.unmineable.com/v4/account/{UUID}/stats`
  - Key fields under `data`:
    - `balance`, `paid`, `mining_fee`
    - `rewarded.past_24h`, `rewarded.past_7d`, `rewarded.past_30d` (used by Hub
      dashboard `8787` for daily/monthly revenue estimates)
    - Algorithm summary blocks (`randomx`, `autolykos`, `kawpow`, `karlsenhash`)
- **Per-Algorithm Worker Breakdown:** `GET https://api.unmineable.com/v4/account/{UUID}/workers`
  - `data` is keyed by algorithm (`randomx`, `autolykos`, `kawpow`, `karlsenhash`).
  - Each block contains `workers[]` with `name`, `online`, `rhr` (`reported_hashrate`),
    `chr` (`calculated_hashrate`), and `last` (epoch ms).
  - When `aokzoe_a1_pro` runs CPU + iGPU (`dual` or `alternating`), the same worker
    name appears under multiple algorithms and must be aggregated per `worker_name`.
- **Payout History:** `GET https://api.unmineable.com/v4/account/{UUID}/payments`
  - Returns `data.list` (or `data`) with `tx` / `txid`, `amount`, `timestamp`, `status`.

## 2. Stratum TLS Endpoints (Port `443`)

| Hardware / Role | Algorithm | Stratum URL |
| :--- | :--- | :--- |
| CPU (Mac Mini M4 & 7840U) | `rx/0` (RandomX) | `stratum+ssl://rx.unmineable.com:443` |
| Radeon 780M (`gfx1103`) | `autolykos2` | `stratum+ssl://autolykos.unmineable.com:443` |
| Radeon 780M (`gfx1103`) | `kawpow` | `stratum+ssl://kp.unmineable.com:443` |
| Radeon 780M (`gfx1103`) | `karlsenhash` | `stratum+ssl://karlsenhash.unmineable.com:443` |

## 3. Stratum User Pattern (Hub & Satellite Workers)

- Pattern: `COIN:ADDRESS.WORKER_NAME#REF_CODE` (or `COIN:ADDRESS:MEMO.WORKER_NAME#REF_CODE`)
- **AOKZOE A1 Pro (Satellite):** `SOL:<BINANCE_SOL_ADDR>.aokzoe_a1_pro#<REF_CODE>`
- **Mac Mini M4 (Hub):** `SOL:<BINANCE_SOL_ADDR>.mac_mini_m4#<REF_CODE>`
  (legacy `mac-mini-m4` also supported via `WORKER_NAME`).
