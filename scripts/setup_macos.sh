#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="/opt/homebrew/bin/python3.12"
VENV_DIR="${PROJECT_DIR}/.venv"

echo "==> M4 Crypto Miner macOS Setup"
echo "    Project directory: ${PROJECT_DIR}"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "ERROR: This setup script is intended for macOS (Apple Silicon)." >&2
  exit 1
fi

if ! command -v brew >/dev/null 2>&1; then
  echo "ERROR: Homebrew is required. Install from https://brew.sh first." >&2
  exit 1
fi

if [[ ! -x "${PYTHON_BIN}" ]]; then
  echo "INFO: ${PYTHON_BIN} not found; installing python@3.12 via Homebrew..."
  brew install python@3.12
fi

echo "==> Installing xmrig and macmon via Homebrew..."
brew list xmrig >/dev/null 2>&1 || brew install xmrig
brew list macmon >/dev/null 2>&1 || brew install macmon

echo "==> Creating virtual environment at ${VENV_DIR}..."
if [[ ! -d "${VENV_DIR}" ]]; then
  "${PYTHON_BIN}" -m venv "${VENV_DIR}"
fi

"${VENV_DIR}/bin/python" -m pip install --upgrade pip wheel setuptools
"${VENV_DIR}/bin/pip" install -e "${PROJECT_DIR}[dev]"

mkdir -p "${PROJECT_DIR}/config" "${PROJECT_DIR}/data" "${PROJECT_DIR}/logs"
chmod 700 "${PROJECT_DIR}/data" "${PROJECT_DIR}/logs"

if [[ ! -f "${PROJECT_DIR}/.env" && -f "${PROJECT_DIR}/.env.example" ]]; then
  cp "${PROJECT_DIR}/.env.example" "${PROJECT_DIR}/.env"
  chmod 600 "${PROJECT_DIR}/.env"
  echo "INFO: Created ${PROJECT_DIR}/.env (chmod 600). Populate secrets or use 'm4miner keychain-set'."
fi

if [[ ! -f "${PROJECT_DIR}/config/settings.yaml" && -f "${PROJECT_DIR}/config/settings.example.yaml" ]]; then
  cp "${PROJECT_DIR}/config/settings.example.yaml" "${PROJECT_DIR}/config/settings.yaml"
  chmod 600 "${PROJECT_DIR}/config/settings.yaml"
  echo "INFO: Created ${PROJECT_DIR}/config/settings.yaml (chmod 600). Update your pool address before running."
fi

echo "==> Setup complete!"
echo "    Activate venv: source ${VENV_DIR}/bin/activate"
echo "    Validate config: ${VENV_DIR}/bin/m4miner validate-exchange --help"
