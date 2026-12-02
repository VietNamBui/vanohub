#!/usr/bin/env bash
# One-stop helper for running CVAT + cvat-di-ext air-gapped.
#
#   ./deploy/airgap/airgap.sh bundle [OUT_DIR]   (online)  pack cvat-base + cvat-di-ext + taxonomy into OUT_DIR
#   ./deploy/airgap/airgap.sh unpack ARCHIVE [DEST]  (offline) verify checksum and extract the bundle
#   ./deploy/airgap/airgap.sh up [all|ui|server] (offline) load images, build offline, start the stack
#   ./deploy/airgap/airgap.sh start              (offline) start the stack from existing images, no build
#   ./deploy/airgap/airgap.sh stop | down        stop containers | stop and remove them (volumes kept)
#   ./deploy/airgap/airgap.sh status             container state + HTTP check
#   ./deploy/airgap/airgap.sh superuser          create the first admin account
#   ./deploy/airgap/airgap.sh logs [service]     follow logs
#
# Env overrides: CVAT_DIR, CVAT_ISSUE_GATE_TAXONOMY_FILE, CVAT_HOST
set -euo pipefail

AIRGAP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXT_ROOT="$(cd "${AIRGAP_DIR}/../.." && pwd)"
CVAT_DIR="${CVAT_DIR:-$(cd "${EXT_ROOT}/../cvat-base" 2>/dev/null && pwd || true)}"
WORK_ROOT="$(dirname "${EXT_ROOT}")"
TAXONOMY="${CVAT_ISSUE_GATE_TAXONOMY_FILE:-${WORK_ROOT}/P-004/configs/3d_error_taxonomy.json}"

die() { echo "ERROR: $*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || die "'$1' not found in PATH"; }

compose() {
  [[ -d "${CVAT_DIR}" ]] || die "cvat-base not found; set CVAT_DIR=/path/to/cvat-base"
  CVAT_ISSUE_GATE_TAXONOMY_FILE="${TAXONOMY}" docker compose -p cvat \
    --project-directory "${CVAT_DIR}" \
    -f "${CVAT_DIR}/docker-compose.yml" \
    -f "${CVAT_DIR}/docker-compose.dev.yml" \
    -f "${AIRGAP_DIR}/docker-compose.airgap.yml" "$@"
}

preflight() {
  need docker; need zstd
  docker compose version >/dev/null 2>&1 || die "docker compose v2 is required"
  [[ -d "${CVAT_DIR}" ]] || die "cvat-base not found; set CVAT_DIR=/path/to/cvat-base"
  [[ -f "${TAXONOMY}" ]] || die "taxonomy missing: ${TAXONOMY} (set CVAT_ISSUE_GATE_TAXONOMY_FILE)"
  for f in images/cvat-airgap-build-bases.tar.zst images/cvat-sidecars.tar.zst; do
    [[ -f "${AIRGAP_DIR}/${f}" ]] || die "bundle file missing: deploy/airgap/${f}"
  done
}

cmd_bundle() {
  need tar; need zstd
  local out="${1:-.}"; mkdir -p "${out}"; out="$(cd "${out}" && pwd)"
  local archive="${out}/cvat-airgap-bundle.tar.zst"
  local tax_rel="${TAXONOMY#"${WORK_ROOT}"/}"
  [[ "${tax_rel}" != "${TAXONOMY}" ]] || die "taxonomy must live under ${WORK_ROOT}"
  [[ -f "${TAXONOMY}" ]] || die "taxonomy missing: ${TAXONOMY}"
  echo "-> Packing into ${archive} (large; this takes a while)"
  tar -C "${WORK_ROOT}" --exclude='*/node_modules' --exclude='*/.git' \
      -cf - "$(basename "${CVAT_DIR}")" "$(basename "${EXT_ROOT}")" "${tax_rel}" \
    | zstd -T0 -3 -f -o "${archive}"
  (cd "${out}" && sha256sum "$(basename "${archive}")" > cvat-airgap-bundle.sha256)
  echo "Done. Copy ${archive} and cvat-airgap-bundle.sha256 to the offline machine."
}

cmd_unpack() {
  need zstd; need tar
  local archive="${1:?usage: unpack ARCHIVE [DEST]}" dest="${2:-$HOME/cvat}"
  local sum; sum="$(dirname "${archive}")/cvat-airgap-bundle.sha256"
  if [[ -f "${sum}" ]]; then (cd "$(dirname "${archive}")" && sha256sum -c "$(basename "${sum}")"); fi
  mkdir -p "${dest}"
  zstd -dc "${archive}" | tar -xf - -C "${dest}"
  echo "Extracted to ${dest}. Next: cd ${dest}/cvat-di-ext && ./deploy/airgap/airgap.sh up"
}

cmd_up() {
  preflight
  "${AIRGAP_DIR}/restore_airgap.sh"
  CVAT_DIR="${CVAT_DIR}" CVAT_ISSUE_GATE_TAXONOMY_FILE="${TAXONOMY}" \
    "${AIRGAP_DIR}/rebuild_offline.sh" "${1:-all}"
  cmd_status
  echo "First time? Run: $0 superuser"
}

cmd_start() {
  need docker
  compose up -d --no-build --pull never
  cmd_status
}

cmd_status() {
  compose ps --format 'table {{.Name}}\t{{.Status}}' || true
  local host="${CVAT_HOST:-localhost}" code
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "http://${host}:8080/api/server/about" || true)"
  echo "HTTP http://${host}:8080/api/server/about -> ${code:-no response}"
}

case "${1:-}" in
  bundle)    shift; cmd_bundle "$@" ;;
  unpack)    shift; cmd_unpack "$@" ;;
  up)        shift; cmd_up "$@" ;;
  start)     cmd_start ;;
  stop)      compose stop ;;
  down)      compose down ;;
  status)    cmd_status ;;
  superuser) docker exec -it cvat_server bash -ic 'python3 manage.py createsuperuser' ;;
  logs)      shift; compose logs -f --tail=100 "$@" ;;
  *) sed -n '2,15p' "${BASH_SOURCE[0]}"; exit 1 ;;
esac
