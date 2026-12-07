# Watchdog Failure Simulation Matrix

| Fault Scenario | Trigger Condition | Expected Watchdog Behavior | Verification Target |
| :--- | :--- | :--- | :--- |
| Internet / DNS outage | `httpx.ConnectError` / `TimeoutException` | Bounded retry + `alert`, loop stays alive, local miner monitored | `tests/` mock network failure |
| Share rejection > 20% | `rejected / total > 0.20` over sample window | Log warning/critical event, emit notification, restart or pause miner | `orchestrator.py` share watchdog |
| Thermal overheating | `temp_c >= max_temp_c` (`82 C`) or `critical_temp_c` (`90 C`) | Pause via XMRig JSON-RPC (`pause`), wait until `temp_c <= resume_temp_c` (`72 C`) | `thermal.py` hysteresis state machine |
| Upstream API `503` | Pool or Binance returns HTTP `503` | Exponential backoff, skip payout reconciliation cycle cleanly, no crash | `respx` HTTP 503 mock tests |

## Static & Security Audit Notes

- `ruff check`: enforces clean imports, unused variables, and Python 3.12+ idioms.
- `bandit -r src -ll`: catches `shell=True`, insecure temp files, hardcoded secrets,
  weak hashes, and unsafe deserialization (`yaml.load` vs `yaml.safe_load`).
- `plutil -lint`: rejects malformed XML, missing keys, or invalid types in `.plist`.
