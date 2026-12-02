# 01 — Backend Architecture, RBAC & Security

This document details VanoHub's backend trust boundaries, CVAT ownership split, authentication and credential storage, flat 4-role RBAC + 16-capability matrix, `404` project isolation, four-eyes enforcement, and concurrency/timezone invariants.

---

## 1. CVAT ↔ VanoHub Ownership Boundaries

Understanding which system owns what prevents sync overwrites and workflow bugs:

| Concern | Source of Truth | Sync Direction & Details |
| --- | --- | --- |
| **Organizations, Projects, Tasks, Jobs, Labels** | **CVAT** | Pulled into `Project`, `Dataset`, `Batch`, `Job` (`cvat_integration/sync.py`). Only `type == "annotation"` jobs are imported (Ground Truth and consensus jobs are skipped). Personal workspace projects (outside a CVAT Org) are excluded. PMs can also create/rename CVAT orgs via VanoHub (`create_organization`, `ProjectSettingsView.patch`). |
| **Team Roster, Roles (`qc2`/`qc1`/`annotator`), Deadlines, Delivery** | **VanoHub** | Managed in VanoHub. CVAT Org `owner`/`maintainer` automatically syncs to `Role.PROJECT_MANAGER`; other linked CVAT org members default to `Role.ANNOTATOR` if they have no role yet. Adding a linked VanoHub member auto-invites them as CVAT org `worker` (`membership.py`). Removing a member in VanoHub does **not** remove them from CVAT. |
| **Job Assignee** | **VanoHub** | VanoHub computes `current_holder(job)` from workflow stage and pushes `PATCH /api/jobs/{id} {"assignee": cvat_user_id}` (`assignee.py`). Manual assignee edits on CVAT are overwritten on the next sync. |
| **Job Stage & State** | **Shared (CVAT-driven with VanoHub auto-advance)** | Annotator/QC1/QC2 set `completed` or `rejected` on CVAT (or via `jobs/transitions.py`). On sync, `workflow.py` auto-advances CVAT `stage`/`state` (`annotation·completed → validation·new`, QC1 `validation·completed → validation·new` in QC2 phase, QC2 `validation·completed → acceptance·completed`, `rejected → annotation·rejected`). Once `Job.status == DELIVERED`, VanoHub never mutates its status on sync. |
| **Issues & Comments** | **CVAT** | Synced read-only into `jobs.CvatIssue` (`issues.py`); deletions on CVAT delete rows in `CvatIssue`. At first QC1 decision (round 0), QC1 issues and active track/shape frames are frozen into `Job.first_qc1_fpy_snapshot` (`fpy_snapshot.py`) so later CVAT edits cannot alter historical FPY. |
| **Object Counts & Working Time** | **CVAT / ClickHouse** | Object count (`len(shapes) + len(tracks)`) is sampled on CVAT `updated_date` changes and recorded in `ObjectCountLog` (`submissions.py`). Working time is queried read-only (`readonly=1`) from ClickHouse `events` (`send:working_time`). |

---

## 2. Authentication, Credentials & Security Controls

### JWT Authentication ([`backend/accounts/authentication.py`](../../../backend/accounts/authentication.py), [`backend/accounts/urls.py`](../../../backend/accounts/urls.py))
- Uses `djangorestframework-simplejwt` with `ACCESS_TOKEN_LIFETIME = 30 minutes` and `REFRESH_TOKEN_LIFETIME = 1 day` ([`backend/config/settings.py`](../../../backend/config/settings.py)).
- Default DRF auth classes: `JWTAuthenticationWithLastSeen` and `SessionAuthentication` (for `/admin/` browsable API). Default permission: `IsAuthenticated`.
- `JWTAuthenticationWithLastSeen` updates `User.last_seen_at` at most once every 5 minutes (`SEEN_WRITE_INTERVAL`) via `.update()` — powering Online (`onboard`) vs `offline` (>24h inactive) status without DB writes on every HTTP call.
- Auth endpoints:
  - `POST /api/auth/token/` — login (SimpleJWT `TokenObtainPairView`).
  - `POST /api/auth/token/refresh/` — refresh access token.
  - `GET / PATCH /api/auth/me/` — fetch current user + `role_assignments`, or update `first_name`/`last_name`/`email`/`notify_prefs`.
  - `POST /api/auth/me/password/` — self-service password change (validates against `AUTH_PASSWORD_VALIDATORS` and clears `initial_password_encrypted`).

### Temporary Passwords for PM-Created Accounts ([`backend/accounts/credentials.py`](../../../backend/accounts/credentials.py))
- When a PM creates a new account (`POST /api/projects/{id}/members/`), VanoHub generates a 10-character unambiguous password (excluding `0 O o 1 l I`), hashes it normally into `User.password`, and stores a Fernet-encrypted copy in `User.initial_password_encrypted` using a key derived from `SHA-256("vanohub:initial-password:" + SECRET_KEY)`.
- PMs can read initial credentials (`GET .../members/{uid}/credential/`, audited in `ActivityLog` as `member.view_password`) until the user changes their own password (which clears `initial_password_encrypted` to `""`).
- PMs can reset passwords for non-PM members (`POST .../members/{uid}/reset-password/`), but cannot reset their own password or any user holding `Role.PROJECT_MANAGER` in any organization.

