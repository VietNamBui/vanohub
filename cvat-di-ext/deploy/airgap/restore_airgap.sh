#!/usr/bin/env bash
# Restores air-gapped CVAT build & runtime images into Docker from local .tar.zst archives
# (zero network access required).
set -euo pipefail

AIRGAP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

for archive in \
  "${AIRGAP_DIR}/images/cvat-airgap-build-bases.tar.zst" \
  "${AIRGAP_DIR}/images/cvat-sidecars.tar.zst"; do
  if [[ ! -f "${archive}" ]]; then
    echo "ERROR: Missing archive ${archive}. Run pull_and_prepare_airgap.sh first." >&2
    exit 1
  fi
  echo "-> Loading ${archive} into Docker ..."
  zstd -dc "${archive}" | docker load
done

echo "All air-gapped base and sidecar images restored."
