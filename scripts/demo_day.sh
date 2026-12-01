#!/usr/bin/env bash
set -euo pipefail

# Demo-day lifecycle script for VanoHub (single-machine localhost stack + live CVAT).
# Reuses docker-compose.yml, deploy/worker_loop.sh, and scripts/backup_pg.sh.

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FILE="${ROOT_DIR}/docker-compose.yml"
BACKEND_ENV="${ROOT_DIR}/backend/.env"
FRONTEND_ENV="${ROOT_DIR}/frontend/.env"
STATE_DIR="${VANOHUB_DEMO_STATE_DIR:-/tmp/vanohub-demo}"
BACKUP_DIR="${BACKUP_DIR:-${ROOT_DIR}/backups}"

BACKEND_HOST="${VANOHUB_BACKEND_HOST:-127.0.0.1}"
BACKEND_PORT="${VANOHUB_BACKEND_PORT:-8000}"
FRONTEND_HOST="${VANOHUB_FRONTEND_HOST:-127.0.0.1}"
FRONTEND_PORT="${VANOHUB_FRONTEND_PORT:-5173}"

POSTGRES_DB="vanohub"
POSTGRES_USER="vanohub"
POSTGRES_PASSWORD=""
CVAT_URL="http://localhost:8080"
CVAT_PUBLIC_URL="http://localhost:8080"

info() { printf '[demo] %s\n' "$*"; }
warn() { printf '[demo][warn] %s\n' "$*" >&2; }
die() { printf '[demo][error] %s\n' "$*" >&2; exit 1; }

load_env_file() {
  local env_file="$1"
  local line key val
  [ -f "$env_file" ] || return 0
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
      POSTGRES_DB|POSTGRES_USER|POSTGRES_PASSWORD|CVAT_URL|CVAT_PUBLIC_URL)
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

load_env_file "$BACKEND_ENV"

pid_file() { printf '%s/%s.pid' "$STATE_DIR" "$1"; }
log_file() { printf '%s/%s.log' "$STATE_DIR" "$1"; }

read_pid() {
  local pf
  pf="$(pid_file "$1")"
  [ -f "$pf" ] || return 1
  local pid
  pid="$(cat "$pf" 2>/dev/null || true)"
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1
  printf '%s' "$pid"
}

is_pid_running() {
  local pid="$1"
  kill -0 "$pid" 2>/dev/null
}

service_running() {
  local pid
  pid="$(read_pid "$1")" || return 1
  is_pid_running "$pid"
}

port_in_use() {
  local port="$1"
  if command -v ss >/dev/null 2>&1; then
    ss -ltnH "sport = :${port}" 2>/dev/null | grep -q .
    return $?
  fi
  lsof -iTCP:"${port}" -sTCP:LISTEN -t >/dev/null 2>&1
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "Missing required command: $1"
}

preflight_checks() {
  require_cmd docker
  require_cmd uv
  require_cmd npm
  require_cmd curl
  require_cmd setsid
  [ -f "$BACKEND_ENV" ] || die "Missing ${BACKEND_ENV} (copy backend/.env.example)."
  [ -f "$FRONTEND_ENV" ] || die "Missing ${FRONTEND_ENV} (copy frontend/.env.example)."
  [ -d "${ROOT_DIR}/.venv" ] || die "Missing .venv (run: uv sync --group dev)."
  [ -d "${ROOT_DIR}/frontend/node_modules" ] || die "Missing frontend/node_modules (run: cd frontend && npm ci)."
  [ -n "$POSTGRES_PASSWORD" ] || die "POSTGRES_PASSWORD must be set in ${BACKEND_ENV}."
}

ensure_db_healthy() {
  info "Ensuring PostgreSQL 17 (db) is running..."
  docker compose -f "$COMPOSE_FILE" up -d db >/dev/null
  local attempt
  for ((attempt = 1; attempt <= 30; attempt++)); do
    if docker compose -f "$COMPOSE_FILE" exec -T db pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  die "PostgreSQL container did not become healthy within 30s."
}

