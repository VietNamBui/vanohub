#!/usr/bin/env bash
set -euo pipefail

# PostgreSQL custom-format backup for VanoHub (compatible with docker-compose.prod.yml or local PG).
#
# Usage:
#   BACKUP_DIR=/var/backups/vanohub RETENTION_DAYS=14 ./scripts/backup_pg.sh
#
# Restore example:
#   pg_restore --clean --if-exists --no-owner -h "$POSTGRES_HOST" -U "$POSTGRES_USER" -d "$POSTGRES_DB" <file.dump>

load_pg_env() {
  local env_file="$1"
  local line key val
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%$'\r'}"
    line="${line#"${line%%[![:space:]]*}"}"
    [ -z "$line" ] && continue
    [[ "$line" == \#* ]] && continue
    [[ "$line" == *=* ]] || continue
    key="${line%%=*}"
    val="${line#*=}"
    key="${key%"${key##*[![:space:]]}"}"
    if [[ "$key" == export[[:space:]]* ]]; then
      key="${key#export}"
      key="${key#"${key%%[![:space:]]*}"}"
    fi
    case "$key" in
      POSTGRES_DB|POSTGRES_USER|POSTGRES_PASSWORD|POSTGRES_HOST|POSTGRES_PORT)
        if [[ "$val" =~ ^\"(.*)\"$ ]]; then
          val="${BASH_REMATCH[1]}"
        elif [[ "$val" =~ ^\'(.*)\'$ ]]; then
          val="${BASH_REMATCH[1]}"
        fi
        printf -v "$key" '%s' "$val"
        ;;
    esac
  done < "$env_file"
}

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${ENV_FILE:-${ROOT_DIR}/backend/.env}"
if [ -f "$ENV_FILE" ]; then
  load_pg_env "$ENV_FILE"
fi

: "${POSTGRES_DB:?POSTGRES_DB must be set}"
: "${POSTGRES_USER:?POSTGRES_USER must be set}"
: "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD must be set}"

BACKUP_DIR="${BACKUP_DIR:-${ROOT_DIR}/backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="${BACKUP_DIR}/${POSTGRES_DB}_${TIMESTAMP}.dump"
TMP_FILE="${OUT_FILE}.tmp"

mkdir -p "$BACKUP_DIR"
umask 077

trap 'rm -f "$TMP_FILE"' EXIT

if [ "${USE_DOCKER_COMPOSE:-false}" = "true" ]; then
  COMPOSE_FILE="${COMPOSE_FILE:-${ROOT_DIR}/docker-compose.prod.yml}"
  docker compose -f "$COMPOSE_FILE" exec -T -e PGPASSWORD="$POSTGRES_PASSWORD" db \
    pg_dump -Fc -U "$POSTGRES_USER" "$POSTGRES_DB" > "$TMP_FILE"
  docker compose -f "$COMPOSE_FILE" exec -T db \
    pg_restore --list < "$TMP_FILE" >/dev/null
else
  PGPASSWORD="$POSTGRES_PASSWORD" pg_dump \
    -Fc \
    -h "${POSTGRES_HOST:-localhost}" \
    -p "${POSTGRES_PORT:-5432}" \
    -U "$POSTGRES_USER" \
    "$POSTGRES_DB" > "$TMP_FILE"
  pg_restore --list "$TMP_FILE" >/dev/null
fi

mv "$TMP_FILE" "$OUT_FILE"
echo "Backup written: ${OUT_FILE}"

if [ "$RETENTION_DAYS" -gt 0 ] 2>/dev/null; then
  find "$BACKUP_DIR" -maxdepth 1 -type f -name "${POSTGRES_DB}_*.dump" -mtime "+${RETENTION_DAYS}" -delete
fi
