#!/usr/bin/env bash
# Stage runtime into ~/Library/Application Support/m4miner (avoids macOS external-volume TCC
# blocking launchd) and install the LaunchAgent for the current macOS user.
# Usage: ./scripts/install_launchd.sh [--render-only]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
TEMPLATE_PLIST="${PROJECT_DIR}/launchd/com.m4miner.orchestrator.plist"
LAUNCH_AGENTS_DIR="${HOME}/Library/LaunchAgents"
TARGET_PLIST="${LAUNCH_AGENTS_DIR}/com.m4miner.orchestrator.plist"
RUNTIME_DIR="${HOME}/Library/Application Support/m4miner"
LOG_DIR="${HOME}/Library/Logs/m4miner"
LABEL="com.m4miner.orchestrator"
RENDER_ONLY=false

if [[ "${1:-}" == "--render-only" ]]; then
  RENDER_ONLY=true
fi

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "ERROR: launchd installation is only supported on macOS." >&2
  exit 1
fi

if [[ ! -f "${TEMPLATE_PLIST}" ]]; then
  echo "ERROR: Template plist not found at ${TEMPLATE_PLIST}" >&2
  exit 1
fi

plutil -lint "${TEMPLATE_PLIST}" >/dev/null

mkdir -p "${LAUNCH_AGENTS_DIR}" "${RUNTIME_DIR}/config" "${RUNTIME_DIR}/data" "${LOG_DIR}"
chmod 700 "${RUNTIME_DIR}" "${RUNTIME_DIR}/config" "${RUNTIME_DIR}/data" "${LOG_DIR}"

if [[ "${RENDER_ONLY}" != "true" ]]; then
  if [[ ! -f "${PROJECT_DIR}/config/settings.yaml" ]]; then
    echo "ERROR: ${PROJECT_DIR}/config/settings.yaml not found. Copy config/settings.example.yaml first." >&2
    exit 1
  fi

  PY_BIN="/opt/homebrew/bin/python3.12"
  if [[ ! -x "${PY_BIN}" ]]; then
    PY_BIN="$(command -v python3.12 || command -v python3)"
  fi

  if [[ ! -x "${RUNTIME_DIR}/.venv/bin/python3.12" ]]; then
    "${PY_BIN}" -m venv "${RUNTIME_DIR}/.venv"
  fi

  "${RUNTIME_DIR}/.venv/bin/pip" install --quiet --upgrade "${PROJECT_DIR}"
  cp "${PROJECT_DIR}/config/settings.yaml" "${RUNTIME_DIR}/config/settings.yaml"
  chmod 600 "${RUNTIME_DIR}/config/settings.yaml"

  if [[ -f "${PROJECT_DIR}/.env" ]]; then
    cp "${PROJECT_DIR}/.env" "${RUNTIME_DIR}/.env"
    chmod 600 "${RUNTIME_DIR}/.env"
  fi
fi

# Escape '\', '&', and '|' for safe sed replacement
escape_sed() {
  local s="$1"
  s="${s//\\/\\\\}"
  s="${s//|/\\|}"
  s="${s//&/\\&}"
  printf '%s' "$s"
}

esc_runtime="$(escape_sed "${RUNTIME_DIR}")"
esc_log="$(escape_sed "${LOG_DIR}")"
esc_home="$(escape_sed "${HOME}")"

sed \
  -e "s|__RUNTIME_DIR__|${esc_runtime}|g" \
  -e "s|__LOG_DIR__|${esc_log}|g" \
  -e "s|__HOME_DIR__|${esc_home}|g" \
  "${TEMPLATE_PLIST}" > "${TARGET_PLIST}"

chmod 644 "${TARGET_PLIST}"
plutil -lint "${TARGET_PLIST}"

if [[ "${RENDER_ONLY}" == "true" ]]; then
  echo "Rendered and validated ${TARGET_PLIST} (--render-only)."
  exit 0
fi

GUI_DOMAIN="gui/$(id -u)"
launchctl bootout "${GUI_DOMAIN}/${LABEL}" >/dev/null 2>&1 || true
launchctl bootstrap "${GUI_DOMAIN}" "${TARGET_PLIST}"
launchctl enable "${GUI_DOMAIN}/${LABEL}" >/dev/null 2>&1 || true

echo "Installed and bootstrapped ${LABEL} -> ${TARGET_PLIST}"
echo "Runtime staged at: ${RUNTIME_DIR}"
echo "Logs: ${LOG_DIR}/orchestrator.{stdout,stderr}.log"
echo "Inspect status: launchctl print ${GUI_DOMAIN}/${LABEL}"