check_cvat() {
  local cvat_base="${CVAT_URL%/}"
  info "Checking CVAT at ${cvat_base}..."
  if ! curl -fsS --max-time 5 -o /dev/null "${cvat_base}/api/server/about"; then
    die "CVAT is unreachable at ${cvat_base}. Start CVAT (cvat-base + cvat-issue-logger-plugin) first, or pass --skip-cvat-check."
  fi
  if ! (cd "$ROOT_DIR" && uv run --no-sync python backend/manage.py shell -c \
    "from cvat_integration.client import CvatClient; c = CvatClient(); c.about(); c.get_self()" >/dev/null 2>&1); then
    die "CVAT API reachable, but CvatClient authentication failed. Check CVAT_USERNAME/CVAT_PASSWORD/CVAT_ACCESS_TOKEN in backend/.env."
  fi
}

start_bg_service() {
  local name="$1"
  local workdir="$2"
  shift 2
  mkdir -p "$STATE_DIR"
  local pf lf
  pf="$(pid_file "$name")"
  lf="$(log_file "$name")"
  : > "$lf"
  (
    cd "$workdir"
    exec setsid "$@" </dev/null >>"$lf" 2>&1
  ) &
  local pid=$!
  printf '%s\n' "$pid" > "$pf"
}

stop_bg_service() {
  local name="$1"
  local pf pid i
  pf="$(pid_file "$name")"
  if ! pid="$(read_pid "$name")"; then
    rm -f "$pf"
    return 0
  fi
  if ! is_pid_running "$pid"; then
    rm -f "$pf"
    return 0
  fi
  info "Stopping ${name} (pid ${pid})..."
  kill -TERM -- "-${pid}" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
  for ((i = 1; i <= 16; i++)); do
    if ! is_pid_running "$pid"; then
      rm -f "$pf"
      return 0
    fi
    sleep 0.5
  done
  warn "Force killing ${name} (pid ${pid})..."
  kill -KILL -- "-${pid}" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
  rm -f "$pf"
}

wait_http() {
  local name="$1"
  local url="$2"
  local timeout="${3:-30}"
  local lf i
  lf="$(log_file "$name")"
  for ((i = 1; i <= timeout; i++)); do
    if ! service_running "$name"; then
      warn "${name} exited unexpectedly. Last log lines:"
      tail -n 30 "$lf" >&2 || true
      return 1
    fi
    if curl -fs --max-time 2 -o /dev/null "$url"; then
      return 0
    fi
    sleep 1
  done
  warn "Timed out waiting for ${name} at ${url}. Last log lines:"
  tail -n 30 "$lf" >&2 || true
  return 1
}

print_demo_summary() {
  printf '\n=== VanoHub Demo Day Ready ===\n'
  printf '  Frontend : http://%s:%s\n' "$FRONTEND_HOST" "$FRONTEND_PORT"
  printf '  Backend  : http://%s:%s/api/\n' "$BACKEND_HOST" "$BACKEND_PORT"
  printf '  Admin    : http://%s:%s/admin/\n' "$BACKEND_HOST" "$BACKEND_PORT"
  printf '  CVAT UI  : %s\n' "${CVAT_PUBLIC_URL:-$CVAT_URL}"
  printf '  Logs     : %s/*.log\n' "$STATE_DIR"
  printf '\nProjects & Accounts:\n'
  docker compose -f "$COMPOSE_FILE" exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc \
    "SELECT '  Org #' || id || ': ' || name || COALESCE(' (cvat=' || cvat_org_slug || ')', ' (offline)') FROM projects_project ORDER BY id;" 2>/dev/null || true
  docker compose -f "$COMPOSE_FILE" exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc \
    "SELECT '  User: ' || u.username || ' [' || COALESCE(string_agg(r.role, ', ' ORDER BY r.role), 'no-role') || ']' FROM accounts_user u LEFT JOIN accounts_roleassignment r ON r.user_id = u.id GROUP BY u.id, u.username ORDER BY u.username;" 2>/dev/null || true
  printf '\n'
}

