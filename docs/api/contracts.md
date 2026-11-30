# API Contracts & Change Procedure

Updated: `2026-11-30` (`feature/annotator-qclv1`).  
Machine-readable OpenAPI 3.0.3 schema (`126` API paths): [openapi.yaml](./openapi.yaml).  
URL sources: [config/urls.py](../../backend/config/urls.py), [accounts/urls.py](../../backend/accounts/urls.py), [cvat_integration/urls.py](../../backend/cvat_integration/urls.py), [projects/urls.py](../../backend/projects/urls.py), [teams/urls.py](../../backend/teams/urls.py), [jobs/urls.py](../../backend/jobs/urls.py), [quality/urls.py](../../backend/quality/urls.py), [analytics/urls.py](../../backend/analytics/urls.py).

---

## 1. Surface Ownership & Cross-Cutting Invariants

| Surface | Authority | Documentation Treatment |
| --- | --- | --- |
| **VanoHub REST API** | Active URL config, DRF views/serializers, contract tests, and [openapi.yaml](./openapi.yaml) | Machine-readable schema in `openapi.yaml`; behavioral & concurrency contracts here |
| **Native Stock CVAT API** | Deployed CVAT version (`cvat-base`) and its published schema/source | Reference upstream schema; document adapter expectations in [cvat_integration/](../../backend/cvat_integration/) |
| **Proposed Extensions** | Accepted product requirement and draft proposal | Keep isolated in Section 5 until implemented and verified |

The product specification ([platform-spec.md](../platform-spec.md)) defines intended behavior; current code and runtime evidence establish implemented behavior. Do not publish custom routes under CVAT's API documentation unless they exist in the deployed CVAT instance.

### Global Contract Invariants

- **Authentication:** SimpleJWT bearer/cookie auth (`VanoHubTokenObtainPairSerializer`, `VanoHubTokenRefreshSerializer`, `VanoHubJWTAuthentication`) embeds and verifies `User.token_version` (`tv` claim); revoked sessions return `401` (`token_revoked`).
- **Project Isolation (`404` rule):** All `/api/projects/{project_id}/...` views inherit `ProjectScopedViewMixin` + `HasProjectCapability`. Non-members and invalid/non-int32 `project_id` values (via `parse_int_param`) receive `404 NotFound`; members missing the required `Cap` receive `403 PermissionDenied`.
- **Canonical PostgreSQL Lock Order:** Mutators acquire `select_for_update(of=("self",))` strictly in `Dataset → Batch → AuditSample → Job → JobIssue → ReviewError → AnnotatorRequest` order (ascending `id` within child tables).
- **CVAT Ownership Boundary:** VanoHub owns workflow state and never pushes `stage`/`state` back to CVAT. Outbound CVAT writes are strictly limited to job `assignee` (via `CvatAssigneeOutbox`) and organization `worker` invitations.

---

## 2. OpenAPI Schema Workflow (`drf-spectacular`)

`drf-spectacular` (`>=0.28`, configured in [pyproject.toml](../../pyproject.toml) and [backend/config/schema.py](../../backend/config/schema.py)) generates the canonical OpenAPI 3.0.3 schema at [openapi.yaml](./openapi.yaml).

- **Validate & check for drift (enforced in CI and `backend/config/test_api_boundaries.py`):**
  ```bash
  uv run python backend/manage.py spectacular --validate --fail-on-warn --file docs/api/openapi.yaml
  git diff --exit-code docs/api/openapi.yaml
  ```
- **Contract rules:**
  - Every operation must carry a single domain tag (`accounts`, `analytics`, `cvat`, `jobs`, `projects`, `quality`, `teams`) and an `operationId` prefixed with `<tag>_`.
  - Keep `docs/api/openapi.yaml` synchronized in the same diff whenever routes, serializers, or `@extend_schema` annotations change.
  - A generated schema alone does not verify RBAC capabilities, four-eyes rules, `404` isolation, or lock order — pair schema checks with view/service contract tests and record significant schema/generator changes in [changes.md](../refactoring/changes.md).

---

## 3. Verified Endpoint Inventory

