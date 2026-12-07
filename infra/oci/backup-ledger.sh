#!/usr/bin/env bash
# Encrypted SQLite audit ledger backup to private OCI Object Storage bucket.
# Requires:
#   - BACKUP_ENCRYPTION_KEY (env var, >= 16 chars; never passed as CLI arg)
#   - OCI CLI configured (`oci` binary, profile/auth)
# Usage:
#   BACKUP_ENCRYPTION_KEY="..." ./infra/oci/backup-ledger.sh [db_path]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"

DB_PATH="${1:-${PROJECT_DIR}/data/m4miner.db}"
BUCKET_NAME="${OCI_BACKUP_BUCKET:-m4-crypto-miner-backups}"
OCI_PROFILE="${OCI_CLI_PROFILE:-compara-food}"
OCI_AUTH="${OCI_AUTH_TYPE:-security_token}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-30}"

if [[ ! -f "${DB_PATH}" ]]; then
  echo "ERROR: SQLite ledger database not found at ${DB_PATH}" >&2
  exit 1
fi

if [[ -z "${BACKUP_ENCRYPTION_KEY:-}" || ${#BACKUP_ENCRYPTION_KEY} -lt 16 ]]; then
  echo "ERROR: BACKUP_ENCRYPTION_KEY must be set (>= 16 characters)." >&2
  exit 1
fi

if ! command -v openssl >/dev/null 2>&1; then
  echo "ERROR: openssl is required for AES-256-CBC-PBKDF2 encryption." >&2
  exit 1
fi

if ! command -v oci >/dev/null 2>&1; then
  echo "ERROR: OCI CLI ('oci') is required to upload to Object Storage." >&2
  exit 1
fi

WORK_DIR="$(mktemp -d)"
chmod 700 "${WORK_DIR}"
cleanup() {
  rm -rf "${WORK_DIR}"
}
trap cleanup EXIT

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
SNAP_FILE="${WORK_DIR}/m4miner-${STAMP}.db"
ENC_FILE="${WORK_DIR}/m4miner-${STAMP}.db.gz.enc"
OBJECT_NAME="ledger/m4miner-${STAMP}.db.gz.enc"

# Consistent online SQLite backup (safe with WAL mode)
if command -v sqlite3 >/dev/null 2>&1; then
  sqlite3 "${DB_PATH}" ".backup '${SNAP_FILE}'"
else
  python3 -c '
import sqlite3, sys
src = sqlite3.connect(sys.argv[1])
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
src.close()
dst.close()
' "${DB_PATH}" "${SNAP_FILE}"
fi

gzip -c "${SNAP_FILE}" | openssl enc -aes-256-cbc -pbkdf2 -iter 100000 -salt \
  -pass env:BACKUP_ENCRYPTION_KEY -out "${ENC_FILE}"
chmod 600 "${ENC_FILE}"

echo "==> Uploading encrypted ledger backup to oci://${BUCKET_NAME}/${OBJECT_NAME}..."
oci os object put \
  --profile "${OCI_PROFILE}" \
  --auth "${OCI_AUTH}" \
  --bucket-name "${BUCKET_NAME}" \
  --name "${OBJECT_NAME}" \
  --file "${ENC_FILE}" \
  --force

echo "==> Encrypted backup uploaded successfully (${OBJECT_NAME})."
echo "    Note: Bucket lifecycle policy expires previous versions after ${RETENTION_DAYS} days."