### Secret Redaction, Operational Logging & Transport Hygiene
- **Log redaction ([`backend/config/settings.py`](../../../backend/config/settings.py)):** `SecretRedactionFilter` and `RedactingFormatter` scrub `Authorization` headers, `Bearer`/`Token` values, JWTs (`eyJ...`), key-value secrets, and live env secret literals (`SECRET_KEY`, `CVAT_ACCESS_TOKEN`, `CVAT_PASSWORD`, `AUTO_QC_SECRET`, `CLICKHOUSE_PASSWORD`, `POSTGRES_PASSWORD`, `EMAIL_HOST_PASSWORD`) across all loggers.
- **Structured API exception logging ([`backend/config/exceptions.py`](../../../backend/config/exceptions.py)):** `vanohub_exception_handler` logs 5xx/unhandled exceptions (`ERROR api.exception`) and 403/429 denials (`WARNING api.denied`) with view/action/user metadata, while `SkipAlreadyLoggedApiResponseFilter` drops duplicate `django.request` log records.
- **CVAT & Auto-QC HTTP safety:** `CvatClient._request()` and `auto_qc.py` pass `allow_redirects=False` so Bearer/HMAC credentials are never leaked on 3xx redirects. `sanitize_cvat_gateway_error()` strips internal URLs and secrets before returning 502 error details.
- **Health probe:** `GET /api/health/` ([`backend/config/views.py`](../../../backend/config/views.py)) is unauthenticated, executes `SELECT 1`, sets `Cache-Control: no-store`, and returns `200` or `503`.

---

## 3. 4-Role RBAC, Capabilities & `404` Project Isolation

### Flat 4-Role Model ([`backend/accounts/models.py`](../../../backend/accounts/models.py))
Only four business roles exist (`Role` enum — `Director` and `Team Leader` were removed):
1. `project_manager` (**PM**)
2. `qc2` (**QC2 Auditor**)
3. `qc1` (**QC1 Reviewer**)
4. `annotator` (**Annotator**)

Key role invariants:
- **Multi-role per organization:** A user may hold multiple `RoleAssignment` rows in the same `Project`, enforced by `UniqueConstraint(fields=["user", "role", "project"])`.
- **One-way implied role (`IMPLIED_ROLES`):** `Role.PROJECT_MANAGER` dynamically implies `Role.QC2` inside `expand_roles()`. Synthetic `QC2` rows are **never** stored for a PM, and `QC2` **never** implies `PM`. Note: `expand_roles()` converts raw DB strings to `Role(...)` enum instances before set lookup because Python `Enum` hashing uses member names rather than raw strings.
- **Grantable roles (`GRANTABLE_ROLES`):** PMs can only grant/revoke `qc2`, `qc1`, and `annotator` ([`backend/projects/views.py`](../../../backend/projects/views.py)). `PM` membership is governed by CVAT Organization `owner`/`maintainer` roles.
- **Role-removal guard (`_role_removal_blocker`):** Removing `annotator`, `qc1`, or `qc2` is blocked while the user holds open jobs in that stage or pending `AuditSample`s in an `in_progress` audit. A member must retain at least one role when editing roles (full removal uses `DELETE .../members/{user_id}/`, which calls `release_member_jobs()`).

### Capability Matrix ([`backend/accounts/permissions.py`](../../../backend/accounts/permissions.py))
All 16 capabilities (`Cap` constants) are mirrored in the frontend's [`capabilities.ts`](../../../frontend/src/shared/types/capabilities.ts):

| Capability (`Cap`) | Allowed Direct/Effective Roles | Primary Usage |
| --- | --- | --- |
| `view_project` | PM, QC2, QC1, Annotator | Project settings read, members list, error categories list, announcements list, alerts, search, `/my/cvat-sync/` |
| `view_guidelines` | PM, QC2, QC1, Annotator | Read versioned guidelines (`GET .../guidelines/`) |
| `view_dashboard` | PM | PM Dashboard, Analysis, Leaderboard, Overview, Team Ranking, Member Performance, Quality Overview/People |
| `view_jobs` | PM | Datasets/Batches/Jobs read, Data Queue (`job-queue/`) |
| `manage_data` | PM | Edit/lock/unlock Datasets & Batches, org CVAT sync (`cvat-sync/`) |
| `manage_jobs` | PM | Assign/bulk-assign jobs, deadlines, lock/unlock, resolve escalation, assign QC2, deliver jobs |
| `manage_team` | PM | Members CRUD, credentials/password reset, roles CRUD, CVAT remind, Teams CRUD/workload, MemberDetail |
| `manage_settings` | PM | `PATCH .../settings/` (org config, rework/sampling/KPI/notification preferences) |
| `manage_audits` | PM | Create/reopen/raise-rate Audits, assign AuditSample auditor, view all audits, AuditStrategy, Quality Overview/People |
| `perform_audit` | QC2 *(+ PM via implied QC2)* | View own audits/samples, QC2 dashboard/summary, mark frames, start/pass/reject samples |
| `manage_quality_catalog` | PM | ErrorCategory CRUD, publish new Guideline versions |
| `manage_delivery` | PM | `DeliveryViewSet` (`list`, `candidates`, `create`, `update` note/feedback) |
| `send_announcement` | PM | Create announcements & see all org announcements |
| `view_activity` | PM | Read paginated `ActivityLog` (`GET .../activity/`) |
| `annotate` | Annotator | `MyJobsView`, `MyJobDetailView`, `start`, `submit`, `auto-qc`, `MyDashboardView` |
| `review_qc1` | QC1 | `Qc1JobsView`, `Qc1JobDetailView`, `start`, `pass`, `return`, `Qc1DashboardView` |