> **Scope note:** `/api/health/` is an unauthenticated Django readiness probe (`views.py`) outside the DRF OpenAPI schema; all other 126 endpoints below are represented in [openapi.yaml](./openapi.yaml).

### 3.1 System & Auth (`/api/health/`, `/api/auth/`)

| Endpoint | Methods | Auth / Capability | Contract Summary |
| --- | --- | --- | --- |
| `/api/health/` | `GET` | `AllowAny` | Readiness probe (`SELECT 1`); returns `200 {"status": "ok", "database": "ok"}` or `503` with `Cache-Control: no-store`. |
| `/api/auth/token/` | `POST` | `AllowAny` (throttled) | SimpleJWT login; embeds `tv` (`User.token_version`) in access & refresh claims. |
| `/api/auth/token/refresh/` | `POST` | `AllowAny` | Refreshes access token while verifying `tv` against current `User.token_version`. |
| `/api/auth/logout/` | `POST` | `IsAuthenticated` | Atomically increments `User.token_version` (`204`), revoking active JWTs. |
| `/api/auth/me/` | `GET`, `PATCH` | `IsAuthenticated` | Reads/updates profile & notification preferences; exposes `is_pm`, `cvat_account`, `role_assignments`, and `projects` (superusers receive `PROJECT_MANAGER` visibility/caps per project). |
| `/api/auth/me/password/` | `POST` | `IsAuthenticated` (throttled) | Changes password, clears `initial_password_encrypted`, increments `User.token_version`, returns `204`. |

### 3.2 CVAT Integration (`/api/cvat/` & `/api/projects/{project_id}/cvat-*`)

| Endpoint | Methods | Auth / Capability | Contract Summary |
| --- | --- | --- | --- |
| `/api/cvat/status/` | `GET` | `IsAuthenticated` | Calls `CvatClient.about()` (`5s` timeout); returns `200 {connected, url, version}` or `{connected: false, url, detail}` (sanitized). |
| `/api/cvat/link/` | `GET`, `POST`, `DELETE` | `IsAuthenticated` | `GET` returns `CvatAccount` + `jobs_held`. `POST {"token"}` verifies PAT via `/users/self` (never persists token), links `CvatAccount`, pushes held-job assignees, syncs orgs quietly. `DELETE` unlinks and clears CVAT assignees on held jobs. |
| `/api/cvat/sync-organizations/` | `POST` | `user.is_pm()` | Advisory-locked (`pg_try_advisory_lock`) pull of CVAT orgs/memberships (`owner`/`maintainer` → `project_manager`; others → `annotator`); non-superusers sync only their CVAT-linked PM orgs (`count_objects=False`); `CvatError` → `502`. |
| `/api/cvat/organizations/` | `POST` | `user.is_pm()` + linked CVAT | Creates a new CVAT organization and matching VanoHub `Project` (`201`). |
| `/api/projects/{project_id}/cvat-sync/` | `POST` | `MANAGE_DATA` | Pulls CVAT Projects → `Dataset`, Tasks → `Batch`, Jobs → `Job` (`{"count_objects": bool}`). Advisory-locked with `CVAT_SYNC_COOLDOWN_SECONDS` (default `10s`; CLI `sync_cvat` uses `0`); `CvatError` → `502`. |
| `/api/projects/{project_id}/cvat-outbox/` | `GET` | `MANAGE_DATA` | Inspects `CvatAssigneeOutbox` queue (`counts`, `dead_count`, `pending_count`, latest 50 items; optional `?status=`). |
| `/api/projects/{project_id}/cvat-outbox/retry/` | `POST` | `MANAGE_DATA` | Resets `DEAD` outbox rows (all or `outbox_ids[]`) back to `PENDING` (`attempts=0`) and triggers drain. |

