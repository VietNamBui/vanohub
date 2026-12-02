# `cvat-di-ext` — Drop-In 3D Issue & QC Lifecycle Extension for CVAT

Standalone extension repository for upstream CVAT (`v2.82.0+`, checked out cleanly at `../cvat-base`). Keeps `cvat-base` 100% clean on disk by applying thin Canvas3D/UI plugin seams only inside the Docker UI build context (or on demand via `scripts/apply_seams.mjs`).

## Repository Layout

| Path | Purpose |
| :--- | :--- |
| `backend/cvat_ext/` | Django drop-in app (`IssueGateEnforcer`, `JobIssueClearView`, `IssueQcTransitionView`, `core_3d`, `tests/`) |
| `backend/10-cvat-ext.sh` | Container init hook (`/etc/cvat/init.d/10-cvat-ext.sh`) |
| `ui/plugin/` | `CLIENT_PLUGINS` entry (`DefectContextMenu3D` `E1`–`E6`, `IssuesListQCComponent`, `ReviewWorkspace3DComponent`, `IssueMarkers3D`) |
| `patches/` | Minimal unified diffs (`01-issues-3d.patch`, `02-di-ext-ui-seams.patch`, `03-server-id-sidebar.patch`, `04-tsconfig-bundler.patch`) |
| `scripts/apply_seams.mjs` | Zero-dependency Node patch applier (`apply` \| `reverse` \| `check`) |
| `scripts/sync_core3d.py` | Vendors `backend/cvat_ext/core_3d/` into `../P-004` |
| `scripts/export_defect_matrix.py` | CLI exporter for per-track 3D defect matrix CSV |
| `deploy/airgap/` | Offline BuildKit Dockerfiles + `rebuild_offline.sh` (`--build-context di_ext=...`) |
| `tests/` | Standalone Node unit runner (`52` assertions) + Playwright WebGL E2E suite (`24` checks) |

## Quick Start (Zero Changes to `../cvat-base`)

### 1. Run Unit & E2E Tests
```bash
node tests/run-tests.mjs
python3 tests/e2e_qc_full_pipeline.py
```

### 2. Build & Deploy Offline Against Clean `../cvat-base`
```bash
./deploy/airgap/rebuild_offline.sh all     # rebuild server + ui & restart stack
./deploy/airgap/rebuild_offline.sh ui      # rebuild cvat_ui only
./deploy/airgap/rebuild_offline.sh server  # rebuild cvat_server only
```

### 3. Run Backend Test Suite Inside `cvat_server`
```bash
docker exec cvat_server python3 manage.py test cvat_ext.tests --no-input
```

### 4. Optional Local Seam Toggle (For Host IDE Type-Checking Only)
```bash
node scripts/apply_seams.mjs check   --cvat-dir=../cvat-base
node scripts/apply_seams.mjs apply   --cvat-dir=../cvat-base
npx tsc -p ui/tsconfig.json --noEmit
node scripts/apply_seams.mjs reverse --cvat-dir=../cvat-base
```
