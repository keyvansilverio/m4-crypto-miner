# unMineable v4 REST API Reference

- **Account Summary:** `GET https://api.unmineable.com/v4/address/{ADDRESS}?coin={COIN}`
  - Key fields under `data`: `uuid`, `balance`, `payment_threshold`, `total_paid`, `network`.
- **Algorithm & Worker Stats:** `GET https://api.unmineable.com/v4/account/{UUID}/stats`
  - RandomX stats under `data.randomx`: `reported_hashrate`, `calculated_hashrate`, `workers`.
- **Payout History:** `GET https://api.unmineable.com/v4/account/{UUID}/payments`
  - Returns sent transactions with `tx` / `txid`, `amount`, `timestamp`, and `status`.
- **Stratum TLS Endpoint:** `stratum+ssl://rx.unmineable.com:443`
- **Stratum User Pattern:** `COIN:ADDRESS.WORKER#REF_CODE` (or `COIN:ADDRESS:MEMO.WORKER#REF_CODE`).
