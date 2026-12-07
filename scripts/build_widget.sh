#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WIDGET_DIR="${ROOT_DIR}/macos-widget"
APP_DIR="${WIDGET_DIR}/build/M4MinerWidget.app"

echo "==> Validating Info.plist..."
plutil -lint "${WIDGET_DIR}/Info.plist"

echo "==> Building M4MinerWidget (release, Apple Silicon ARM64)..."
swift build --package-path "${WIDGET_DIR}" -c release

BIN_PATH="$(swift build --package-path "${WIDGET_DIR}" -c release --show-bin-path)/M4MinerWidget"
if [[ ! -x "${BIN_PATH}" ]]; then
  echo "[ERROR] Compiled binary not found at ${BIN_PATH}" >&2
  exit 1
fi

echo "==> Packaging ${APP_DIR}..."
rm -rf "${APP_DIR}"
mkdir -p "${APP_DIR}/Contents/MacOS" "${APP_DIR}/Contents/Resources"
cp "${BIN_PATH}" "${APP_DIR}/Contents/MacOS/M4MinerWidget"
cp "${WIDGET_DIR}/Info.plist" "${APP_DIR}/Contents/Info.plist"
chmod +x "${APP_DIR}/Contents/MacOS/M4MinerWidget"

if command -v codesign >/dev/null 2>&1; then
  codesign --force --deep --sign - "${APP_DIR}"
fi

echo "==> Built: ${APP_DIR}"
echo "Launch with: open \"${APP_DIR}\""
