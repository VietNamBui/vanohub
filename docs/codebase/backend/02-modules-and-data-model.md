# 02 — Backend Modules & Data Model

The backend consists of one configuration package (`config`) and seven domain apps (`accounts`, `projects`, `teams`, `jobs`, `quality`, `analytics`, `cvat_integration`) under [`backend/`](../../../backend/).

---

## 1. Entity-Relationship Overview

```mermaid
erDiagram
    User ||--o{ RoleAssignment : "has roles in orgs"
    User ||--o| CvatAccount : "links 1:1"
    User ||--o{ TeamMember : "belongs to team"
    User ||--o{ Job : "annotates or qc1_reviews"
    User ||--o{ AuditSample : "audits or reviews"
    User ||--o{ ObjectCountLog : "credited delta"
    User ||--o{ AnnotationSubmission : "submits"

    Project ||--o{ RoleAssignment : "grants"
    Project ||--o{ Team : "organizes"
    Project ||--o{ Dataset : "contains CVAT Projects"
    Project ||--o{ Batch : "contains CVAT Tasks"
    Project ||--o{ Job : "contains CVAT Jobs"
    Project ||--o{ Delivery : "tracks"
    Project ||--o{ Guideline : "versions"
    Project ||--o{ Announcement : "broadcasts"
    Project ||--o{ ActivityLog : "audits"
    Project ||--o{ ErrorCategory : "defines"
    Project ||--o{ Audit : "runs QC2"

    Dataset ||--o{ Batch : "groups"
    Dataset ||--o{ Job : "contains"
    Team ||--o{ TeamMember : "has"
    Team ||--o{ Batch : "assigned to"
    Team ||--o{ Announcement : "targeted by"

    Batch ||--o{ Job : "splits into"
    Batch ||--o{ Delivery : "delivered via"
    Batch ||--o{ Audit : "audited by"

    Job ||--o{ AnnotationSubmission : "submission rounds"
    Job ||--o{ ObjectCountLog : "object deltas"
    Job ||--o{ CvatIssue : "synced CVAT issues"
    Job ||--o{ AuditSample : "QC2 samples"
    Job ||--o{ ReviewError : "recorded errors"
    Job ||--o{ ActivityLog : "job timeline"

    Audit ||--o{ AuditSample : "contains"
    AuditSample ||--o{ ReviewError : "QC2 errors"
    ErrorCategory ||--o{ ReviewError : "categorizes RESTRICT"
```

---

## 2. Django Configuration (`backend/config/`)

| File | Responsibility |
| --- | --- |
| [`config/settings.py`](../../../backend/config/settings.py) | Loads `backend/.env`, PostgreSQL DB config, `AUTH_USER_MODEL = "accounts.User"`, DRF (`JWTAuthenticationWithLastSeen`, `SessionAuthentication`, `IsAuthenticated`, `vanohub_exception_handler`), SimpleJWT (`30m` access / `1d` refresh), Django 6.1 `MAILERS` (SMTP when `EMAIL_HOST` is set, else console), CVAT / Auto-QC / ClickHouse env settings, test-mode guard (clears external URLs and switches to `MD5PasswordHasher` under `manage.py test`), CORS, and `SecretRedactionFilter` / `RedactingFormatter` logging setup. |
| [`config/urls.py`](../../../backend/config/urls.py) | Mounts `/admin/`, `/api/health/`, `/api/auth/` (`accounts`), `/api/cvat/` (`cvat_integration`), and `/api/` (`projects`, `teams`, `jobs`, `quality`, `analytics`). |
| [`config/views.py`](../../../backend/config/views.py) | `health` — unauthenticated `GET /api/health/` PostgreSQL `SELECT 1` readiness probe (`200` / `503`, `Cache-Control: no-store`). |
| [`config/exceptions.py`](../../../backend/config/exceptions.py) | `vanohub_exception_handler`, `mark_request_logged`, and `SkipAlreadyLoggedApiResponseFilter` — structured logging for 5xx (`api.exception`) and 403/429 (`api.denied`) without altering DRF payloads or duplicating `django.request` logs. |
| [`config/wsgi.py`](../../../backend/config/wsgi.py) / [`asgi.py`](../../../backend/config/asgi.py) | Standard WSGI (used by Gunicorn in production) and ASGI entrypoints. |