**CVAT Sync & Outbox Behavioral Notes:**
- `cvat-sync` executes upstream fetches outside DB transactions (`CVAT_MAX_REQUEST_DURATION`, `CVAT_MAX_RESPONSE_BYTES`, `CVAT_HOST_HEADER`, `allow_missing_meta=False`), never overwrites jobs outside `SYNCABLE_STATUSES` or locked/delivered objects, cascades `Batch.source_missing=True`, records pre-label `BASELINE` on unstarted `PENDING_ANNOTATION` jobs when `count_objects=True`, backfills `AuditSample.checked_object_count` on eligible samples, respects Hybrid A2 (`QC1_PASSED` until `batch.qc2_confirmed_at`) and fail-closed `JobIssue` Submit/Acceptance Gates (`Project.issue_gate_enabled=true`), and queues assignee pushes.
- **Durable Outbox (`CvatAssigneeOutbox`):** Persists assignee pushes inside the mutating DB transaction, runs bounded `on_commit` drains (`CVAT_OUTBOX_ON_COMMIT_LIMIT`, `CVAT_OUTBOX_ON_COMMIT_TIMEOUT`), and drains via `manage.py drain_cvat_outbox` (`--limit`, `--force`, `--max-attempts`) with PostgreSQL advisory locking, exponential backoff to `DEAD`, stale-write suppression, and `ActivityLog` (`cvat.assignee_push`, `cvat.org_invite`).

### 3.3 Projects, Settings, Data & Deliveries (`/api/projects/`)

| Endpoint | Methods | Auth / Capability | Contract Summary |
| --- | --- | --- | --- |
| `/api/projects/` | `GET`, `POST` | `IsAuthenticated` / `user.is_pm()` | Lists membership-scoped projects (superusers see all); `POST` creates project, locks/assigns `pm_ids`, maps `IntegrityError` → `400`. |
| `/api/projects/{id}/` | `GET`, `PUT`, `PATCH` | Member / project PM or superuser | Project detail (exposes `issue_gate_enabled`, `deadline`); PM update locks `Project` and bumps `token_version` for removed PMs. |
| `/api/projects/{project_id}/settings/` | `GET`, `PATCH` | `VIEW_PROJECT` / `MANAGE_SETTINGS` | Locks `Project` on `PATCH`; syncs org name to CVAT if linked; exposes `max_rework_rounds`, `escalation_policy`, `annotator_wip_limit`, `qc1_wip_limit`, `sampling_rate`, `issue_gate_enabled`, `auto_assign_on_*`, thresholds, and KPI targets. |
| `/api/projects/{project_id}/permission-matrix/` | `GET` | `VIEW_PROJECT` | Read-only `CAPABILITY_ROLES` and `implied_roles` (`project_manager → [qc2]`). |
| `/api/projects/{project_id}/datasets/` & `.../{id}/` | `GET`, `PUT`, `PATCH` | `VIEW_JOBS` / `MANAGE_DATA` | Read/update `Dataset` (incl. `deadline`); no `create`/`destroy`. |
| `.../datasets/{id}/labels/`, `.../lock/`, `.../unlock/` | `GET` (`labels`), `POST` | `VIEW_JOBS` / `MANAGE_DATA` | `labels` reads CVAT project labels (non-fatal fallback on `CvatError`); `lock`/`unlock` use `select_for_update()`. |
| `/api/projects/{project_id}/batches/` & `.../{id}/` | `GET`, `PUT`, `PATCH` | `VIEW_PROJECT` (list), `VIEW_JOBS` (retrieve) / `MANAGE_DATA` | Read/update `Batch` (`team`, `deadline`, `auto_lock_overdue`, etc.); `perform_update` uses `select_for_update()`. |
| `.../batches/{id}/lock/`, `.../unlock/`, `.../confirm-qc2/` | `POST` | `MANAGE_DATA` | Lock/unlock batch; `confirm-qc2` acts as the legacy transition bridge for `qc1_passed` batches. |
| `/api/projects/{project_id}/deliveries/` & `.../candidates/` | `GET`, `POST` | `MANAGE_DELIVERY` / `VIEW_DASHBOARD` (`GET`), `MANAGE_DELIVERY` (`POST`) | Lists deliveries / candidate batches (`ready`, `blocking_issues`, `cl12` status); `POST` delivers an active `APPROVED` batch. |
| `/api/projects/{project_id}/deliveries/{id}/` | `PUT`, `PATCH` (`405` on `GET`) | `MANAGE_DELIVERY` | Updates delivery metadata (`recipient`, `output_path`, `feedback`, `note`; `batch` is read-only); exposes `deadline` & `is_on_time` (`DH07`). |
| `/api/projects/{project_id}/deliveries/{id}/reopen/` | `POST` | `MANAGE_DELIVERY` | Reopens a delivered batch (`reason`, optional `job_ids[]`, `rework_scope`), preserves historical `Delivery`, reopens `Batch` → `ACTIVE`, returns selected/all jobs → `REWORK`. |

