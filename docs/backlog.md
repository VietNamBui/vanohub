# VanoHub Backlog

> Reconciled backlog on `feature/annotator-qclv1` (`2026-11-29`), verified against live codebase, PostgreSQL migrations, CI gates, and docs.
> Related docs: [MVP Checklist](./mvp-checklist.md), [Platform Spec](./platform-spec.md), [API OpenAPI](./api/openapi.yaml), [Refactor Plan](./refactoring/plan.md).

---

## 1. MVP Launch Blockers (P1 Parity, Live CVAT & Production Ops)

### `BL-MVP-01` — Live Stock CVAT UAT (`NT02`)
- **Priority:** MVP Blocker
- **Gap:** All CVAT integration paths (`sync_organizations`, `sync_organization`, `sync_batch`, submit-time `count_job_objects`, `AuditSample.checked_object_count`, `JobIssue` OPA tamper checks, assignee outbox push/org invite) are currently verified only against mocks/fakes.
- **Required:** Run 4-role E2E acceptance (`PM`, `QC2`, `QC1`, `Annotator`) against a live `cvat-base` instance (check real CVAT payload shapes, `count_job_objects` permissions/latency, and issue/comment ACL behavior).

### `BL-MVP-02` — Frontend UI Parity (`uxui.pdf` + 29/11 Backend P1 APIs)
- **Status:** **Completed** *(merged `uxui.pdf` SPA + wired all non-dispute P1 controls below; Annotator dispute UI explicitly deferred to Post-MVP in Section 2 while backend APIs remain intact).*
- **Delivered:**
  - `DeliveryPage.tsx`: `Delivery.reopen`, reopened delivery history badge/reason, `CL12` fail reasons & `open_critical_errors`.
  - `MembersPage.tsx` / `MemberDrawer.tsx`: `offboardMember`, `PermissionMatrixDrawer`.
  - `ConfigPages.tsx` / `ProjectsPage.tsx`: `Project.deadline` + `issue_gate_enabled`, WIP/auto-assign toggles, `cvat-outbox` dead-letter table & retry, `Dataset.deadline` + `BG01` `ready_for_delivery`.
  - `TasksPage.tsx` / `JobsPage.tsx` / drawers / `Qc2AuditPage.tsx`: legacy `confirm-qc2`, `auto-assign`, `?status=unclear`, `count_sync_pending`, `RW05` `rework_durations`, `<JobIssuesPanel hideDisputeActions />`, QC2 sample Pass/Reject.
  - `DashboardPage.tsx` / `QualityPages.tsx`: `dead_outbox_count` banner, `DA03` overdue banner, P1 strip (`CL12`, `Edge %`, `KPI05`/`KPI06`/`KPI11`, `RW03`/`RW06`, `NS07`/`NS08`).

### `BL-MVP-03` — Production Ops & Lock Verification (`T06`)
- **Priority:** MVP Blocker
- **Done so far:** [`Dockerfile`](../Dockerfile), [`frontend/Dockerfile`](../frontend/Dockerfile), [`docker-compose.prod.yml`](../docker-compose.prod.yml), [`deploy/nginx.conf`](../deploy/nginx.conf), [`deploy/worker_loop.sh`](../deploy/worker_loop.sh), [`scripts/backup_pg.sh`](../scripts/backup_pg.sh), `STATIC_ROOT`, `manage.py check --deploy` (exit 0).
- **Remaining:**
  - Run `uv add gunicorn` on a networked host to pin WSGI server in [`pyproject.toml`](../pyproject.toml) / `uv.lock` (currently installed unpinned inside `Dockerfile` due to offline sandbox).
  - Boot [`docker-compose.prod.yml`](../docker-compose.prod.yml) behind TLS reverse proxy, verify `drain_cvat_outbox` + `sync_cvat` cron/worker loop, and test [`scripts/backup_pg.sh`](../scripts/backup_pg.sh) backup + restore drill.

---

## 2. Post-MVP Backlog — P2 KPIs, Telemetry & Extended Workflows (Moved from MVP)

> Explicit decision (`2026-11-29`): **P2 items are NOT required for MVP launch** and are consolidated here for post-MVP delivery once P1 + live CVAT pilot stabilize.