---

## 3. Domain Apps Reference

### 3.1 `accounts` — Identity, RBAC & Shared Utilities

Core dependency layer (highest inbound fan-in across the backend).

#### Models ([`accounts/models.py`](../../../backend/accounts/models.py))
- **`Role(TextChoices)`:** `project_manager`, `qc2`, `qc1`, `annotator`.
- **`IMPLIED_ROLES` / `expand_roles(roles)`:** Maps `Role.PROJECT_MANAGER -> {Role.QC2}`.
- **`User(AbstractUser)`:** Adds `initial_password_encrypted` (Fernet-encrypted temp password, cleared on self-change), `last_seen_at` (throttled API activity timestamp), `notify_prefs` (`{"progress": bool, "email_digest": bool}`), and `get_project_roles(project)`.
- **`RoleAssignment`:** `(user, role, project, granted_by, created_at)` with `UniqueConstraint(fields=["user", "role", "project"], name="unique_role_per_project")`.

#### Key Modules
- [`accounts/permissions.py`](../../../backend/accounts/permissions.py) — `Cap` (16 capabilities), `CAPABILITY_ROLES`, `capabilities_for_roles`, `get_project_capabilities`, `HasProjectCapability`, `ProjectScopedViewMixin` (enforces `404` non-member isolation).
- [`accounts/authentication.py`](../../../backend/accounts/authentication.py) — `JWTAuthenticationWithLastSeen` (updates `last_seen_at` at most once per 5 minutes).
- [`accounts/credentials.py`](../../../backend/accounts/credentials.py) — Fernet `encrypt`/`decrypt` derived from `SECRET_KEY`, `generate_password`, `set_initial_password`, Vietnamese-aware `slugify_name` and `unique_username`.
- [`accounts/datetime_utils.py`](../../../backend/accounts/datetime_utils.py) — `Asia/Ho_Chi_Minh` timezone helpers, `PG_INT32_MAX`, `parse_int_param`, strict RFC 3339 `parse_rfc3339_datetime` / `format_rfc3339_utc` / `parse_query_date_range` / `RFC3339DateTimeField`.
- [`accounts/pagination.py`](../../../backend/accounts/pagination.py) — `StandardPagination` (`page_size=50`, `max_page_size=500`) and `OptionalPagination` (only paginates when `?page=` or `?page_size=` is passed).
- [`accounts/validation.py`](../../../backend/accounts/validation.py) — `validated_dict(serializer)` helper narrowing DRF `validated_data` to `dict[str, Any]`.
- [`accounts/testing.py`](../../../backend/accounts/testing.py) — Shared test fixtures (`ProjectFixture`) used across backend test modules.

#### Endpoints ([`accounts/urls.py`](../../../backend/accounts/urls.py))
| Endpoint | Methods | Auth | Handler |
| --- | --- | --- | --- |
| `/api/auth/token/` | `POST` | Public | SimpleJWT `TokenObtainPairView` |
| `/api/auth/token/refresh/` | `POST` | Public | SimpleJWT `TokenRefreshView` |
| `/api/auth/me/` | `GET`, `PATCH` | `IsAuthenticated` | `accounts.views.me` |
| `/api/auth/me/password/` | `POST` | `IsAuthenticated` | `accounts.views.change_password` |

---

### 3.2 `projects` — Organization, Data Hierarchy, Delivery & Shell APIs