cmd_start() {
  local with_worker=1
  local skip_cvat=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --no-worker) with_worker=0 ;;
      --skip-cvat-check) skip_cvat=1 ;;
      *) die "Unknown start option: $1" ;;
    esac
    shift
  done

  preflight_checks
  ensure_db_healthy

  info "Running Django migrate & system check..."
  (cd "$ROOT_DIR" && uv run --no-sync python backend/manage.py migrate --noinput >/dev/null)
  (cd "$ROOT_DIR" && uv run --no-sync python backend/manage.py check >/dev/null)

  if [ "$skip_cvat" -eq 0 ]; then
    check_cvat
  else
    warn "Skipping CVAT connectivity check (--skip-cvat-check)."
  fi

  local started_services=()
  cleanup_on_fail() {
    local svc
    for svc in "${started_services[@]}"; do
      stop_bg_service "$svc"
    done
  }

  if service_running backend; then
    info "Backend already running (pid $(read_pid backend))."
  else
    port_in_use "$BACKEND_PORT" && die "Port ${BACKEND_PORT} is already in use by another process."
    info "Starting Django backend on ${BACKEND_HOST}:${BACKEND_PORT}..."
    start_bg_service backend "$ROOT_DIR" \
      uv run --no-sync python backend/manage.py runserver "${BACKEND_HOST}:${BACKEND_PORT}" --noreload
    started_services+=(backend)
  fi

  if service_running frontend; then
    info "Frontend already running (pid $(read_pid frontend))."
  else
    port_in_use "$FRONTEND_PORT" && { cleanup_on_fail; die "Port ${FRONTEND_PORT} is already in use by another process."; }
    info "Building frontend production bundle..."
    local build_log
    if ! build_log="$(cd "${ROOT_DIR}/frontend" && npm run build 2>&1)"; then
      printf '%s\n' "$build_log" >&2
      cleanup_on_fail
      die "Frontend production build failed."
    fi
    info "Starting Vite preview on ${FRONTEND_HOST}:${FRONTEND_PORT}..."
    start_bg_service frontend "${ROOT_DIR}/frontend" \
      npm run preview -- --host "$FRONTEND_HOST" --port "$FRONTEND_PORT" --strictPort
    started_services+=(frontend)
  fi

  if [ "$with_worker" -eq 1 ]; then
    if service_running worker; then
      info "CVAT worker already running (pid $(read_pid worker))."
    else
      info "Starting CVAT outbox/sync worker loop..."
      start_bg_service worker "$ROOT_DIR" \
        env \
        PATH="${ROOT_DIR}/.venv/bin:${PATH}" \
        OUTBOX_INTERVAL_SECONDS="${OUTBOX_INTERVAL_SECONDS:-5}" \
        CVAT_SYNC_INTERVAL_SECONDS="${CVAT_SYNC_INTERVAL_SECONDS:-60}" \
        "${ROOT_DIR}/deploy/worker_loop.sh"
      started_services+=(worker)
    fi
  fi

  if ! wait_http backend "http://${BACKEND_HOST}:${BACKEND_PORT}/api/health/" 30; then
    cleanup_on_fail
    die "Backend failed health check."
  fi
  if ! wait_http frontend "http://${FRONTEND_HOST}:${FRONTEND_PORT}/login" 30; then
    cleanup_on_fail
    die "Frontend failed health check."
  fi

  print_demo_summary
}

