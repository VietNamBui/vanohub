#!/usr/bin/env bash
# Launches an isolated CVAT 3D UI webpack-dev-server (HMR on :3000) against the
# running CVAT backend (:8080) WITHOUT modifying CVAT_DIR (/media/bang/Work/projects/cvat-base).
#
# CVAT_DIR is mounted read-only (:ro); thin seams are applied in an ephemeral /tmp workspace
# inside cvat-airgap/ui-deps:local, while ui/plugin is bind-mounted live from EXT_ROOT for HMR.
#
# Usage:
#   ./scripts/dev_ui_worktree.sh              # start HMR dev server at http://localhost:3000
#   PORT=3001 API_URL=http://localhost:8080 ./scripts/dev_ui_worktree.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
if [[ -z "${CVAT_DIR:-}" ]]; then
  if [[ -d "${EXT_ROOT}/../cvat-base" ]]; then
    CVAT_DIR="$(cd "${EXT_ROOT}/../cvat-base" && pwd)"
  else
    CVAT_DIR="$(cd "${EXT_ROOT}/../../cvat-base" && pwd)"
  fi
fi
PORT="${PORT:-3000}"
API_URL="${API_URL:-http://localhost:8080}"

if ! docker image inspect cvat-airgap/ui-deps:local >/dev/null 2>&1; then
  echo "Restoring cvat-airgap/ui-deps:local from offline archive..."
  "${EXT_ROOT}/deploy/airgap/restore_airgap.sh"
fi

echo "=== Starting isolated HMR UI dev server on http://localhost:${PORT} (API -> ${API_URL}) ==="
echo "    CVAT_DIR (read-only): ${CVAT_DIR}"
echo "    Plugin (live HMR):    ${EXT_ROOT}/ui/plugin"

exec docker run --rm -it \
  --network=host \
  -v "${CVAT_DIR}:/cvat-src:ro" \
  -v "${EXT_ROOT}:/di-ext:ro" \
  -e COREPACK_HOME=/opt/corepack \
  -e COREPACK_ENABLE_NETWORK=0 \
  -e COREPACK_ENABLE_DOWNLOAD_PROMPT=0 \
  -e YARN_ENABLE_NETWORK=false \
  -e YARN_ENABLE_GLOBAL_CACHE=false \
  -e YARN_CACHE_FOLDER=/opt/yarn-cache \
  -e CLIENT_PLUGINS=/di-ext/ui/plugin \
  -e CVAT_UI_HOST=127.0.0.1 \
  -e CVAT_UI_PORT="${PORT}" \
  cvat-airgap/ui-deps:local \
  bash -lc "
    set -euo pipefail
    for pkg in cvat-data cvat-core cvat-canvas3d cvat-canvas cvat-ui; do
      rm -rf \"/tmp/\${pkg}\"
      cp -a \"/cvat-src/\${pkg}\" \"/tmp/\${pkg}\"
    done
    node /di-ext/scripts/apply_seams.mjs apply --cvat-dir=/tmp --patches-dir=/di-ext/patches
    cd /tmp
    DISABLE_HUSKY=1 yarn install --immutable
    exec yarn workspace cvat-ui exec webpack serve \
      --env API_URL='${API_URL}' \
      --config ./webpack.config.js \
      --mode=development
  "