**Data & Delivery Behavioral Notes:**
- **`confirm-qc2`:** Locks `Dataset → Batch → Job`, requires active batch/dataset, `>= 1` job, `0` locked jobs, 100% jobs in `QC2_NON_BLOCKING_STATUSES`, and `JobIssue` Acceptance Gate (`Project.issue_gate_enabled`); sets `qc2_confirmed_at`/`qc2_confirmed_by`, transitions `QC1_PASSED → PENDING_QC2`, creates `AuditSample` rows, unpins batch `review_needed` notifications, and queues `CvatAssigneeOutbox`.
- **`Delivery.create`:** Locks `Dataset → Batch → Job`, requires active batch/dataset, `>= 1` job, all jobs `APPROVED`, `0` locked jobs, `0` pending `AuditSample`s, `JobIssue` Acceptance Gate, and `CL12` gate (or audited `override` flag); transitions jobs & batch → `DELIVERED`, closes open `Audit`s → `COMPLETED`, and unpins batch notifications.

### 3.4 Members, Teams & Communications (`/api/projects/{project_id}/...`)

| Endpoint | Methods | Auth / Capability | Contract Summary |
| --- | --- | --- | --- |
| `/api/projects/{project_id}/members/` | `GET`, `POST` | `VIEW_PROJECT` / `MANAGE_TEAM` | Lists org members (expanded roles, `cvat_linked`, `has_initial_password`); `POST` adds existing user or creates user with encrypted temp password (`Cache-Control: no-store`, invites to CVAT org). |
| `/api/projects/{project_id}/members/{user_id}/` | `PATCH`, `DELETE` | `MANAGE_TEAM` | `PATCH` updates grantable `roles` (`qc2`, `qc1`, `annotator`) and `team` (checking role removal blockers, bumping `token_version`); `DELETE` removes member and releases open jobs. |
| `.../members/{user_id}/credential/`, `.../reset-password/` | `GET` / `POST` | `MANAGE_TEAM` | Views initial encrypted password (`member.view_password` log) or regenerates temp password (`token_version++`); both block superuser/staff/PM targets and set `Cache-Control: no-store`. |
| `.../members/{user_id}/roles/`, `.../roles/{role}/` | `POST` / `DELETE` | `MANAGE_TEAM` | Grants or revokes direct grantable roles (`qc2`, `qc1`, `annotator`) with active-work checks and `token_version++` on revoke. |
| `.../members/{user_id}/offboard/`, `.../remind-cvat/` | `POST` | `MANAGE_TEAM` | `offboard` blocks self/PM/admin and active-work blockers, removes org roles/team, bumps `token_version`, deactivates globally if no other org roles remain; `remind-cvat` emails CVAT link instructions. |
| `/api/projects/{project_id}/user-search/` | `GET` | `MANAGE_TEAM` (throttled) | Searches active non-superuser accounts (`?q=`, max 500) with `is_member` flag. |
| `/api/projects/{project_id}/teams/` & `.../{id}/` | `GET`, `POST`, `PUT`, `PATCH`, `DELETE` | `MANAGE_TEAM` / `VIEW_DASHBOARD` (reads), `MANAGE_TEAM` (writes) | Team CRUD (`select_for_update` + `IntegrityError` → `400`). |
| `.../teams/{id}/add-member/`, `.../remove-member/`, `.../set-capacity/`, `.../transfer/` | `POST` | `MANAGE_TEAM` | Manages team membership (defaults unroled additions to `annotator`), team capacity, and cross-team transfers. |
| `/api/projects/{project_id}/teams/workload/` | `GET` | `MANAGE_TEAM` / `VIEW_DASHBOARD` | Annotator/QC1 active holding, overdue, due-soon, and escalated counts. |
| `/api/projects/{project_id}/activity/` & `.../{id}/` | `GET` | `VIEW_ACTIVITY` | Paginated immutable `ActivityLog` (`StandardPagination`; filters `actor`, `action` prefix, `date_from`, `date_to`). |
| `/api/projects/{project_id}/announcements/` | `GET`, `POST` | `VIEW_PROJECT` / `SEND_ANNOUNCEMENT` | Role/team-filtered announcements. |
| `/api/projects/{project_id}/guidelines/` | `GET`, `POST` | `VIEW_GUIDELINES` / `MANAGE_QUALITY_CATALOG` | Append-only versioned Markdown guidelines. |
| `/api/projects/{project_id}/notifications/` & `.../mark-read/` | `GET` / `POST` | `VIEW_PROJECT` | Merges persisted `UserNotification`, dynamic deadline items (`due-*`), and unread `Announcement`s; `mark-read` marks persisted items read. |
| `/api/projects/{project_id}/alerts/`, `/search/` | `GET` | `VIEW_PROJECT` | `alerts/` feeds unified `AlertsBell` (max 50 items); `search/` (`?q=`) searches projects, tasks, jobs (`J-<id>` / id), and members scoped to caller capabilities. |

