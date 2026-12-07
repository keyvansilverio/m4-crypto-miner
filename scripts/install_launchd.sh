#!/usr/bin/env bash
# Render and install the m4-crypto-miner LaunchAgent for the current macOS user.
# Usage: ./scripts/install_launchd.sh [--render-only]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
TEMPLATE_PLIST="${PROJECT_DIR}/launchd/com.m4miner.orchestrator.plist"
LAUNCH_AGENTS_DIR="${HOME}/Library/LaunchAgents"
TARGET_PLIST="${LAUNCH_AGENTS_DIR}/com.m4miner.orchestrator.plist"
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

mkdir -p "${LAUNCH_AGENTS_DIR}" "${PROJECT_DIR}/logs" "${PROJECT_DIR}/data"
chmod 700 "${PROJECT_DIR}/logs" "${PROJECT_DIR}/data"

# Escape '&' and '|' for safe sed replacement
esc_project="${PROJECT_DIR//\\/\\\\}"
esc_project="${esc_project//|/\\|}"
esc_project="${esc_project//&/\\&}"

esc_home="${HOME//\\/\\\\}"
esc_home="${esc_home//|/\\|}"
esc_home="${esc_home//&/\\&}"

sed \
  -e "s|__PROJECT_DIR__|${esc_project}|g" \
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
echo "Inspect status: launchctl print ${GUI_DOMAIN}/${LABEL}"