### `BL-P2-KPI` — Deferred P2 Metrics & Analytics Views (`12/17` remaining P2 codes)
*(5 P2 codes are already implemented on backend: `KPI10`, `CL09`, `DB05`, `CL13`, `DB01`, plus cross-midnight provisional `NS01`/`NS03` and auxiliary `Edge %`.)*
- **`NS04` (QC Productivity):** `Qc1SummaryView` / `Qc2SummaryView` QC active hours & jobs/hour — blocked on stock CVAT active-time export (`BL-P2-T08`); currently marked `pending_definition`.
- **`NS09` & `NS10` (QA/Anno Ratio & E2E Throughput):** `qa_to_annotation_ratio` & `approved_cuboids / (annotation_days + qa_days)` — blocked on `BL-P2-T08`.
- **`DB02`, `DB03`, `DB04` & `DA02` (ETA Forecasting & Delay Projection):** Remaining time, ETA, projected delay, and at-risk projects — deferred until calibrated live pilot velocity history exists (`estimated_completion` currently `pending_definition`).
- **`NS02` & `NS05` (Pause Tracking & Avg Hours/Unit):** Requires explicit pause/resume states + reason taxonomy and active QC hours.
- **`CL08` (QC2 Escaped-Error Rate):** Requires a tier-3 independent re-audit role/process above QC2.
- **Role/Period P2 UI Tabs:** PM forecast/throughput tab, QC1/QC2 personal period comparison & trend charts, FE wiring for backend-ready `CL13` (`full_flow_fpy`) and `DB01` (`recent_completion_rate`), and `TD04`/`TD12` (currently `unavailable` unless scope changes).

### `BL-P2-T08` — Stock CVAT Events Export Ingestion (`D04`, `PV04` intact)
- Preserve `PV04` in [`docs/platform-spec.md`](./platform-spec.md) (**stock `cvat-base` REST APIs only; zero CVAT fork/patch/in-process extension owned by VanoHub**).
- Provision dedicated read-only CVAT export service account (`user` global + `maintainer`/`owner` org + `read_only=True` PAT), persistent `/home/django/events` & `/vector-data-dir` with Vector buffer/ack, and `CVAT_EXPORT_CACHE_TTL=3600`.
- Extend [`CvatClient`](../backend/cvat_integration/client.py) with export token config, `create_events_export`, `get_request_status`, and `stream_download(result_url)`.
- Add PostgreSQL telemetry tables (`CvatSyncScope`, `CvatExportBatch`, `CvatEventLedger`, `CvatWorkingTimeEvent`, `CvatEventQuarantine`) and `manage.py ingest_cvat_events` (`send:working_time`, PII redaction, strict isolation from `ActivityLog` four-eyes & workflow state).

### `BL-P2-W2` — Deferred Policy, Data & Governance Extensions (`Wave 2 D1–D6` + `P2` UI)
- **`D1`–`D6` Policy/Design Choices:** Pre-label baseline `S0` (`baseline_frame_counts`, `baseline_track_ids`) & locking manual `object_count` on non-CVAT jobs; `Guideline.annotation_policies` (`do_not_delete`, `outside_only`, `add_only`, `suspect_untouched`) & `Job.guideline_version` (`DL07`); 2-axis `AND` evaluation (`SL × CL` matrix + 3-tier thresholds); deciding four-eyes propagation for `JobIssue` when `issue_gate_enabled=False`; SLA pause tracking (`TG05`); deciding single-team-per-project DB constraint.
- **Governance, Dispute UI & Admin P2:** Annotator Dispute UI (`AnnotatorRequestsPage`, `DisputeErrorModal`, Annotator `"Phản hồi"` dispute button — held off from MVP while backend endpoints remain intact); **extended notification events deferred post-MVP**: *(a)* **#11 Kết luận phân xử đa bên** (gửi kết luận giữ/hủy lỗi và bước tiếp theo tới đủ cả người phản hồi, QC1/QC2 liên quan trên mọi nhánh phân xử tranh chấp), and *(b)* **#15 Hướng dẫn gán nhãn thay đổi** (bổ sung changelog, thời điểm áp dụng hiệu lực và phạm vi job/batch bị ảnh hưởng trên `Guideline` kèm thông báo tự động cho Annotator/QC); `KpiTargetHistory(effective_from)` (`CS04`); `Project.workday_cutoff_hour` + multi-timezone (`User.timezone_name`); 12-month `ActivityLog`/`UserNotification` retention (`PQ05`); in-app Dataset/Batch/Job create & archive (`DataStatus.ARCHIVED`); free-form job comments (`TB04`); 2-way reassignment confirmation (`GV04`). *(Note: `PermissionMatrixDrawer` via `GET /permission-matrix/` is now wired in `MembersPage.tsx`.)*
- **Automated FE Interactive & Plugin Stubs:** Install `@testing-library/react` + DOM environment (`jsdom`/`happy-dom`) for page/modal/drawer interaction tests (`BL-FE-02`); Post-MVP Auto-QC plug-in stubs (`B1`–`B5`).

### `BL-P2-AUTH` — Delegated CVAT Auth & Browser SSO
- **`BL-AUTH-01` (`AUTH_MODE=cvat`):** Design locked ([`docs/auth-new/README.md`](./auth-new/README.md)); implement `CvatIdentityClient`, disable local password/PAT screens in `cvat` mode, auto-provision/revoke org members via `sync_cvat`, and add `cutover_cvat_auth` CLI.
- **`BL-AUTH-02` (True Browser SSO & MFA):** Standard OIDC/SAML IdP (Keycloak/Authentik) in front of both CVAT and VanoHub.