### 3.5 Jobs & Annotator Workflows (`/api/projects/{project_id}/...`)

| Endpoint | Methods | Auth / Capability | Contract Summary |
| --- | --- | --- | --- |
| `/api/projects/{project_id}/jobs/` & `.../{id}/` | `GET` | `VIEW_JOBS` | Paginated list (`StandardPagination`; filters incl. `status=unclear`, `issue=`, `locked=1`) and detail (`issue_gate_enabled`, `timeline`, `errors[]` with `job_issue` & `cvat_issue_id`). |
| `.../jobs/{id}/assign/`, `deadline/`, `lock/`, `unlock/`, `resolve-escalation/`, `assign-qc2/` | `POST` | `MANAGE_JOBS` | Single-job management mutations; `assign` & `assign-qc2` enforce four-eyes (incl. valid QC `JobIssue` authors) and queue `CvatAssigneeOutbox`; `resolve-escalation` checks `ASSIGN_LOCKED_STATUSES`. |
| `.../jobs/bulk-assign/`, `auto-assign/`, `bulk-deadline/`, `bulk-move-batch/`, `deliver/` | `POST` | `MANAGE_JOBS` | Bulk job mutations; `auto-assign` supports `stage`, `dry_run`, `respect_wip_limit`, `require_cvat_linked`; `bulk-move-batch` rejects `cvat_job_id`-linked jobs; `deliver` moves `APPROVED → DELIVERED` and auto-closes completed batches. |
| `.../jobs/qc2-queue/`, `.../jobs/assignee-candidates/`, `/job-queue/` | `GET` | `MANAGE_JOBS` (`qc2-queue`, `assignee-candidates`), `VIEW_JOBS` (`job-queue`) | Queue & candidate workload snapshots for PM assignment boards. |
| `/api/projects/{project_id}/annotator/jobs/`, `.../{id}/`, `.../claim/`, `.../{id}/start/`, `.../{id}/submit/` | `GET`, `POST` | `ANNOTATE_JOBS` | Annotator pool/work queue (`claim` locks `User`, enforces `skip_locked`, team pool, WIP limit, full four-eyes; `submit` validates `object_count` and Submit Gate). |
| `/api/projects/{project_id}/my/jobs/`, `.../{id}/`, `.../start/`, `.../submit/`, `/my/dashboard/` | `GET`, `POST` | `ANNOTATE_JOBS` | Active `uxui.pdf` Annotator workspace (`/my/*`): bucketed jobs (`doing`/`submitted`/`fix`), `start` on `"Mở CVAT"`, `submit` (Submit Gate), and personal dashboard (`kpi_today`, `fpy`, `errors`). |
| `/api/projects/{project_id}/annotator/requests/` & `.../{id}/`, `.../resolve/` | `GET`, `POST` | `ANNOTATE_JOBS` / `PERFORM_QC1` / `PERFORM_AUDIT` / `MANAGE_JOBS` | Data-issue & error-dispute workflow (backend intact; Annotator Dispute UI deferred post-MVP). |
| `/api/projects/{project_id}/annotator/search/?q=` | `GET` | `ANNOTATE_JOBS` | Top 8 matching annotator jobs ordered by `DB06` priority. |

