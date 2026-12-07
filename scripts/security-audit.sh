#!/usr/bin/env bash
# Continuous Security Audit & Verification Gate for m4-crypto-miner
# Usage: ./scripts/security-audit.sh [--strict]
set -uo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STRICT_MODE="${1:-}"

PASS_COUNT=0
FAIL_COUNT=0
SKIP_COUNT=0
SUMMARY_LINES=()

record_pass() {
  PASS_COUNT=$((PASS_COUNT + 1))
  SUMMARY_LINES+=("$(printf '[PASS] %-48s %s' "$1" "${2:-}")")
}

record_fail() {
  FAIL_COUNT=$((FAIL_COUNT + 1))
  SUMMARY_LINES+=("$(printf '[FAIL] %-48s %s' "$1" "${2:-}")")
}

record_skip() {
  local name="$1"
  local reason="${2:-tool or stack not present}"
  if [[ "$STRICT_MODE" == "--strict" ]]; then
    FAIL_COUNT=$((FAIL_COUNT + 1))
    SUMMARY_LINES+=("$(printf '[FAIL] %-48s (strict: %s)' "$name" "$reason")")
  else
    SKIP_COUNT=$((SKIP_COUNT + 1))
    SUMMARY_LINES+=("$(printf '[SKIP] %-48s (%s)' "$name" "$reason")")
  fi
}

run_step() {
  local name="$1"
  local workdir="$2"
  shift 2
  echo ""
  echo "========================================================================"
  echo "==> ${name}"
  echo "========================================================================"
  if (cd "$workdir" && "$@"); then
    record_pass "$name"
  else
    record_fail "$name"
  fi
}

resolve_py_bin() {
  local tool="$1"
  if [[ -x "${ROOT_DIR}/.venv/bin/${tool}" ]]; then
    echo "${ROOT_DIR}/.venv/bin/${tool}"
    return 0
  elif command -v "$tool" >/dev/null 2>&1; then
    command -v "$tool"
    return 0
  fi
  return 1
}

echo "Continuous Security Audit (m4-crypto-miner)"
echo "Workspace: ${ROOT_DIR}"

# 1. Python Lint, SAST & Tests
if RUFF_BIN="$(resolve_py_bin ruff)"; then
  run_step "Python Lint (ruff check src tests)" "${ROOT_DIR}" \
    "$RUFF_BIN" check src tests
else
  record_skip "Python Lint (ruff)" "ruff not installed"
fi

if BANDIT_BIN="$(resolve_py_bin bandit)"; then
  run_step "Python SAST (bandit -r src -ll)" "${ROOT_DIR}" \
    "$BANDIT_BIN" -r src -ll
else
  record_skip "Python SAST (bandit)" "bandit not installed"
fi

if PYTEST_BIN="$(resolve_py_bin pytest)"; then
  run_step "Python Full QA Suite (pytest -v)" "${ROOT_DIR}" \
    "$PYTEST_BIN" -v
else
  record_skip "Python Full QA Suite (pytest)" "pytest not installed"
fi

# 2. macOS launchd & Widget Plist Validation
if command -v plutil >/dev/null 2>&1; then
  for plist in \
    "launchd/com.m4miner.orchestrator.plist" \
    "launchd/com.m4miner.widget.plist" \
    "macos-widget/Info.plist"; do
    if [[ -f "${ROOT_DIR}/${plist}" ]]; then
      run_step "macOS Plist (${plist})" "${ROOT_DIR}" plutil -lint "${plist}"
    fi
  done
else
  record_skip "macOS Plist (plutil -lint)" "plutil not installed"
fi

# 2b. Windows EXE Packaging, UAC Manifest, Task XML, Firewall & CI Validation
WIN_SPEC_VALIDATOR="${ROOT_DIR}/.agents/skills/windows-exe-packager-qa/scripts/verify_win_build_spec.py"
if [[ -f "${WIN_SPEC_VALIDATOR}" ]]; then
  if PY_WIN_BIN="$(resolve_py_bin python3.12 || resolve_py_bin python)"; then
    run_step "Windows Build Spec & CI Gate" "${ROOT_DIR}" \
      "$PY_WIN_BIN" "$WIN_SPEC_VALIDATOR" \
      --spec windows/packaging/CryptoMiner.spec \
      --manifest windows/packaging/app.manifest \
      --task-xml windows/packaging/CryptoMinerTask.xml \
      --workflow .github/workflows/build-windows-exe.yml \
      --firewall-ps1 windows/scripts/firewall_satellite.ps1
  else
    record_skip "Windows Build Spec & CI Gate" "python3.12 not installed"
  fi
fi

