# Binance Wallet SAPI Reference

## Endpoints & Security Type

All Wallet SAPI endpoints require `USER_DATA` signing (`HMAC-SHA256` over the
query string using `BINANCE_API_SECRET`, plus `X-MBX-APIKEY` header).

| Endpoint | Weight | Purpose |
| :--- | :--- | :--- |
| `GET /sapi/v1/account/apiRestrictions` | 1 | Confirm `enableWithdrawals == false` and `ipRestrict` |
| `GET /sapi/v1/capital/config/getall` | 1 | Check `networkList[].depositEnable`, `depositDust`, `minConfirm` |
| `GET /sapi/v1/capital/deposit/address` | 1 | Verify `address` and `tag` (memo) for `coin` + `network` |
| `GET /sapi/v1/capital/deposit/hisrec` | 1 | Reconcile deposits (`0`=pending, `1`=success, `6`=credited) |

## Safety Checklist

- Never print `BINANCE_API_KEY`, `BINANCE_API_SECRET`, or signed query strings
  in logs, exceptions, or JSON reports.
- Always compare `depositDust` against the pool's minimum payout threshold;
  set at least a 2x margin above `depositDust` where supported.