#### Models ([`projects/models.py`](../../../backend/projects/models.py))
- **`Project` (UI: Organization ↔ CVAT Organization):**
  - Core: `name`, `description`, `data_type`, `created_by`, `created_at`, `updated_at`.
  - CVAT link: `cvat_org_id` (unique nullable), `cvat_org_slug`, `cvat_synced_at`.
  - Rework & QC2 Sampling: `max_rework_rounds` (default `3`), `sampling_rate` (default `20%`, validated `1..100` on model and `10..100` in serializer). Legacy columns `sampling_method` and `stratify_by` are retained in DB but unused by frame-level QC2.
  - KPI & Operational Thresholds: `kpi_annotation_target` (`400` obj/day), `kpi_qc1_target` (`8` jobs/day), `kpi_qc2_target` (`5` jobs/day), `overload_job_threshold` (`5`), `auto_lock_after_hours` (`24`), `kpi_fpy_target` (`90`), `kpi_qc1_return_max` (`8`), `kpi_qc2_pass_min` (`95`), `kpi_qc1_miss_max` (`3`), `audit_fail_error_rate` (`5`), `rework_warn_per_week` (`3`), plus nullable `quality_cl_threshold` / `defect_rate_threshold`.
  - Alerting: `notification_prefs` (JSON `{"<event>": {"app": bool, "email": bool}}`) and `emailed_alert_keys` (capped at last `2000` keys for email deduplication).
- **`Dataset` (UI: Project ↔ CVAT Project):** `project`, `name`, `description`, `status` (`DataStatus`: `active` | `locked` | `delivered`), `cvat_project_id` (unique nullable), `last_synced_at`, `deadline`, `sampling_rate_override` (`10..100`, nullable).
- **`Batch` (UI: Task ↔ CVAT Task):** `project`, `dataset`, `cvat_task_id` (unique nullable), `last_synced_at`, `name`, `status` (`DataStatus`), `deadline`, `team` (nullable FK to `teams.Team`), `assigned_at`, `priority` (`low` | `normal` | `high`), `auto_lock_overdue` (bool).
- **`Delivery`:** `project`, `batch` (`on_delete=PROTECT`), `note`, `client_feedback`, `delivered_by`, `delivered_at`.
- **`ActivityLog`:** Immutable audit/timeline event `(project, actor, action, target_type, target_id, target_label, job, before, after, note, created_at)` indexed on `(project, -created_at)`. Always written via `ActivityLog.record(...)`.
- **`Announcement`:** `project`, `sender`, `target_roles` (JSON list; empty = all roles), `target_team` (nullable FK), `content`, `created_at`.
- **`Guideline`:** Versioned Markdown guidelines `(project, version, title, content, created_by, created_at)` with `UniqueConstraint(fields=["project", "version"])`.

#### Key Modules & Commands
- [`projects/queries.py`](../../../backend/projects/queries.py) — `member_rows(project, role=None, user_ids=None)` and `_member_row()`: assembles member roles (direct + expanded), team, availability status, held job counts, today's output, primary KPI line, CVAT link status, and `has_initial_password`. Shared by `projects`, `jobs`, and `analytics`.
- [`projects/shell_views.py`](../../../backend/projects/shell_views.py) — `ProjectAlertsView` (live computed role-aware alerts for PM, Anno, QC1, QC2) and `ProjectSearchView` (role-scoped global search by project/task/job `J-xxx`/member).
- [`projects/management/commands/seed_demo.py`](../../../backend/projects/management/commands/seed_demo.py) — Dev-only (`DEBUG=True`) demo seeder creating `[DEMO] Robotaxi 3D Cuboid` and 7 demo users (`Demo@12345`).
- [`projects/management/commands/send_alert_emails.py`](../../../backend/projects/management/commands/send_alert_emails.py) — Cron command sending deduplicated email alerts to PMs with `Project` row-locking and rollback on SMTP error.

