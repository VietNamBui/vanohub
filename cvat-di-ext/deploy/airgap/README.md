# Air-Gapped CVAT Docker Build & Runtime Bundle

All remote build and runtime dependencies are cached locally in this directory so `cvat/server:dev` and `cvat/ui:dev` can be rebuilt **100% offline** (`--network=none --pull=false`).

## Cached Artifacts (git-ignored via `.gitignore`)
- `images/cvat-airgap-build-bases.tar.zst` (`~1.3 GB`):
  - `cvat-airgap/server-deps:local` (Ubuntu 24.04 + APT runtime libs + OpenH264 2.6.0 + FFmpeg 8.0 + Smokescreen + `/opt/venv` production Python wheels + cached `debugpy` wheel)
  - `cvat-airgap/ui-deps:local` (`node:lts-slim` + Corepack `yarn@4.9.2` + `/opt/yarn-cache` `.zip` mirror + pre-linked `node_modules`)
  - `nginxinc/nginx-unprivileged:1.31.6-alpine3.24-slim`, `ubuntu:24.04`, `golang:1.27.1`, `node:lts-slim`, `docker/dockerfile:1`
- `images/cvat-sidecars.tar.zst` (`~694 MB`): All 8 runtime sidecar images (`postgres`, `redis`, `kvrocks`, `traefik`, `opa`, `clickhouse`, `vector`, `grafana`).
- `wheels/` (`~305 MB`): All compiled `.whl` packages (`production.txt` + `av` + `debugpy`).
- `sources/` (`~76 MB`): `openh264-2.6.0.tar.gz`, `ffmpeg-8.0.tar.gz`, `datumaro-335fc3e55fe699b9401091f6af11f10c3b0e08cb.zip`.

## Commands

### 1. Rebuild Offline & Restart Stack (Zero Network)
```bash
# Rebuild both cvat/server:dev and cvat/ui:dev offline (--network=none) and restart stack
./features/airgap/rebuild_offline.sh

# Rebuild only UI or only Server offline
./features/airgap/rebuild_offline.sh ui
./features/airgap/rebuild_offline.sh server
```

*(If Docker images were pruned via `docker system prune -a`, `rebuild_offline.sh` automatically reloads them from `images/*.tar.zst`.)*

### 2. Manually Restore Images After Full Prune / New Machine
```bash
./features/airgap/restore_airgap.sh
```

### 3. Refresh Bundle Online (Only Needed If Lockfiles Change)
```bash
./features/airgap/pull_and_prepare_airgap.sh
```

## Cached packages are older than the requirement pins

`dependency_updates` bumped several Python pins (for example djangorestframework 3.18.3 and
oauthlib 4.0.0), but `wheels/` and the `cvat-airgap/server-deps:local` image still have the
older versions. `rebuild_offline.sh server` copies the code onto that image, so it keeps
running the old packages without an error. Run `pull_and_prepare_airgap.sh` with network
access to refresh the bundle. See `../dependency_updates/README.md`.