**Annotator Submit Gate & Dispute Behavioral Notes:**
- **`submit`:** Ignores client `object_count` when `cvat_job_id is not None` (`S0` deferred post-MVP). When `Project.issue_gate_enabled=true`, refreshes CVAT issues outside DB transaction (failing open to cached local issues with `issue_sync_warning=true` on `CvatError`) and blocks (`400 {"detail", "blocking_issue_ids": int[]}`) on valid non-missing `open`/`reopened` major/critical/ruled issues while allowing `unclear` holds.
- **`annotator/requests`:** `error_dispute` may link a same-job `valid` `JobIssue` (`open|reopened|addressed`), setting `is_disputed=true` and `status="unclear"`. `resolve` (`MANAGE_JOBS`) locks `Job → JobIssue → ReviewError → AnnotatorRequest`, blocks `DELIVERED` (`400`) and dual PM+Annotator self-void (`403`), rules `not_an_issue` + voids `ReviewError` on `resolved`, and restores `unclear → reopened` on `rejected`.

### 3.6 Quality, QC1, QC2 & JobIssues (`/api/projects/{project_id}/...`)

| Endpoint | Methods | Auth / Capability | Contract Summary |
| --- | --- | --- | --- |
| `/api/projects/{project_id}/error-categories/` & `.../{id}/` | `GET`, `POST`, `PUT`, `PATCH` | `VIEW_PROJECT` / `MANAGE_QUALITY_CATALOG` | Error taxonomy (`code` unique per project when non-empty, `primary_category` `E1`–`E6`, `severity`, `applies_to`, `is_active`); no retrieve/delete. |
| `/api/projects/{project_id}/audits/` & `.../{id}/`, `.../reopen/`, `.../raise-rate/` | `GET`, `POST` | `MANAGE_AUDITS` / `PERFORM_AUDIT` / `VIEW_DASHBOARD` (reads); `MANAGE_AUDITS` (writes) | Audit rounds (`create`, `reopen`, `raise-rate` +10% max 100%); QC2 sees only rounds with their samples. |
| `/api/projects/{project_id}/audit-samples/` & `.../{id}/` | `GET` | `PERFORM_AUDIT` (PM with `MANAGE_AUDITS` sees project unless `?mine=1`) | Frame-level QC2 samples (`frames`, `frame_marks`, `checked_object_count`, `errors[]`). |
| `.../audit-samples/{id}/start/`, `.../mark/`, `.../pass/`, `.../reject/`, `.../assign/` | `POST` | `PERFORM_AUDIT` (`start`/`mark`/`pass`/`reject`), `MANAGE_AUDITS` (`assign`) | QC2 review actions enforcing four-eyes & active batch (`pass`/`reject` prefetch `checked_object_count` from CVAT; `pass` enforces Acceptance Gate; `reject` records structured `errors[]`, sets `to='anno'`, reopens linked `JobIssue`, queues `CvatAssigneeOutbox`). |
| `/api/projects/{project_id}/audit-strategy/` | `GET` | `MANAGE_AUDITS` | Current `sampling_rate`, `can_edit`, settings change history, and sample counts. |
| `/api/projects/{project_id}/qc1/jobs/`, `.../{id}/`, `.../start/`, `.../pass/`, `.../reject/`, `.../return/` | `GET`, `POST` | `PERFORM_QC1` | QC1 pool/actions excluding four-eyes conflicts (incl. valid QC2 `JobIssue` authors); `pass` enforces Acceptance Gate and transitions to `PENDING_QC2` + `ensure_qc2_sample` (or `QC1_PASSED` pre-`confirm-qc2`); `reject`/`return` record structured `errors[]` and reopen linked `JobIssue`s. |
| `/api/projects/{project_id}/qc1/dashboard/`, `/qc2/dashboard/` | `GET` | `PERFORM_QC1` / `PERFORM_AUDIT` | Personal QC1 and QC2 operational dashboards (14-day activity, current queue/audit, targets). |
| `/api/projects/{project_id}/issues/` & `.../{id}/` | `GET` | `VIEW_JOBS` / `PERFORM_QC1` / `PERFORM_AUDIT` / `ANNOTATE_JOBS` | Role-scoped (`PQ01`) paginated `JobIssue` list/detail (`status`, `severity`, `primary_category`, `authority_status`, `is_clarification`, `is_disputed`, `tampered`, `source_missing` filters). |
| `/api/projects/{project_id}/issues/import/` | `POST` | `[VIEW_JOBS, PERFORM_QC1, PERFORM_AUDIT, ANNOTATE_JOBS]` (`reevaluate_rejected` requires `MANAGE_JOBS`) | Advisory-locked stock CVAT `issues` + `comments` import with immutable opening-envelope tamper defense & author authority; `reevaluate_rejected=true` allows PM-only audited promotion (`issue.reauthorize`). |
| `.../issues/{id}/address/`, `.../dispute/`, `.../resolve/`, `.../reopen/`, `.../rule/` | `POST` | `ANNOTATE_JOBS` (`address`/`dispute`), `[PERFORM_QC1, PERFORM_AUDIT, MANAGE_JOBS]` (`resolve`/`reopen`), `MANAGE_JOBS` (`rule`) | `JobIssue` lifecycle transitions; `rule` (`ruling` / `not_an_issue` / `resolved`) blocks `DELIVERED` (`400`) and dual PM+Annotator self-void (`403`), and excludes `issue.ruling` from four-eyes. |