cmd_stop() {
  local with_db=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --with-db) with_db=1 ;;
      *) die "Unknown stop option: $1" ;;
    esac
    shift
  done

  stop_bg_service worker
  stop_bg_service frontend
  stop_bg_service backend

  if [ "$with_db" -eq 1 ]; then
    info "Stopping PostgreSQL container (db)..."
    docker compose -f "$COMPOSE_FILE" stop db >/dev/null
  fi
  info "Stopped."
}

cmd_status() {
  printf '=== VanoHub Demo Status ===\n'
  if docker compose -f "$COMPOSE_FILE" exec -T db pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1; then
    printf '  db       : UP (healthy on :5432)\n'
  else
    printf '  db       : DOWN\n'
  fi

  if curl -fsS --max-time 3 -o /dev/null "${CVAT_URL%/}/api/server/about"; then
    printf '  cvat     : UP (%s)\n' "$CVAT_URL"
  else
    printf '  cvat     : DOWN (%s)\n' "$CVAT_URL"
  fi

  local svc
  for svc in backend frontend worker; do
    if service_running "$svc"; then
      printf '  %-8s : UP (pid %s)\n' "$svc" "$(read_pid "$svc")"
    else
      printf '  %-8s : DOWN\n' "$svc"
    fi
  done

  if docker compose -f "$COMPOSE_FILE" exec -T db pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1; then
    local outbox_stats
    outbox_stats="$(docker compose -f "$COMPOSE_FILE" exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc \
      "SELECT 'pending=' || count(*) FILTER (WHERE status='pending') || ', dead=' || count(*) FILTER (WHERE status='dead') FROM cvat_integration_cvatassigneeoutbox;" 2>/dev/null || echo "unavailable")"
    printf '  outbox   : %s\n' "$outbox_stats"
  fi

  if [ -d "$BACKUP_DIR" ]; then
    printf '  backups  :\n'
    local found_dumps=0 dump_path
    while IFS= read -r dump_path; do
      found_dumps=1
      printf '    %s (%s)\n' "$dump_path" "$(du -h "$dump_path" | cut -f1)"
    done < <(find "$BACKUP_DIR" -maxdepth 1 -type f -name '*.dump' | sort -r)
    [ "$found_dumps" -eq 1 ] || printf '    (none)\n'
  fi
}

cmd_logs() {
  local target="all"
  local follow=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      -f|--follow) follow=1 ;;
      backend|frontend|worker|all) target="$1" ;;
      *) die "Unknown logs argument: $1" ;;
    esac
    shift
  done

  local files=()
  if [ "$target" = "all" ]; then
    local svc
    for svc in backend frontend worker; do
      [ -f "$(log_file "$svc")" ] && files+=("$(log_file "$svc")")
    done
  else
    [ -f "$(log_file "$target")" ] || die "Log file not found for ${target}: $(log_file "$target")"
    files+=("$(log_file "$target")")
  fi

  [ "${#files[@]}" -gt 0 ] || die "No log files found in ${STATE_DIR}."
  if [ "$follow" -eq 1 ]; then
    tail -n 50 -f "${files[@]}"
  else
    tail -n 50 "${files[@]}"
  fi
}

cmd_snapshot() {
  local label="${1:-}"
  if [ -n "$label" ] && ! [[ "$label" =~ ^[A-Za-z0-9._-]+$ ]]; then
    die "Invalid snapshot label '${label}'. Use only letters, digits, '.', '_', '-'."
  fi

  preflight_checks
  ensure_db_healthy

  info "Creating PostgreSQL snapshot via scripts/backup_pg.sh..."
  local out_line dump_path
  out_line="$(USE_DOCKER_COMPOSE=true COMPOSE_FILE="$COMPOSE_FILE" BACKUP_DIR="$BACKUP_DIR" RETENTION_DAYS=0 "${ROOT_DIR}/scripts/backup_pg.sh")"
  printf '%s\n' "$out_line"
  dump_path="${out_line#Backup written: }"

  if [ -n "$label" ] && [ -f "$dump_path" ]; then
    local labeled_path="${BACKUP_DIR}/${POSTGRES_DB}_${label}.dump"
    cp -f "$dump_path" "$labeled_path"
    chmod 600 "$labeled_path"
    docker compose -f "$COMPOSE_FILE" exec -T db pg_restore --list < "$labeled_path" >/dev/null
    info "Labeled snapshot ready: ${labeled_path}"
  fi
}

