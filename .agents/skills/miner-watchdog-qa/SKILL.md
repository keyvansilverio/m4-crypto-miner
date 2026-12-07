---
name: miner-watchdog-qa
description: >-
  Run automated QA, failure-mode simulations (network outages, >20% rejected
  shares, thermal overheating, API 503 responses), static/security checks, and
  macOS launchd plist validation for m4-crypto-miner. Use before releases,
  after config/adapter edits, or when debugging watchdog daemon behavior.
---

# Miner Watchdog QA & Launchd Runbook

Use this skill to execute the full QA and security verification suite on
`m4-crypto-miner`, simulate operational faults, and validate macOS `launchd`
daemonization.

For failure simulation expectations and recovery assertions, read
[failure-simulation-matrix.md](./references/failure-simulation-matrix.md).

## Full QA Suite

Run [run_qa_suite.sh](./scripts/run_qa_suite.sh) against the project directory:

```bash
/Volumes/Keyvan_500GB_m2/.agents/skills/miner-watchdog-qa/scripts/run_qa_suite.sh /Volumes/Keyvan_500GB_m2/m4-crypto-miner
```

The suite verifies:
1. Unit & fault-simulation tests: `.venv/bin/pytest`
2. Linting & style rules: `.venv/bin/ruff check`
3. Security static analysis: `.venv/bin/bandit -r src -ll`
4. Daemon plist syntax: `plutil -lint launchd/com.m4miner.orchestrator.plist`
5. Terraform IaC formatting & schema: `terraform fmt -check` and `terraform validate`

## Failure Simulation Checklist

When verifying watchdog resilience via `pytest` or dry-run integration tests,
confirm all four fault modes are covered:
1. **Internet outage / Stratum drop:** Pool & exchange clients raise timeout/network
   errors without crashing the orchestrator loop; backoff & retry engage.
2. **Share rejection spike (`> 20%`):** Watchdog logs an alert and triggers
   miner restart/failover when rejection rate crosses the threshold.
3. **Thermal overheating (`>= max_temp_c` / `critical_temp_c`):** `ThermalController`
   transitions `NORMAL -> THROTTLED -> PAUSED` (via XMRig `/json_rpc` `pause`)
   and resumes only after cooling below `resume_temp_c` (hysteresis).
4. **Exchange / Pool API `503 Service Unavailable`:** Retries with bounded
   exponential backoff and preserves existing ledger state without false payouts.

## macOS `launchd` Daemonization

1. Validate the plist before loading:
   ```bash
   plutil -lint /Volumes/Keyvan_500GB_m2/m4-crypto-miner/launchd/com.m4miner.orchestrator.plist
   ```
2. Install and load as a user LaunchAgent (never run as root unless required):
   ```bash
   cp /Volumes/Keyvan_500GB_m2/m4-crypto-miner/launchd/com.m4miner.orchestrator.plist ~/Library/LaunchAgents/
   launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.m4miner.orchestrator.plist
   ```
3. Check status or unload cleanly:
   ```bash
   launchctl print "gui/$(id -u)/com.m4miner.orchestrator"
   launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/com.m4miner.orchestrator.plist
   ```

## Validation

- Confirm `run_qa_suite.sh` exits `0` with all checks reporting `PASS`.
- Confirm `launchctl print` shows `state = running` (or expected exit code `0`
  in dry-run) and zero secret leakage in `~/Library/Logs/` or stdout logs.