# 3. Git Secrets & Sensitive Files Hygiene
echo ""
echo "========================================================================"
echo "==> Git Secrets & Sensitive Files Hygiene"
echo "========================================================================"
if git -C "${ROOT_DIR}" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  TRACKED_SENSITIVE="$(git -C "${ROOT_DIR}" ls-files | grep -E '(^|/)\.env$|\.(pem|key|jks|keystore|tfstate|tfstate\.backup)$|terraform\.tfvars$' || true)"
else
  TRACKED_SENSITIVE="$(find "${ROOT_DIR}" -maxdepth 4 -not -path '*/.venv/*' -not -path '*/.terraform/*' \( -name '.env' -o -name '*.tfstate' -o -name '*.tfstate.backup' -o -name 'terraform.tfvars' \) 2>/dev/null || true)"
fi
if [[ -z "$TRACKED_SENSITIVE" ]]; then
  echo "[OK] No sensitive artifacts (.env/.tfstate/terraform.tfvars) tracked or leaked"
  record_pass "Git Hygiene (No tracked secrets/tfstate)"
else
  echo "[ERROR] Sensitive artifacts detected:"
  echo "$TRACKED_SENSITIVE"
  record_fail "Git Hygiene (No tracked secrets/tfstate)"
fi

# 4. Terraform Format & Validate
TF_DIR="${ROOT_DIR}/infra/oci/terraform"
if [[ -f "${TF_DIR}/main.tf" ]]; then
  if command -v terraform >/dev/null 2>&1; then
    run_step "Terraform fmt (infra/oci/terraform)" "${ROOT_DIR}" \
      terraform -chdir=infra/oci/terraform fmt -check
    if [[ -d "${TF_DIR}/.terraform" ]]; then
      run_step "Terraform validate (infra/oci/terraform)" "${ROOT_DIR}" \
        terraform -chdir=infra/oci/terraform validate
    else
      run_step "Terraform init & validate (infra/oci/terraform)" "${ROOT_DIR}" \
        bash -c "terraform -chdir=infra/oci/terraform init -backend=false >/dev/null && terraform -chdir=infra/oci/terraform validate"
    fi
  else
    record_skip "Terraform Format & Validate" "terraform not installed"
  fi
fi

# 5. Docker Compose Validation
if [[ -f "${ROOT_DIR}/infra/compose/docker-compose.oci.yml" ]]; then
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    ENV_ARG=()
    [[ -f "${ROOT_DIR}/.env.example" ]] && ENV_ARG=(--env-file "${ROOT_DIR}/.env.example")
    run_step "Docker Compose Config (docker-compose.oci.yml)" "${ROOT_DIR}" \
      env CONTROL_PLANE_TOKEN=ci-validation-placeholder \
      docker compose "${ENV_ARG[@]}" -f infra/compose/docker-compose.oci.yml config -q
  else
    record_skip "Docker Compose Config" "docker compose not installed"
  fi
fi

# 6. Checkov IaC & CI/CD SAST
if command -v checkov >/dev/null 2>&1; then
  run_step "IaC SAST (checkov infra/oci/terraform)" "${ROOT_DIR}" \
    checkov -d infra/oci/terraform --skip-path terraform.tfvars --compact --quiet
  if [[ -d "${ROOT_DIR}/.github/workflows" ]]; then
    run_step "CI/CD SAST (checkov .github/workflows)" "${ROOT_DIR}" \
      checkov -d .github/workflows --compact --quiet
  fi
else
  record_skip "Checkov IaC & CI SAST" "checkov not installed"
fi

# 7. Trivy Misconfig / Vuln / Secret Scan
if command -v trivy >/dev/null 2>&1; then
  run_step "IaC Scan (trivy config infra)" "${ROOT_DIR}" \
    trivy config infra --exit-code 1 --severity HIGH,CRITICAL
  run_step "FS Scan (trivy fs)" "${ROOT_DIR}" \
    trivy fs --scanners vuln,misconfig,secret \
      --skip-dirs .venv \
      --skip-dirs infra/oci/terraform/.terraform \
      --exit-code 1 --severity HIGH,CRITICAL .
else
  record_skip "Trivy Config & FS Scan" "trivy not installed"
fi

echo ""
echo "========================================================================"
echo "SECURITY AUDIT SUMMARY"
echo "========================================================================"
for line in "${SUMMARY_LINES[@]}"; do
  echo "$line"
done
echo "------------------------------------------------------------------------"
echo "PASS: ${PASS_COUNT} | FAIL: ${FAIL_COUNT} | SKIP: ${SKIP_COUNT}"
echo "========================================================================"

if [[ "$FAIL_COUNT" -gt 0 ]]; then
  exit 1
fi
exit 0