#### Endpoints ([`projects/urls.py`](../../../backend/projects/urls.py))
| Endpoint | Methods | Capability | Purpose |
| --- | --- | --- | --- |
| `/api/projects/` & `/api/projects/{id}/` | `GET` | `IsAuthenticated` (filtered to member orgs) | List/retrieve organizations with `my_roles`, `my_capabilities`, member counts |
| `.../settings/` | `GET`, `PATCH` | `view_project` / `manage_settings` | Org config (renaming org pushes `PATCH` to CVAT first) |
| `.../members/` | `GET`, `POST` | `view_project` / `manage_team` | Roster list; create new user with temp password OR add existing user (+ CVAT org invite) |
| `.../members/{uid}/` | `PATCH`, `DELETE` | `manage_team` | Update roles/team (enforces 1-team-per-org & role removal blockers); remove member & release open jobs |
| `.../members/{uid}/roles/` & `.../roles/{role}/` | `POST`, `DELETE` | `manage_team` | Grant or revoke individual grantable roles |
| `.../members/{uid}/credential/` & `.../reset-password/` | `GET`, `POST` | `manage_team` | Decrypt & audit initial password; reset non-PM password |
| `.../members/{uid}/remind-cvat/` | `POST` | `manage_team` | Email unlinked member a direct link to CVAT linking settings |
| `.../user-search/?q=` | `GET` | `manage_team` | Search active non-superuser VanoHub users (up to 500) |
| `.../permission-matrix/` | `GET` | `view_project` | Read-only dump of `CAPABILITY_ROLES` and `IMPLIED_ROLES` |
| `.../datasets/` (`/{id}/`, `labels/`, `lock/`, `unlock/`) | `GET`, `PATCH`, `POST` | `view_jobs` / `manage_data` | Sync-on-list (`sync_if_stale`), update description/deadline/override, read CVAT labels, lock/unlock |
| `.../batches/` (`/{id}/`, `lock/`, `unlock/`) | `GET`, `PATCH`, `POST` | `view_jobs`\|`manage_audits` / `manage_data` | Sync-on-list, update deadline (cascades to non-done jobs), team, priority, `auto_lock_overdue`, lock/unlock |
| `.../deliveries/` (`candidates/`, `/{id}/`) | `GET`, `POST`, `PATCH` | `manage_delivery`\|`view_dashboard` / `manage_delivery` | Check batch delivery readiness, deliver entire approved batch, edit `note`/`client_feedback` |
| `.../activity/` | `GET` | `view_activity` | Paginated (`StandardPagination`) audit log filtered by `actor`, `action`, `date_from`, `date_to` |
| `.../announcements/` | `GET`, `POST` | `view_project` / `send_announcement` | List (filtered by role & team for non-PMs) / publish announcement |
| `.../guidelines/` | `GET`, `POST` | `view_guidelines` / `manage_quality_catalog` | List versions / publish next version (atomic `Project` lock) |
| `.../cvat-sync/` | `POST` | `manage_data` | Manual full org sync (`{"count_objects": bool}`) |
| `.../my/cvat-sync/` | `POST` | `view_project` | Sync only active batches containing caller's jobs/audits |
| `.../alerts/` & `.../search/?q=` | `GET` | `view_project` | Role-scoped alert bell & topbar search |

---

### 3.3 `teams` — Teams, Capacity & Workload

#### Models ([`teams/models.py`](../../../backend/teams/models.py))
- **`Team`:** `(project, name, created_at)` with `UniqueConstraint(fields=["project", "name"])`.
- **`TeamMember`:** `(team, user, capacity=5, joined_at)` with `UniqueConstraint(fields=["team", "user"])`.
  - **1-team-per-org rule (application-enforced):** Both `TeamViewSet.{add_member, transfer}` and `ProjectMemberDetailView.patch` require removing a member from their current team before adding them to another team in the same organization.