### 3.7 Analytics & Quality Metrics (`/api/projects/{project_id}/...`)

| Endpoint | Methods | Auth / Capability | Contract Summary |
| --- | --- | --- | --- |
| `/api/projects/{project_id}/overview/` | `GET` | `VIEW_DASHBOARD` | Project KPIs, `pending_decisions` (5 components + `total`), `thresholds` (`"0.00"` strings \| `null`), `counts.overdue_batches`, and `delivery_on_time_rate` (`DH07`). |
| `/api/projects/{project_id}/team-ranking/`, `/member-performance/` | `GET` | `VIEW_DASHBOARD` | Team leaderboard and member performance rollups. |
| `/api/projects/{project_id}/dashboard/`, `/dashboard/analysis/` | `GET` | `VIEW_DASHBOARD` | Operations dashboard summary (`tasks`, `qc2_queue`, `overdue_jobs`) and trend analysis (`?metric=output\|errors\|quality&days=3\|7\|30`). |
| `/api/projects/{project_id}/quality/overview/`, `/quality/people/` | `GET` | `[MANAGE_AUDITS, VIEW_DASHBOARD]` | Quality overview (`CL01`, `CL02`, `CL05`, `CL11`, `Edge %`, `CL12`, daily/severity breakdowns) and per-person quality metrics. |
| `/api/projects/{project_id}/members/{user_id}/detail/` | `GET` | `MANAGE_TEAM` | Member drawer metrics (14-day output, role-specific return/pass stat, held jobs). |
| `/api/projects/{project_id}/annotator/dashboard/`, `/annotator/analytics/` | `GET` | `ANNOTATE_JOBS` | Annotator dashboard (`meta` omits `team_leader_name`) and productivity breakdown (`null` rates when hours `== 0`, provisional `avg_productivity`). |
| `/api/projects/{project_id}/qc1-summary/`, `/qc2-summary/` | `GET` | `PERFORM_QC1` or `VIEW_DASHBOARD` / `PERFORM_AUDIT` or `VIEW_DASHBOARD` | QC1/QC2 summary counters (`scope=project\|mine`, `audited_today` / `reviewed_today`, `kpi_summary.actual`). |

**CVAT-Backed Quality Metric Contract (`backend/analytics/metrics.py`):**
- `CL02` (`defect_error_rate`), `CL05` (`defect_rate_by_severity`), `CL11` (`quality_cl`), and `edge_rate` aggregate over the latest decided `AuditSample` per job (all-time, unaffected by `?period=`).
- They return `status: "ok"` when at least one latest decided sample has `checked_object_count` and $N_{\text{checked}} + N_{\text{missing}} > 0$ (exposing `measured_samples`, `total_decided_samples`, `evidence_overflow`; under overflow, `CL11` preserves $\max(0, 100\% - \text{CL02})$).
- Otherwise they return `{"value": null, "status": "pending_definition", "formula": ...}` (with `empty_measured_population` / `evidence_overflow` on the zero-population branch). `NS04` (`audit_speed`) and `DB02`/`DB03` (`estimated_completion`) remain `pending_definition` pending `D06` / `BL-P2-T08`.