latest_dump() {
  find "$BACKUP_DIR" -maxdepth 1 -type f -name '*.dump' -printf '%T@\t%p\n' 2>/dev/null \
    | sort -rn \
    | head -n 1 \
    | cut -f2-
}

cmd_restore() {
  local dump_file=""
  local assume_yes=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      -y|--yes) assume_yes=1 ;;
      *)
        [ -z "$dump_file" ] || die "Unexpected extra argument: $1"
        dump_file="$1"
        ;;
    esac
    shift
  done

  preflight_checks
  ensure_db_healthy

  if [ -z "$dump_file" ]; then
    dump_file="$(latest_dump)"
    [ -n "$dump_file" ] || die "No .dump files found in ${BACKUP_DIR}. Run './scripts/demo_day.sh snapshot' first."
  elif [ ! -f "$dump_file" ] && [ -f "${BACKUP_DIR}/${dump_file}" ]; then
    dump_file="${BACKUP_DIR}/${dump_file}"
  fi
  [ -f "$dump_file" ] || die "Dump file not found: ${dump_file}"

  info "Verifying dump integrity: ${dump_file}"
  docker compose -f "$COMPOSE_FILE" exec -T db pg_restore --list < "$dump_file" >/dev/null

  warn "Restore will overwrite VanoHub PostgreSQL (${POSTGRES_DB}) using: ${dump_file}"
  warn "Note: CVAT's own database on ${CVAT_URL} is external and will NOT be rolled back."
  if [ "$assume_yes" -eq 0 ]; then
    local reply
    printf 'Continue with restore? [y/N] '
    read -r reply
    case "$reply" in
      y|Y|yes|YES) ;;
      *) die "Restore cancelled." ;;
    esac
  fi

  stop_bg_service worker
  stop_bg_service backend

  info "Restoring PostgreSQL from ${dump_file}..."
  docker compose -f "$COMPOSE_FILE" exec -T -e PGPASSWORD="$POSTGRES_PASSWORD" db \
    pg_restore --clean --if-exists --no-owner -U "$POSTGRES_USER" -d "$POSTGRES_DB" < "$dump_file"

  info "Verifying Django migrations..."
  (cd "$ROOT_DIR" && uv run --no-sync python backend/manage.py migrate --noinput >/dev/null)
  info "Restore complete. Run './scripts/demo_day.sh start' to start services."
}

usage() {
  cat <<'EOF'
Usage: ./scripts/demo_day.sh <command> [options]

Commands:
  start [--no-worker] [--skip-cvat-check]   Start db, backend (:8000), frontend (:5173), worker
  stop [--with-db]                          Stop backend, frontend, worker (and optionally db)
  restart [start-options]                   Stop then start services
  status                                    Show service health, ports, outbox, and snapshots
  logs [backend|frontend|worker|all] [-f]   Show or follow service logs
  snapshot [label]                          Create verified PG snapshot in backups/
  restore [dump-file] [--yes]               Restore PG snapshot (stops backend/worker first)
EOF
}

cmd="${1:-start}"
if [ "$#" -gt 0 ]; then
  shift
fi

case "$cmd" in
  start) cmd_start "$@" ;;
  stop) cmd_stop "$@" ;;
  restart) cmd_stop; cmd_start "$@" ;;
  status) cmd_status "$@" ;;
  logs) cmd_logs "$@" ;;
  snapshot) cmd_snapshot "$@" ;;
  restore) cmd_restore "$@" ;;
  -h|--help|help) usage ;;
  *) usage >&2; exit 1 ;;
esac
