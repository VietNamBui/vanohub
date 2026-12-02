# `cvat-di-ext` — UI-Only 2D/3D Issue Logger Extension for CVAT

UI-only `CLIENT_PLUGINS` issue-logging extension for upstream CVAT (`v2.82.0+`, checked out cleanly at `../cvat-base`). Keeps `cvat-base` 100% clean on disk by applying thin Canvas3D/UI plugin seams only inside the Docker UI build context (or on demand via `scripts/apply_seams.mjs`).

Strictly scoped to **issue logging**:
- 2D/3D structured issue creation (`QuickIssueLoggerHost` + `DefectContextMenu3D`) using VanoHub's `E1`–`E6` & `CLS-UNK`/`CLS-UNCL` comment envelope via stock CVAT `POST /api/issues`.
- 3D issue markers (`IssueMarkers3D`) and a read-only issue list with jump-to-frame / 3D camera focus (`IssuesListQCComponent`, `ReviewWorkspace3DComponent`, `Review3dDiHost`).
- Zero custom CVAT backend app, zero CVAT-side workflow/stage transitions, gates, rulings, pre-QC, or dashboards — all lifecycle state and authorization live in VanoHub and stock CVAT OPA.

## Repository Layout

| Path | Purpose |
| :--- | :--- |
| `ui/plugin/` | `CLIENT_PLUGINS` entry (`QuickIssueLoggerHost`, `DefectContextMenu3D`, `IssueMarkers3D`, `IssuesListQCComponent`, `ReviewWorkspace3DComponent`, `Review3dDiHost`) |
| `patches/` | Minimal UI/Canvas3D seams (`01-issues-3d.patch`, `02-di-ext-ui-seams.patch`, `03-server-id-sidebar.patch`, `04-tsconfig-bundler.patch`) |
| `scripts/apply_seams.mjs` | Zero-dependency Node patch applier (`apply` \| `reverse` \| `check`) |
| `deploy/airgap/` | Offline BuildKit Dockerfiles + `rebuild_offline.sh` (`--build-context di_ext=...`) |
| `tests/` | Standalone Node unit runner (`node tests/run-tests.mjs`) |

## Quick Start (Zero Changes to `../cvat-base`)

### 1. Run Unit Tests
```bash
node tests/run-tests.mjs --cvat-dir=../cvat-base
```

### 2. Build & Deploy Offline Against Clean `../cvat-base`
```bash
./deploy/airgap/rebuild_offline.sh ui      # rebuild cvat_ui with issue-logger plugin & seams
./deploy/airgap/rebuild_offline.sh all     # rebuild stock cvat_server + cvat_ui & restart stack
```

### 3. Optional Local Seam Toggle (For Host IDE Type-Checking Only)
```bash
node scripts/apply_seams.mjs check   --cvat-dir=../cvat-base
node scripts/apply_seams.mjs apply   --cvat-dir=../cvat-base
npx tsc -p ui/tsconfig.json --noEmit
node scripts/apply_seams.mjs reverse --cvat-dir=../cvat-base
```