#### Endpoints ([`teams/urls.py`](../../../backend/teams/urls.py), [`teams/views.py`](../../../backend/teams/views.py))
All under `/api/projects/{project_id}/teams/`:
- `GET /`, `GET /{id}/`, `GET /workload/?team=` — `manage_team` or `view_dashboard`. `workload` returns per-member holding/capacity, QC1 holding, due-soon (24h), and escalated counts sorted by utilization ratio.
- `POST /`, `PATCH /{id}/`, `DELETE /{id}/` — `manage_team`. Deleting a team also deletes `Announcement` rows targeted specifically to that team so they do not leak org-wide.
- `POST /{id}/add-member/`, `POST /{id}/remove-member/`, `POST /{id}/set-capacity/`, `POST /transfer/` — `manage_team`. Adding a user without any org role defaults them to `Role.ANNOTATOR`.

---

### 3.4 `jobs` — Job Execution, Data Queue & Role Workbenches

#### Models ([`jobs/models.py`](../../../backend/jobs/models.py))
- **`JobStatus` (8 states):** `pending_annotation`, `annotating`, `rework`, `pending_qc1`, `qc1_reviewing`, `pending_qc2`, `approved`, `delivered`. Grouped in `STAGE_STATUSES` (`annotation`, `qc1`, `qc2`, `done`) and `OPEN_STATUSES`.
- **`FirstQc1Result`:** `pass` | `reject` (immutable first round-0 QC1 decision for FPY).
- **`Job`:**
  - Hierarchy & actors: `project`, `dataset`, `batch`, `name`, `status`, `annotator`, `qc1_reviewer`.
  - Control flags: `deadline`, `rework_round`, `is_escalated`, `is_locked`, `frame_count`, `object_count`.
  - CVAT mirror: `cvat_job_id` (unique nullable), `cvat_task_id`, `cvat_start_frame`, `cvat_stage`, `cvat_state`, `cvat_assignee_id`, `cvat_updated_at`.
  - Timestamps: `assigned_at`, `status_changed_at`, `annotation_completed_at`, `qc1_completed_at`, `delivered_at`.
  - Auto-QC 2D state: `auto_qc_enabled`, `auto_qc_state` (`""` | `running` | `issues` | `passed` | `skipped` | `failed`), `auto_qc_runs`, `auto_qc_errors`, `auto_qc_warnings`, `auto_qc_started_at`, `auto_qc_finished_at`, `auto_qc_message`.
  - Round-0 FPY freeze: `first_qc1_result`, `first_qc1_decided_at`, `first_qc1_fpy_snapshot` (JSON).
  - Indexes: `(project, status)` and `(project, first_qc1_result)`.
  - Properties/methods: `is_overdue`, `stage`, `cvat_url()`.
- **`AnnotationSubmission`:** Per-round submission record `(job, annotator, round, submitted_at, detected_at, object_count, source)` with `UniqueConstraint(fields=["job", "round"])`.
- **`ObjectCountLog`:** Point-in-time object count snapshots `(job, annotator, counted_at, object_count, kind)` where `kind` is `work` | `submit` | `baseline` | `backfill`. Indexed on `(counted_at)` and `(job, counted_at)`.
- **`CvatIssue`:** Read-only mirror of CVAT issues `(job, cvat_issue_id [unique], frame, owner, owner_cvat_id, annotator, message, resolved, is_auto_qc, created_at)` indexed on `(annotator, created_at)`.

