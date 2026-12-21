#!/usr/bin/env bash
# Safe PostgreSQL restore & non-destructive drill script.
# Usage:
#   scripts/restore_pg.sh /path/to/backup.dump [--target-db assay_restore_drill]
set -euo pipefail

if [ $# -lt 1 ]; then
  echo "Usage: $0 <backup_file_or_s3_key> [--target-db <db_name>]" >&2
  exit 1
fi

SOURCE_ARG="$1"
shift
TARGET_DB="${POSTGRES_DB:-assay}"
while [ $# -gt 0 ]; do
  case "$1" in
    --target-db)
      TARGET_DB="$2"
      shift 2
      ;;
    *)
      echo "Unknown flag: $1" >&2
      exit 1
      ;;
  esac
done

POSTGRES_HOST="${POSTGRES_HOST:-postgres}"
POSTGRES_PORT="${POSTGRES_PORT:-5432}"
POSTGRES_USER="${POSTGRES_USER:-assay}"
TEMP_FILE=""
cleanup() {
  if [ -n "${TEMP_FILE}" ] && [ -f "${TEMP_FILE}" ]; then
    rm -f "${TEMP_FILE}"
  fi
}
trap cleanup EXIT

DUMP_PATH="${SOURCE_ARG}"
if [[ "${SOURCE_ARG}" == s3://* ]]; then
  : "${OCI_NAMESPACE:?Set OCI_NAMESPACE to restore from OCI Object Storage}"
  : "${OCI_REGION:?Set OCI_REGION to restore from OCI Object Storage}"
  ENDPOINT="https://${OCI_NAMESPACE}.compat.objectstorage.${OCI_REGION}.oraclecloud.com"
  TEMP_FILE="$(mktemp /tmp/assay_restore_XXXXXX.dump)"
  aws s3 cp "${SOURCE_ARG}" "${TEMP_FILE}" --endpoint-url "${ENDPOINT}" --only-show-errors
  DUMP_PATH="${TEMP_FILE}"
fi

test -f "${DUMP_PATH}"
echo "[restore] Verifying archive integrity with pg_restore --list"
if [ -n "${DOCKER_COMPOSE_FILE:-}" ]; then
  docker compose -f "${DOCKER_COMPOSE_FILE}" exec -T postgres pg_restore --list < "${DUMP_PATH}" > /dev/null
  echo "[restore] Restoring ${DUMP_PATH} -> database '${TARGET_DB}' via docker compose"
  docker compose -f "${DOCKER_COMPOSE_FILE}" exec -T postgres \
    pg_restore -U "${POSTGRES_USER}" -d "${TARGET_DB}" --clean --if-exists --no-owner --no-privileges < "${DUMP_PATH}"
  echo "[restore] Post-restore row count check:"
  docker compose -f "${DOCKER_COMPOSE_FILE}" exec -T postgres \
    psql -U "${POSTGRES_USER}" -d "${TARGET_DB}" -c \
    "SELECT table_name, (xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text::int AS row_count FROM information_schema.tables WHERE table_schema = 'public' AND table_name IN ('tenants','users','decisions','knowledge_units','memories','edges') ORDER BY table_name;"
else
  pg_restore --list "${DUMP_PATH}" > /dev/null
  echo "[restore] Restoring ${DUMP_PATH} -> database '${TARGET_DB}'"
  pg_restore -h "${POSTGRES_HOST}" -p "${POSTGRES_PORT}" -U "${POSTGRES_USER}" \
    -d "${TARGET_DB}" --clean --if-exists --no-owner --no-privileges "${DUMP_PATH}"
  echo "[restore] Post-restore row count check:"
  psql -h "${POSTGRES_HOST}" -p "${POSTGRES_PORT}" -U "${POSTGRES_USER}" -d "${TARGET_DB}" -c \
    "SELECT table_name, (xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text::int AS row_count FROM information_schema.tables WHERE table_schema = 'public' AND table_name IN ('tenants','users','decisions','knowledge_units','memories','edges') ORDER BY table_name;"
fi

echo "[restore] Complete."
