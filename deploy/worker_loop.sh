#!/usr/bin/env bash
set -euo pipefail

# Lightweight scheduler loop for CVAT assignee outbox draining and periodic CVAT sync.
# Uses PostgreSQL advisory locks inside management commands so overlapping runs are safe.
OUTBOX_INTERVAL="${OUTBOX_INTERVAL_SECONDS:-60}"
SYNC_INTERVAL="${CVAT_SYNC_INTERVAL_SECONDS:-300}"
SYNC_COUNT_OBJECTS="${CVAT_SYNC_COUNT_OBJECTS:-false}"

running=1
trap 'running=0' TERM INT

last_sync=0
while [ "$running" -eq 1 ]; do
  now=$(date +%s)
  python backend/manage.py drain_cvat_outbox --limit 100 || echo "[worker] drain_cvat_outbox failed at $(date -u +%FT%TZ)" >&2

  if [ $((now - last_sync)) -ge "$SYNC_INTERVAL" ]; then
    sync_args=()
    if [ "${SYNC_COUNT_OBJECTS,,}" = "true" ] || [ "$SYNC_COUNT_OBJECTS" = "1" ]; then
      sync_args+=(--count-objects)
    fi
    python backend/manage.py sync_cvat "${sync_args[@]}" || echo "[worker] sync_cvat failed at $(date -u +%FT%TZ)" >&2
    last_sync=$now
  fi

  for ((i = 0; i < OUTBOX_INTERVAL && running == 1; i++)); do
    sleep 1
  done
done