### Project Isolation (`404` Invariant)
Every project-scoped API view inherits `ProjectScopedViewMixin` (`permission_classes = [HasProjectCapability]`):
1. `get_project()` loads `Project` by `kwargs["project_id"]` (404 if missing) and computes `get_project_capabilities(request.user, project)`.
2. If `capabilities` is empty (non-member), **`NotFound()` (`404`)** is raised — never `403` — to avoid leaking organization existence.
3. If the user **is** a member but lacks the endpoint's `required_capabilities` entry (matched by DRF `action` or lowercased HTTP method, falling back to `"*"`), `HasProjectCapability` denies with **`403`**. List/tuple/set values use **OR** semantics (any matching capability suffices).

---

## 4. Four-Eyes Separation of Duties

| Rule | Enforced In | Behavior |
| --- | --- | --- |
| **QC1 ≠ Annotator** | [`backend/jobs/views.py`](../../../backend/jobs/views.py) (`assign_job`) | Rejects (`400 ValidationError`) if `job.annotator_id == job.qc1_reviewer_id`. |
| **QC2 ≠ Annotator and QC2 ≠ QC1** | [`backend/jobs/views.py`](../../../backend/jobs/views.py) (`assign_qc2`), [`backend/quality/views.py`](../../../backend/quality/views.py) (`_four_eyes_conflicts`, `AuditViewSet.create`, `AuditSampleViewSet._check_can_review`, `AuditSampleViewSet.assign`) | Blocks PM assignment (`400`) and auditor execution (`403 PermissionDenied`). In Task-scope `AuditViewSet.create` and `auto_assign_from_task_audit`, conflicting jobs are skipped rather than failing the whole task. |
| **Auto-suggestion excludes conflicts** | [`backend/quality/qc2.py`](../../../backend/quality/qc2.py) (`pick_auditor`) | Excludes `{job.annotator_id, job.qc1_reviewer_id}` and picks the direct `Role.QC2` user with fewest pending samples. |
| **QC1 defect attribution excludes self** | [`backend/cvat_integration/issues.py`](../../../backend/cvat_integration/issues.py) (`qc1_errors`), [`backend/cvat_integration/fpy_snapshot.py`](../../../backend/cvat_integration/fpy_snapshot.py) (`build_issue_snapshot_entries`) | Issues authored by the job's own annotator never count as QC1 defects or FPY failures. |

---

## 5. Concurrency, Locking & Timezone Conventions

### Concurrency & Locking
- **Row-level locking (`select_for_update`):**
  - `GuidelineViewSet.perform_create` locks `Project` to serialize version increments.
  - `send_alert_emails` locks `Project` briefly to claim `emailed_alert_keys` before SMTP I/O (and rolls back claimed keys on SMTP failure).
  - `MyJobAutoQcView`, `MyJobSubmitView`, `MyJobStartView`, `Qc1DecisionView`, `Qc1StartView`, and `sync._sync_one_job` lock `Job` (`select_for_update(of=("self",))` / `select_for_update()`).
- **Decoupled outbound HTTP pushes:**
  - `schedule_assignee_push` and `push_stage_quietly` execute via `transaction.on_commit(...)` after DB locks release.
  - Intentional exception: `jobs/transitions.py:move_job()` calls `client.update_job(...)` **before** mutating local `Job` state inside the transaction so a CVAT failure returns `502` without leaving VanoHub ahead of CVAT.
- **Stale-sync race guard (`cvat_integration/sync.py`):**
  - `sync_if_stale` serializes concurrent page-load requests per organization via `_sync_locks[project.pk]` (`threading.Lock`).
  - `_sync_one_job` compares `job.updated_at > fetched_at` and skips stale CVAT snapshots when VanoHub mutated the job mid-fetch.

### Timezone & Date Conventions
- Database storage is **UTC** (`TIME_ZONE = "UTC"`, `USE_TZ = True`).
- Business day boundaries (`start_of_today()`, `period_start()`, `accounts/datetime_utils.py`) default to **`Asia/Ho_Chi_Minh`** (`APP_TIME_ZONE`) or `timezone.localtime()`.
- [`backend/accounts/datetime_utils.py`](../../../backend/accounts/datetime_utils.py) provides strict RFC 3339 parsing/formatting (`parse_rfc3339_datetime`, `format_rfc3339_utc`, `RFC3339DateTimeField`) and bounded PostgreSQL int32 parsing (`parse_int_param`).