### `BL-P2-ARCH` — Deferred v2 Evidence, Readiness & Ledger Hardening (`#2`, `#4`–`#8`)
> Explicitly deferred out of MVP (`2026-11-30`) to avoid breaking migrations, FE/OpenAPI churn, and `PV04` violations during pilot launch; see accepted MVP residual risks in [`docs/refactoring/decisions.md`](./refactoring/decisions.md).
1. **Reviewer Content Confirmation & PM Adjudication Queue (`#2`):** Bind authoritative `JobIssue` evidence to an explicit independent reviewer confirmation over an immutable content fingerprint (`imported_unconfirmed → confirmed | modified_after_confirm | disputed | voided`), leveraging stock CVAT `Comment.updated_date > created_date` as a pre-import edit signal without blocking routine typo fixes prematurely.
2. **`S0` Baseline Snapshots & Per-Actor Attribution (`#4`, `#5`):** Replace the non-identifiable count-delta heuristic (`max(0, A_t - H_{t-1})`) with immutable `S0` baseline snapshots + `BL-P2-T08` per-actor `create|update|delete:shapes/tracks` attribution, fix reassignment high-water attribution across rounds, and keep elapsed workflow intervals strictly separate from provisional active time (`send:working_time`).
3. **Full CVAT Assignment Readiness & Outage Policy (`#6`):** Graduate `B4-A` visibility (`assignment_sync_status`) to full `R = L ∧ M ∧ A ∧ H ∧ V` pre-start readiness enforcement with explicit PM outage override/lockout controls once live CVAT pilot SLOs are calibrated.
4. **In-App QC1 Pass/Reject UI & Inbound Transition Retirement (`#7`):** Ship dedicated in-app QC1 Pass/Reject controls (`Qc1JobDrawer.tsx`) and retire inbound CVAT `POST_QC1_CVAT_STATES` (`validation/completed`) auto-approval; preserve `PV04` (verified on `cvat-base`: stock CVAT webhooks lack a unique delivery ID, immutable annotation digest, and separate QC verdict field, so webhooks cannot substitute for VanoHub-owned QC confirmation).
5. **Immutable Ledger Schema & Archival Governance (`#8`):** Migrate `DailyOutputRecord.job` to nullable `on_delete=SET_NULL` with frozen job/batch/project identity snapshot columns, update four-eyes queries (`backend/quality/qc1.py`, `backend/quality/qc2.py`) for nullable `job_id`, retire mutable `legacy_objects` fallback in `analytics/views/pm.py` after cutoff/backfill, and implement retention/GDPR archival rules (`PQ05`).

---

## 3. Cleanup & Documentation Debt

### `BL-CLEAN-01` — Legacy Code, Schema & Tooling Drift
- Retire legacy unused sampling columns (`Project.sampling_method`/`stratify_by`, `Audit.{method,stratify_by,seed,eligible_*}`, `AuditSample.stratum`) once safe.
- Align `.github/workflows/ci.yml` Node version (`20` -> `24` matching `frontend/Dockerfile`) and remove unused `.gitkeep`/legacy helpers if any.
- Remove stale historical references (`Pipfile.lock`, unimplemented `T03`) from older design docs ([`platform-spec.md`](./platform-spec.md), [`refactoring/plan.md`](./refactoring/plan.md), [`refactoring/decisions.md`](./refactoring/decisions.md)).

---

## 4. Recently Completed (Archived from Prior Backlog)
- **Hardening, Security & Pagination (`BL-SEC-01`–`04` + Wave 1):** Login/password throttles, `PG_INT32_MAX` & string bounds, cross-project oracle fixes, `select_for_update` lock ordering (`Dataset → Batch → AuditSample → Job → JobIssue → ReviewError → AnnotatorRequest`), Pydantic CVAT validation, Wave 1 four-eyes self-reject/comment bypass fixes, manual QC2 `AuditSample.frames` guard, `U2→U1→U2` outbox fix, CLI non-zero exits, `Semgrep` 9/9 rules, and FE/BE `Cap`/`Role` parity test.
- **P1 Core Features (`BL-REL-02` partial + `BL-FEAT-01`/`02` P1):** Submit-time CVAT object counting (`Job.count_sync_pending`), `Delivery.reopen` + partial uniqueness, `MemberOffboardView`, `GET/POST cvat-outbox/`, `Project`/`Dataset` `deadline` + `DA03` + `BG01`, `AuditSample.checked_object_count` writer & `CL02`/`CL05`/`CL11`/`CL12` + `Edge %` + `KPI05`/`KPI06`/`KPI11`/`RW03`/`RW05`/`RW06`/`NS07`/`NS08` + `CL13` + `DB01`, and [`docs/api/openapi.yaml`](./api/openapi.yaml) (`T03`, 0-drift validated).