#### Modules & Endpoints ([`jobs/urls.py`](../../../backend/jobs/urls.py))
| Module / Endpoint | Capabilities | Responsibility |
| --- | --- | --- |
| `JobViewSet` (`.../jobs/`, `/{id}/`) | `view_jobs` | Paginated PM job list (filterable by `status`, `stage`, `pipeline`, `cvat_state`, `batch`, `dataset`, `assignee`, `escalated`, `locked`, `unassigned`, `overdue`, `search`, `ordering`); detail includes `timeline`, `history`, `steps`, `errors`, `fpy`, `participants`. |
| `JobViewSet` actions (`assign`, `deadline`, `lock`, `unlock`, `resolve-escalation`, `assign-qc2`, `bulk-assign`, `bulk-deadline`, `deliver`, `qc2-queue`, `assignee-candidates`) | `manage_jobs` | PM job mutations; `bulk-assign`/`bulk-deadline` accept 1–500 IDs atomically. |
| `JobQueueView` (`.../job-queue/`) | `view_jobs` | Stage counts + 3×3+1 `pipeline_counts()` (`jobs/pipeline.py`). |
| [`jobs/anno_views.py`](../../../backend/jobs/anno_views.py) (`.../my/jobs/`, `/{id}/`, `start/`, `submit/`, `auto-qc/`, `.../my/dashboard/`) | `annotate` | Annotator workbench scoped strictly to `annotator=request.user`; includes `bucket` (`doing`/`fix`/`submitted`), `last_return`, `auto_qc` payload, personal FPY/on-time/speed/error metrics. |
| [`jobs/qc1_views.py`](../../../backend/jobs/qc1_views.py) (`.../qc1/jobs/`, `/{id}/`, `start/`, `pass/`, `return/`, `.../qc1/dashboard/`) | `review_qc1` | QC1 workbench scoped to `qc1_reviewer=request.user`; includes `bucket` (`recheck`/`doing`/`waiting`/`done`), `Qc1DecisionView`, personal daily/on-time/missed-error metrics. |
| [`jobs/transitions.py`](../../../backend/jobs/transitions.py) | Internal helper | `start_job()` and `move_job()` — updates CVAT first (`502 CvatUnavailable` on failure) then calls `apply_cvat_job` + `schedule_assignee_push`. |
| [`jobs/submissions.py`](../../../backend/jobs/submissions.py) | Internal helper | `track_progress()`, `log_object_count()`, `record_submission()`, `credited_logs()`, `credited_objects()`. |
| [`jobs/history.py`](../../../backend/jobs/history.py) | Internal helper | `job_history()` (Vietnamese event feed) and `job_steps()` (chronological workflow step progression for `JobDrawer`). |

---

### 3.5 `quality` — Error Catalog, Frame-Level QC2 Audits & Issue Envelope Parser

#### Models ([`quality/models.py`](../../../backend/quality/models.py))
- **`ErrorCategory`:** `(project, name [unique per project], description, severity, applies_to [qc1|qc2|both], is_active, weight, auto_return)`. Soft-deactivates (`is_active=False`) on delete if referenced by any `ReviewError`.
- **`Audit`:** Groups QC2 reviews for a `Batch` (`scope`: `task` | `job`, `auditor`, `status`: `in_progress` | `completed`, `sampling_rate`, legacy fields `method`/`stratify_by`/`seed`/`eligible_count`/`eligible_job_ids`, `created_by`, `created_at`, `completed_at`).
- **`AuditSample`:** Single QC2 review pass for one job `(audit, job, frames [JSON list of CVAT task frame numbers], frame_marks [JSON map of frame -> {state, category, category_name, note}], rework_round, auditor, result [pending|pass|reject], reviewed_by, reviewed_at, comment)`.
- **`ReviewError`:** Structured error logged at QC1 or QC2 `(job, stage, rework_round, audit_sample, category [on_delete=RESTRICT], severity, location, description, reported_by, created_at)`.

