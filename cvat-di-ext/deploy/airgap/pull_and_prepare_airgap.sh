#!/usr/bin/env bash
# Pulls all CVAT Docker build & runtime dependencies and packages a complete air-gapped bundle
# under /media/bang/Work/projects/cvat-base/features/airgap/.
set -euo pipefail

AIRGAP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${AIRGAP_DIR}/../.." && pwd)"

mkdir -p "${AIRGAP_DIR}/images" "${AIRGAP_DIR}/wheels" "${AIRGAP_DIR}/sources"

echo "=== [1/6] Pre-flight check ==="
python3 "${REPO_ROOT}/features/airgap/check_docker_rebuild_requirements.py" --timeout 20

echo ""
echo "=== [2/6] Pulling all 5 upstream base images ==="
BASE_IMAGES=(
  "docker/dockerfile:1"
  "ubuntu:24.04"
  "golang:1.27.1"
  "node:lts-slim"
  "nginxinc/nginx-unprivileged:1.31.6-alpine3.24-slim"
)
for img in "${BASE_IMAGES[@]}"; do
  echo "-> docker pull ${img}"
  docker pull "${img}"
done

SIDECAR_IMAGES=(
  "postgres:15-alpine"
  "redis:7.2.17-alpine"
  "apache/kvrocks:2.15.0"
  "traefik:v3.6"
  "openpolicyagent/opa:1.12.2"
  "clickhouse/clickhouse-server:23.11-alpine"
  "timberio/vector:0.26.0-alpine"
  "grafana/grafana-oss:10.1.2"
)
for img in "${SIDECAR_IMAGES[@]}"; do
  if ! docker image inspect "${img}" >/dev/null 2>&1; then
    echo "-> docker pull ${img}"
    docker pull "${img}"
  fi
done

echo ""
echo "=== [3/6] Downloading upstream source archives ==="
download_if_missing() {
  local url="$1"
  local dest="$2"
  if [[ -s "${dest}" ]]; then
    echo "-> Cached ${dest}"
  else
    echo "-> Downloading ${url}"
    curl -fSL --retry 5 --connect-timeout 20 "${url}" -o "${dest}.part"
    mv "${dest}.part" "${dest}"
  fi
}
download_if_missing "https://github.com/cisco/openh264/archive/v2.6.0.tar.gz" \
  "${AIRGAP_DIR}/sources/openh264-2.6.0.tar.gz"
download_if_missing "https://ffmpeg.org/releases/ffmpeg-8.1.3.tar.gz" \
  "${AIRGAP_DIR}/sources/ffmpeg-8.1.3.tar.gz"
download_if_missing "https://github.com/cvat-ai/datumaro/archive/335fc3e55fe699b9401091f6af11f10c3b0e08cb.zip" \
  "${AIRGAP_DIR}/sources/datumaro-335fc3e55fe699b9401091f6af11f10c3b0e08cb.zip"
if [[ ! -s "${AIRGAP_DIR}/sources/smokescreen-eb1ac09-linux-amd64" ]]; then
  if docker image inspect cvat-airgap/server-deps:local >/dev/null 2>&1; then
    echo "-> Extracting vendored smokescreen binary from cvat-airgap/server-deps:local"
    cid="$(docker create cvat-airgap/server-deps:local)"
    docker cp "${cid}:/usr/local/bin/smokescreen" "${AIRGAP_DIR}/sources/smokescreen-eb1ac09-linux-amd64"
    docker rm -f "${cid}" >/dev/null
    chmod 0755 "${AIRGAP_DIR}/sources/smokescreen-eb1ac09-linux-amd64"
  fi
fi

echo ""
echo "=== [4/6] Building offline UI dependency image (cvat-airgap/ui-deps:local) ==="
docker buildx build --load --network=host --pull=false \
  -f "${AIRGAP_DIR}/Dockerfile.prep-ui-deps" \
  -t cvat-airgap/ui-deps:local \
  "${REPO_ROOT}"

echo ""
echo "=== [5/6] Building offline Server dependency image (cvat-airgap/server-deps:local) & exporting wheelhouse ==="
docker buildx build --load --network=host --pull=false \
  --target server-deps \
  -f "${AIRGAP_DIR}/Dockerfile.prep-server-deps" \
  -t cvat-airgap/server-deps:local \
  "${REPO_ROOT}"

docker buildx build --network=host --pull=false \
  --target wheelhouse-export \
  --output "type=local,dest=${AIRGAP_DIR}/wheels" \
  -f "${AIRGAP_DIR}/Dockerfile.prep-server-deps" \
  "${REPO_ROOT}"

echo ""
echo "=== [6/6] Archiving air-gap images to disk (.tar.zst) ==="
echo "-> Saving cvat-airgap-build-bases.tar.zst ..."
docker save \
  cvat-airgap/server-deps:local \
  cvat-airgap/ui-deps:local \
  nginxinc/nginx-unprivileged:1.31.6-alpine3.24-slim \
  ubuntu:24.04 \
  golang:1.27.1 \
  node:lts-slim \
  docker/dockerfile:1 \
  | zstd -T0 -3 -f -o "${AIRGAP_DIR}/images/cvat-airgap-build-bases.tar.zst"

echo "-> Saving cvat-sidecars.tar.zst ..."
docker save "${SIDECAR_IMAGES[@]}" \
  | zstd -T0 -3 -f -o "${AIRGAP_DIR}/images/cvat-sidecars.tar.zst"

echo ""
echo "=== AIR-GAP BUNDLE COMPLETE ==="
du -sh "${AIRGAP_DIR}/images/"* "${AIRGAP_DIR}/wheels" "${AIRGAP_DIR}/sources"
