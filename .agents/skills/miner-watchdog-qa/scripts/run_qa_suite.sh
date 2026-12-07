#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${1:-${M4MINER_PROJECT_DIR:-/Volumes/Keyvan_500GB_m2/m4-crypto-miner}}"

if [[ ! -d "$PROJECT_DIR" ]]; then
  echo "[ERROR] Project directory not found: $PROJECT_DIR" >&2
  exit 2
fi

cd "$PROJECT_DIR"
echo "==> Running m4-crypto-miner QA suite in: $PROJECT_DIR"

FAILURES=0

run_check() {
  local label="$1"
  shift
  echo
  echo "--> [$label] $*"
  if "$@"; then
    echo "[PASS] $label"
  else
    echo "[FAIL] $label" >&2
    FAILURES=$((FAILURES + 1))
  fi
}

# 1. pytest
if [[ -x ".venv/bin/pytest" ]]; then
  run_check "pytest" .venv/bin/pytest
else
  echo "[FAIL] pytest: .venv/bin/pytest not found" >&2
  FAILURES=$((FAILURES + 1))
fi

# 2. ruff check
if [[ -x ".venv/bin/ruff" ]]; then
  run_check "ruff" .venv/bin/ruff check .
else
  echo "[FAIL] ruff: .venv/bin/ruff not found" >&2
  FAILURES=$((FAILURES + 1))
fi

# 3. bandit security scan
if [[ -x ".venv/bin/bandit" ]]; then
  run_check "bandit" .venv/bin/bandit -r src -ll
else
  echo "[FAIL] bandit: .venv/bin/bandit not found" >&2
  FAILURES=$((FAILURES + 1))
fi

# 4. launchd plist lint
PLIST_PATH="launchd/com.m4miner.orchestrator.plist"
if [[ -f "$PLIST_PATH" ]]; then
  run_check "plutil" plutil -lint "$PLIST_PATH"
else
  echo "[FAIL] plutil: $PLIST_PATH not found" >&2
  FAILURES=$((FAILURES + 1))
fi

# 5. Terraform fmt-check & validate
TF_DIR="infra/oci/terraform"
if [[ -d "$TF_DIR" ]]; then
  if command -v terraform >/dev/null 2>&1; then
    run_check "terraform-fmt" terraform -chdir="$TF_DIR" fmt -check -recursive
    if [[ -d "$TF_DIR/.terraform" ]]; then
      run_check "terraform-validate" terraform -chdir="$TF_DIR" validate
    else
      echo "--> [terraform-validate] Initializing backend=false for offline schema validation"
      if terraform -chdir="$TF_DIR" init -backend=false -input=false >/dev/null 2>&1; then
        run_check "terraform-validate" terraform -chdir="$TF_DIR" validate
      else
        run_check "terraform-validate" terraform -chdir="$TF_DIR" validate
      fi
    fi
  else
    echo "[FAIL] terraform: binary not found in PATH" >&2
    FAILURES=$((FAILURES + 1))
  fi
else
  echo "[FAIL] terraform: $TF_DIR not found" >&2
  FAILURES=$((FAILURES + 1))
fi

echo
if [[ "$FAILURES" -eq 0 ]]; then
  echo "==> QA SUITE PASSED (0 failures)"
  exit 0
else
  echo "==> QA SUITE FAILED ($FAILURES failure(s))" >&2
  exit 1
fi
