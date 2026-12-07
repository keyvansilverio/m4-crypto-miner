# Mining Pool API Endpoints & Normalization

## Endpoints Used by `check_pool.py`

| Pool | Endpoint Pattern | Key Fields Normalized |
| :--- | :--- | :--- |
| `unmineable` | `GET https://api.unmineable.com/v4/address/{address}?coin={coin}` (+ `/v4/account/{uuid}/workers`) | `data.balance`, `data.payment_threshold`, worker `rhr` / `chr` |
| `zergpool` | `GET https://zergpool.com/api/walletEx?address={address}` | `unpaid`, `balance`, `minpay`, `miners[].accepted` / `rejected` / `hashrate` |
| `moneroocean` | `GET https://api.moneroocean.stream/miner/{address}/stats` | `hash2` (pay H/s), `amtDue` (`1e-12` XMR), `validShares`, `invalidShares` |
| `2miners` | `GET https://{coin}.2miners.com/api/accounts/{address}` | `hashrate` / `currentHashrate`, `stats.balance`, `sharesValid`, `sharesInvalid`, `config.minPayout` |
| `herominers` | `GET https://{coin}.herominers.com/api/stats_address?address={address}` | `stats.hashrate`, `stats.balance`, `stats.hashes`, `workers` |

## Authenticated Pools (Reference Only)

- **ViaBTC:** `https://www.viabtc.net/res/openapi/v1/...` (HMAC/API-Key auth,
  designed for Scrypt/SHA256 ASIC accounts).
- **F2Pool:** `POST https://api.f2pool.com/v2/hash_rate/info` with `F2P-API-SECRET`
  header (account-based mining rather than anonymous wallet polling).
