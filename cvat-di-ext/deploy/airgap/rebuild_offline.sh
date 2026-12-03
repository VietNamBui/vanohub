#!/usr/bin/env bash
# Rebuilds CVAT Docker images (cvat/server:dev, cvat/ui:di-ext, cvat/ui:dev, or all) 100% OFFLINE
# using `--network=none`, `--pull=false`, and `--build-context di_ext=...` with `APPLY_SEAMS=0`
# by default so upstream CVAT source stays 100% unmodified both on disk and in the build container.
#
# Usage:
#   ./deploy/airgap/rebuild_offline.sh            # rebuild server + plugin ui & restart with plugin enabled
#   ./deploy/airgap/rebuild_offline.sh ui         # rebuild cvat/ui:di-ext & restart cvat_ui with plugin enabled
#   ./deploy/airgap/rebuild_offline.sh ui-stock   # rebuild stock cvat/ui:dev (no plugin) & restart stock cvat_ui
#   ENABLE_ISSUE_PLUGIN=0 ./deploy/airgap/rebuild_offline.sh ui-stock
#   ./deploy/airgap/rebuild_offline.sh server     # rebuild cvat_server only & restart backend
set -euo pipefail

AIRGAP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXT_ROOT="$(cd "${AIRGAP_DIR}/../.." && pwd)"
if [[ -z "${CVAT_DIR:-}" ]]; then
  if [[ -d "${EXT_ROOT}/../cvat-base" ]]; then
    CVAT_DIR="$(cd "${EXT_ROOT}/../cvat-base" && pwd)"
  else
    CVAT_DIR="$(cd "${EXT_ROOT}/../../cvat-base" && pwd)"
  fi
fi
TARGET="${1:-all}"
APPLY_SEAMS="${APPLY_SEAMS:-0}"
ENABLE_ISSUE_PLUGIN="${ENABLE_ISSUE_PLUGIN:-1}"

for req_img in \
  "cvat-airgap/server-deps:local" \
  "cvat-airgap/ui-deps:local" \
  "nginxinc/nginx-unprivileged:1.31.6-alpine3.24-slim"; do
  if ! docker image inspect "${req_img}" >/dev/null 2>&1; then
    echo "Image ${req_img} missing from local Docker daemon; restoring from offline archive..."
    "${AIRGAP_DIR}/restore_airgap.sh"
    break
  fi
done

verify_ui_deps_sync() {
  echo "=== Verifying ${CVAT_DIR} package.json dependencies match cvat-airgap/ui-deps:local ==="
  docker run --rm --network=none \
    -v "${CVAT_DIR}:/repo:ro" \
    -e ALLOW_STALE_UI_DEPS="${ALLOW_STALE_UI_DEPS:-0}" \
    cvat-airgap/ui-deps:local \
    node -e '
      const fs = require("fs");
      const files = [
        "package.json",
        "cvat-ui/package.json",
        "cvat-core/package.json",
        "cvat-data/package.json",
        "cvat-canvas/package.json",
        "cvat-canvas3d/package.json",
      ];
      const fields = ["dependencies", "devDependencies", "peerDependencies"];
      const diffs = [];
      for (const rel of files) {
        const imgPkg = JSON.parse(fs.readFileSync("/tmp/" + rel, "utf8"));
        const repoPkg = JSON.parse(fs.readFileSync("/repo/" + rel, "utf8"));
        for (const field of fields) {
          const a = imgPkg[field] || {};
          const b = repoPkg[field] || {};
          const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
          for (const k of keys) {
            if (a[k] !== b[k]) {
              diffs.push(`${rel} [${field}.${k}]: airgap=${JSON.stringify(a[k])} vs repo=${JSON.stringify(b[k])}`);
            }
          }
        }
      }
      if (diffs.length > 0) {
        console.error("ERROR: Workspace package.json dependencies diverged from cvat-airgap/ui-deps:local:");
        for (const d of diffs) console.error("  - " + d);
        process.exit(process.env.ALLOW_STALE_UI_DEPS === "1" ? 0 : 1);
      }
      console.log("OK: All 6 workspace package.json dependency manifests match cvat-airgap/ui-deps:local.");
    '
}

build_server() {
  echo "=== Building cvat/server:dev OFFLINE (--network=none --pull=false) ==="
  docker buildx build --load --network=none --pull=false \
    --build-context "di_ext=${EXT_ROOT}" \
    -f "${AIRGAP_DIR}/Dockerfile.server.airgap" \
    -t cvat/server:dev \
    "${CVAT_DIR}"
}

build_ui_plugin() {
  verify_ui_deps_sync
  echo "=== Building cvat/ui:di-ext OFFLINE (APPLY_SEAMS=${APPLY_SEAMS}, --network=none --pull=false) ==="
  docker buildx build --load --network=none --pull=false \
    --build-context "di_ext=${EXT_ROOT}" \
    --build-arg "APPLY_SEAMS=${APPLY_SEAMS}" \
    --build-arg "CLIENT_PLUGINS=/tmp/features/di_ext/ui/plugin" \
    -f "${AIRGAP_DIR}/Dockerfile.ui.airgap" \
    -t cvat/ui:di-ext \
    "${CVAT_DIR}"
}

build_ui_stock() {
  verify_ui_deps_sync
  echo "=== Building stock cvat/ui:dev OFFLINE (no plugin, APPLY_SEAMS=0) ==="
  docker buildx build --load --network=none --pull=false \
    --build-context "di_ext=${EXT_ROOT}" \
    --build-arg "APPLY_SEAMS=0" \
    --build-arg "CLIENT_PLUGINS=" \
    -f "${AIRGAP_DIR}/Dockerfile.ui.airgap" \
    -t cvat/ui:dev \
    "${CVAT_DIR}"
}

COMPOSE_CMD=(
  docker compose -p cvat
  --project-directory "${CVAT_DIR}"
  -f "${CVAT_DIR}/docker-compose.yml"
)
if [[ "${USE_DEV_COMPOSE:-0}" == "1" ]]; then
  COMPOSE_CMD+=(-f "${CVAT_DIR}/docker-compose.dev.yml")
fi
COMPOSE_CMD+=(-f "${AIRGAP_DIR}/docker-compose.airgap.yml")
if [[ "${ENABLE_ISSUE_PLUGIN}" == "1" && "${TARGET}" != "ui-stock" ]]; then
  COMPOSE_CMD+=(-f "${AIRGAP_DIR}/docker-compose.plugin.yml")
fi

case "${TARGET}" in
  all)
    build_server
    build_ui_plugin
    "${COMPOSE_CMD[@]}" up -d --no-build --pull never
    ;;
  ui)
    build_ui_plugin
    "${COMPOSE_CMD[@]}" up -d --no-build --no-deps --pull never cvat_ui
    ;;
  ui-stock)
    build_ui_stock
    "${COMPOSE_CMD[@]}" up -d --no-build --no-deps --pull never cvat_ui
    ;;
  server)
    build_server
    "${COMPOSE_CMD[@]}" up -d --no-build --pull never
    ;;
  *)
    echo "Usage: $0 [all|ui|ui-stock|server]" >&2
    exit 1
    ;;
esac

echo "=== Offline rebuild & stack update complete ==="
