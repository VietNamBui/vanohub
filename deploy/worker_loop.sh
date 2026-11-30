#!/usr/bin/env bash
set -euo pipefail

# Lightweight scheduler loop for CVAT assignee outbox draining and periodic CVAT sync.
# Uses PostgreSQL advisory locks inside management commands so overlapping runs are safe.
OUTBOX_INTERVAL="${OUTBOX_INTERVAL_SECONDS:-10}"
SYNC_INTERVAL="${CVAT_SYNC_INTERVAL_SECONDS:-300}"
SYNC_COUNT_OBJECTS="${CVAT_SYNC_COUNT_OBJECTS:-false}"

running=1
child_pid=0
trap 'running=0; [ "$child_pid" -gt 0 ] && kill -TERM "$child_pid" 2>/dev/null || true' TERM INT

run_managed() {
  "$@" &
  child_pid=$!
  local rc=0
  while true; do
    if wait "$child_pid"; then
      rc=0
      break
    else
      rc=$?
      if [ "$running" -eq 0 ] && kill -0 "$child_pid" 2>/dev/null; then
        continue
      fi
      break
    fi
  done
  child_pid=0
  return "$rc"
}

last_sync=0
while [ "$running" -eq 1 ]; do
  now=$(date +%s)
  touch /tmp/worker_heartbeat

  if ! run_managed python backend/manage.py drain_cvat_outbox --limit 100; then
    if [ "$running" -eq 1 ]; then
      echo "[worker] drain_cvat_outbox failed at $(date -u +%FT%TZ)" >&2
    fi
  fi

  if [ "$running" -eq 1 ] && [ $((now - last_sync)) -ge "$SYNC_INTERVAL" ]; then
    sync_args=()
    if [ "${SYNC_COUNT_OBJECTS,,}" = "true" ] || [ "$SYNC_COUNT_OBJECTS" = "1" ]; then
      sync_args+=(--count-objects)
    fi
    if ! run_managed python backend/manage.py sync_cvat "${sync_args[@]}"; then
      if [ "$running" -eq 1 ]; then
        echo "[worker] sync_cvat failed at $(date -u +%FT%TZ)" >&2
      fi
    fi
    last_sync=$now
  fi

  touch /tmp/worker_heartbeat

  if [ "$running" -eq 1 ]; then
    sleep "$OUTBOX_INTERVAL" &
    child_pid=$!
    wait "$child_pid" || true
    child_pid=0
  fi
done
