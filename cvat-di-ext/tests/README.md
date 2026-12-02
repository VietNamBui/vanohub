# 3D Issue & QC Pipeline Tests

## 1. Standalone Node Unit Tests (`123` tests)
Runs against a clean sibling `cvat-base` checkout (`CVAT_DIR`, defaults to `../cvat-base`):

```bash
node tests/run-tests.mjs
```

## 2. Django Backend Unit & Integration Suite (`422` tests)
Runs inside `cvat_server`:

```bash
docker exec cvat_server /opt/venv/bin/python /opt/cvat/manage.py test cvat_ext.tests --no-input --verbosity=1
```

## 3. DRF Full-Pipeline API E2E Check (Atomic Rollback, Zero Live Data Mutation)
Exercises `pre_qc -> annotator -> l1_qc -> rework (1/1 cap) -> l1_qc -> l2_qc -> round-trip -> dept_head -> completed`, Pre-QC switch-case tool dispatchers (`demo`, `external_findings`), forced 100% Annotator & Q1 coverage gates, configurable L2/Dept Head thresholds, and S0–S3 lineage:

```bash
docker exec -i cvat_server /opt/venv/bin/python - < scripts/test_e2e_pipeline.py
```

## 4. Playwright WebGL Full Pipeline & RBAC E2E Suite
Runs headless Chrome against the live `http://localhost:8080` stack (`Annotator -> L1 -> L2 -> Round-trip -> Dept Head -> Completed` + simplified Vietnamese UI + rework suppression at 100% / `rework_count=1` + API RBAC matrix) while verifying `../cvat-base` stays untouched:

```bash
# Full pipeline, annotator -> L1 -> L2 (return round trip) -> Dept Head -> completed
python3 tests/e2e_qc_full_pipeline.py

# Fast loops
python3 tests/e2e_qc_full_pipeline.py --from-l1 --until l2   # demo path + L1/L2 diffs (~4.5 min)
python3 tests/e2e_qc_full_pipeline.py --from-l1 --until l1   # L1 only
#   --headed to watch, --keep to leave Job #15 where the run stopped

# Demo: put Job #15 at the L1 QC step (annotator round done via the public API, ~30 s)
python3 scripts/demo_job15_ready_for_l1.py
python3 scripts/demo_job15_ready_for_l1.py --seed-only        # reset to the annotator step
```

UI-only changes: `./deploy/airgap/rebuild_offline.sh ui` (~70 s). Backend-only: `./deploy/airgap/rebuild_offline.sh server` before a demo.