#### Modules & Endpoints ([`quality/urls.py`](../../../backend/quality/urls.py))
- [`quality/qc2.py`](../../../backend/quality/qc2.py) — `qc2_candidates`, `pick_auditor`, `pick_frames` (deterministic RNG seeded by `f"{job.pk}:{job.rework_round}"`), `default_rate`, `open_audit_for`, `ensure_qc2_sample`, `auto_assign_from_task_audit`, `conclusion`, `maybe_close`.
- [`quality/issue_envelope.py`](../../../backend/quality/issue_envelope.py) — Pure parser for optional structured CVAT comment envelopes (`[CODE][severity][REF:...][FRAMES:a-b][PARAMS:k=v]`), `E1..E6` category inference, severity floor enforcement, pre-QC skipping (`should_skip_preqc`), and 16-float 3D cuboid position decoder (`decode_3d_position` -> `(clean_pos, track_id, shape_id)`). Used by `cvat_integration/fpy_snapshot.py`.
- Endpoints under `/api/projects/{project_id}/`:
  - `error-categories/` (`GET` `view_project`; writes `manage_quality_catalog`)
  - `audits/` (`GET` `manage_audits`\|`perform_audit`; `POST`, `reopen/`, `raise-rate/` `manage_audits`)
  - `audit-samples/` (`GET`, `start/`, `mark/`, `pass/`, `reject/` `perform_audit`; `assign/` `manage_audits`)
  - `audit-strategy/` (`GET` `manage_audits`)
  - `qc2/dashboard/` (`GET` `perform_audit` — [`quality/qc2_views.py`](../../../backend/quality/qc2_views.py))

---

### 3.6 `analytics` — Operational Dashboards, Quality Metrics & FPY

Has **no database models** — aggregates across `projects`, `teams`, `jobs`, `quality`, and optional ClickHouse.

| File | Responsibility |
| --- | --- |
| [`analytics/fpy.py`](../../../backend/analytics/fpy.py) | 3-level FPY & Edge Deviance (`evaluate_job_fpy`, `aggregate_fpy`) with legacy `ActivityLog` fallback for pre-migration jobs. |
| [`analytics/production.py`](../../../backend/analytics/production.py) | `held_jobs`, `output_between`, `daily_output`, `kpi_targets`, `primary_position` (`qc2 > qc1 > anno`), `member_status`, `kpi_line`. |
| [`analytics/metrics.py`](../../../backend/analytics/metrics.py) | `quality_summary`, `daily_quality`, `error_counts`, `severity_counts`, `people_quality` (Anno return rate, QC1 miss rate, trend). |
| [`analytics/working_time.py`](../../../backend/analytics/working_time.py) | Read-only ClickHouse `send:working_time` query (`anno_speed` -> objects/hour per annotator and org-wide). |
| [`analytics/ops_views.py`](../../../backend/analytics/ops_views.py) | Active UI endpoints: `dashboard/`, `dashboard/analysis/`, `dashboard/leaderboard/?days=1\|3\|7\|30`, `quality/overview/`, `quality/people/`, `members/{uid}/detail/`. |
| [`analytics/views.py`](../../../backend/analytics/views.py) | Summary endpoints retained for compatibility: `overview/`, `team-ranking/`, `member-performance/`, `qc2-summary/`. |

---

### 3.7 `cvat_integration` — CVAT Adapter & Sync Engine

Covered in detail in [04 — CVAT, Auto-QC & ClickHouse Integration](./04-cvat-autoqc-and-clickhouse.md).

- **Model ([`cvat_integration/models.py`](../../../backend/cvat_integration/models.py)):** `CvatAccount` — 1:1 link `(user, cvat_user_id [unique], cvat_username, linked_at)`. User PATs are never stored.
- **Endpoints ([`cvat_integration/urls.py`](../../../backend/cvat_integration/urls.py)):**
  - `GET /api/cvat/status/` — connectivity & CVAT version check (`IsAuthenticated`).
  - `GET / POST / DELETE /api/cvat/link/` — self-service PAT verification, linking, and unlinking.
  - `POST /api/cvat/sync-organizations/` — pull CVAT orgs and memberships into VanoHub.
  - `POST /api/cvat/organizations/` — PM-only creation of a new CVAT org + VanoHub `Project` (requires linked `CvatAccount`).
- **Management command:** `manage.py sync_cvat [--count-objects]`.
