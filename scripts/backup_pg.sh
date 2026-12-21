#!/usr/bin/env bash
# Daily compressed PostgreSQL backup with integrity verification, retention pruning,
# and optional off-host upload to OCI Object Storage (Always Free 20 GB S3-compat bucket).
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/opt/assay/backups}"
BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
POSTGRES_HOST="${POSTGRES_HOST:-postgres}"
POSTGRES_PORT="${POSTGRES_PORT:-5432}"
POSTGRES_DB="${POSTGRES_DB:-assay}"
POSTGRES_USER="${POSTGRES_USER:-assay}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_FILE="${BACKUP_DIR}/assay_${POSTGRES_DB}_${TIMESTAMP}.dump"
TMP_FILE="${BACKUP_FILE}.tmp"
trap 'rm -f "${TMP_FILE}"' EXIT

mkdir -p "${BACKUP_DIR}"
umask 077

echo "[backup] Starting pg_dump -> ${BACKUP_FILE}"
if [ -n "${DOCKER_COMPOSE_FILE:-}" ]; then
  docker compose -f "${DOCKER_COMPOSE_FILE}" exec -T postgres \
    pg_dump -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" -Fc -Z 6 > "${TMP_FILE}"
else
  pg_dump -h "${POSTGRES_HOST}" -p "${POSTGRES_PORT}" -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" \
    -Fc -Z 6 > "${TMP_FILE}"
fi

echo "[backup] Verifying dump archive integrity with pg_restore --list"
if [ -n "${DOCKER_COMPOSE_FILE:-}" ]; then
  docker compose -f "${DOCKER_COMPOSE_FILE}" exec -T postgres pg_restore --list < "${TMP_FILE}" > /dev/null
else
  pg_restore --list "${TMP_FILE}" > /dev/null
fi
mv "${TMP_FILE}" "${BACKUP_FILE}"

if [ -n "${OCI_NAMESPACE:-}" ] && [ -n "${OCI_REGION:-}" ] && [ -n "${OCI_BACKUP_BUCKET:-}" ]; then
  ENDPOINT="https://${OCI_NAMESPACE}.compat.objectstorage.${OCI_REGION}.oraclecloud.com"
  OBJECT_KEY="postgres/$(basename "${BACKUP_FILE}")"
  echo "[backup] Uploading to OCI Object Storage s3://${OCI_BACKUP_BUCKET}/${OBJECT_KEY}"
  aws s3 cp "${BACKUP_FILE}" "s3://${OCI_BACKUP_BUCKET}/${OBJECT_KEY}" \
    --endpoint-url "${ENDPOINT}" --only-show-errors
fi

echo "[backup] Pruning local dumps older than ${BACKUP_RETENTION_DAYS} days"
find "${BACKUP_DIR}" -name "assay_${POSTGRES_DB}_*.dump" -type f -mtime +"${BACKUP_RETENTION_DAYS}" -delete

echo "[backup] Complete: ${BACKUP_FILE} ($(du -h "${BACKUP_FILE}" | cut -f1))"