---

## 4. Contract Change Procedure & Entry Template

When adding or modifying an endpoint, document behavioral changes alongside JSON shape — a status enum change, capability change, new default, unit change, or automatic workflow transition is a contract change even when field names match.

```text
Contract ID / status / owner:
Source revision and related decision/task:
Provider, consumers, method, path:
Identifier meaning and tenant scope:
Authentication and required capability:
Request fields, types, bounds, null/omitted semantics:
Success status, fields, units, timestamps, pagination:
Error statuses and safe error body:
State transition, side effects, locks/concurrency:
Idempotency, retries, timeout and stale-data behavior:
Examples: valid, boundary, unauthorized, conflict/upstream failure:
Compatibility and consumer migration:
Schema source/generation and verification:
```

**Compatibility guidelines:**
- Reuse VanoHub's standard DRF error envelope rather than introducing custom error shapes.
- Preserve `404` isolation on `/api/projects/{project_id}/...` endpoints; do not apply it blindly to global `/api/auth/` or `/api/cvat/` routes.
- Remember that adding an optional field can break strict validators and adding an enum value can break exhaustive frontend switches.

---

## 5. Draft Proposals (Post-MVP — Not Implemented)

These proposals come from [platform-spec.md](../platform-spec.md#backlog--kiến-trúc-plugin-stub-trên-nền-cvat-base-gốc) and [backlog.md §2](../backlog.md#2-post-mvp-backlog--p2-kpis-telemetry--extended-workflows-moved-from-mvp). They are **not** live routes.

| Proposal | Purpose | Open Contract Decisions |
| --- | --- | --- |
| `B3`: `POST /api/projects/{id}/jobs/{job_id}/plugin-findings/` | Receive suggested auto-QC findings for human review | Project/job ownership; plugin identity & deduplication; severity/confidence; suggested/confirmed lifecycle; no automatic job transition |
| `B4`: `POST /api/projects/{id}/telemetry/` | Ingest bounded event batch | Service auth & allowed source; event schema/units; user/job mapping; batch limits; atomic vs partial acceptance; deduplication & retry response |
| `B5`: `POST /api/integrations/cvat/webhook/` | Trigger sync from CVAT events | Version-specific signature/header/body rules; event identity (stock CVAT webhooks lack a unique delivery ID); replay/dedupe; acknowledgment & safe ordering |
| Optional `GET` telemetry/summary extension | Expose demonstrated telemetry gap | Hosting decision (`D04`), path, scope, filters, pagination, freshness & resource budget |

**`B4` Ingestion Design Checklist (Draft):**
- Authenticate the service and bind it to permitted projects/sources; never trust submitted project/source/user fields as authorization.
- Specify whether IDs are VanoHub or external CVAT IDs and define deterministic resolution.
- Normalize timestamp/duration semantics under `D06`; bound batch size and payload depth/size.
- Define deduplication namespace and retention window so retries never double-count; specify atomic vs per-item failure responses.
- Reject or quarantine unmapped/invalid events explicitly — never coerce failures into zero-duration records or implicitly advance workflow state.

---

## 6. Verification & Compatibility Checklist

For each changed API surface, verify and record outcomes (with revision/environment) in [changes.md](../refactoring/changes.md):

1. OpenAPI validation & 0-drift check (`spectacular --validate --fail-on-warn --file docs/api/openapi.yaml`) plus representative request/response checks.
2. Allowed and disallowed role/capability examples, including cross-project IDs (`404` isolation) and four-eyes denials (`403` / `400`).
3. Boundary inputs, omitted/null fields, `PG_INT32_MAX`, pagination limits, and sanitized `502` upstream CVAT failures.
4. Retry, replay, idempotency, and lock-ordering concurrency tests for mutating endpoints.
5. Frontend TypeScript types, `apiClient` wrappers, capability/role parity (`test_frontend_capabilities_and_roles_match_backend`), and status-label parity.
