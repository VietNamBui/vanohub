# 04 — Backend CVAT, Auto-QC & ClickHouse Integration

External service adapters live under [`backend/cvat_integration/`](../../../backend/cvat_integration/) and [`backend/analytics/working_time.py`](../../../backend/analytics/working_time.py).

---

## 1. Integration Surface Summary

| External System | Protocol & Auth | Direction | Live Modules |
| --- | --- | --- | --- |
| **CVAT REST API** (`CVAT_URL`) | HTTP(S) JSON via `requests.Session` (`Bearer <CVAT_ACCESS_TOKEN>` or Basic Auth, `allow_redirects=False`) | **Read + Controlled Write** (read orgs/projects/tasks/jobs/labels/annotations/meta/issues/comments/users; write job `assignee`, job `stage`/`state`, org create/rename, org `worker`/`maintainer` invitations) | `client.py`, `sync.py`, `workflow.py`, `assignee.py`, `membership.py`, `issues.py`, `fpy_snapshot.py`, `views.py` |
| **cvat-auto-qc** (`AUTO_QC_URL`, optional) | HTTP JSON (`POST /webhook` with `X-Signature-256: sha256=<HMAC>` + `GET /qc-api/status`, `allow_redirects=False`) | **Trigger + Poll** | `auto_qc.py` |
| **CVAT ClickHouse** (`CLICKHOUSE_URL`, optional) | HTTP POST SQL with `readonly=1` and optional Basic Auth | **Strictly Read-Only** (`SELECT` from `{db}.events` where `scope = 'send:working_time'`) | `analytics/working_time.py` |

Under `manage.py test`, [`backend/config/settings.py`](../../../backend/config/settings.py) forcibly clears `CVAT_URL`, `AUTO_QC_URL`, and `CLICKHOUSE_URL` to `""` so tests never touch live external servers.

---

## 2. `CvatClient` HTTP Adapter ([`backend/cvat_integration/client.py`](../../../backend/cvat_integration/client.py))

`CvatClient` isolates raw CVAT HTTP calls so tests can swap in fake clients without mocking business rules:

- **Configuration:** Reads `CVAT_URL`, optional `CVAT_HOST_HEADER` (injected as `Host` header when CVAT sits behind Traefik on `127.0.0.1:8080` expecting `localhost:8080`), and credentials (`CVAT_ACCESS_TOKEN` as `Bearer`, or fallback `CVAT_USERNAME`/`CVAT_PASSWORD`).
- **Context manager:** `with CvatClient() as client:` closes its `requests.Session`.
- **Redirect & error handling (`_request`):**
  - Always sets `allow_redirects=False`.
  - Raises `CvatError` on transport/HTTP errors (`CvatNotFoundError` for `404`).
  - `sanitize_cvat_gateway_error(exc)` strips URLs (`[CVAT]`) and secret patterns (`[REDACTED]`) before surfacing `502` responses.
- **Pagination (`_get_all`):** Pages through `page=1, 2, ...` with `page_size=100` until `next` is falsy.
- **Wrapped CVAT endpoints:**
  - Read: `server/about`, `organizations`, `memberships?org_id=`, `users/{id}`, `users/self`, `projects`, `projects?org_id=`, `projects/{id}`, `tasks?project_id=`, `labels?project_id=`, `tasks/{id}`, `jobs?task_id=`, `jobs?org=`, `jobs/{id}/annotations`, `jobs/{id}/data/meta`, `issues?job_id=`, `issues?org=`, `comments?issue_id=`, `comments?org=`.
  - Write: `PATCH jobs/{id}` (`set_job_assignee`, `update_job`), `POST invitations?org=<slug>` (`invite_to_org`), `POST organizations` (`create_organization`), `PATCH organizations/{id}` (`update_organization`).

---

## 3. Account Linking & Organization Membership

### One-Shot PAT Linking ([`backend/cvat_integration/views.py`](../../../backend/cvat_integration/views.py))
- `POST /api/cvat/link/ {"token": "<CVAT PAT>"}`:
  1. Verifies token via `CvatClient(token=token, timeout=10).get_self()`.
  2. Rejects duplicate links if that `cvat_user_id` belongs to another VanoHub user (`CvatAccount.cvat_user_id` is `unique=True`).
  3. Persists only `cvat_user_id` and `cvat_username` in `CvatAccount` — **the PAT is immediately discarded**.
  4. Logs `ActivityLog(action="cvat.link")` in all orgs the user belongs to.
  5. Pushes assignees for jobs already held by the user (`_sync_held_jobs`), calls `sync_organizations_quietly(user)`, and calls `ensure_user_in_orgs(user)`.
- `DELETE /api/cvat/link/`: deletes `CvatAccount`, logs `cvat.unlink`, and clears CVAT assignees on held jobs.

### Organization Creation & Membership Safety Net (`views.py`, `sync.py`, `membership.py`)
- **`sync_organizations()`:** Pulls CVAT organizations and active memberships. A VanoHub `Project` is created only once at least one CVAT `owner`/`maintainer` has linked their VanoHub account (else recorded in `waiting`). Linked `owner`/`maintainer` accounts receive `Role.PROJECT_MANAGER`; other linked members default to `Role.ANNOTATOR` if they have no roles yet. New VanoHub orgs automatically trigger `sync_organization()`.
- **`POST /api/cvat/organizations/`:** PM-only (requires existing `PM` role + linked `CvatAccount`). Creates the CVAT org (unique ≤14-char slug), invites creator as `maintainer` (requires email on CVAT profile), and creates the VanoHub `Project` + `RoleAssignment(PROJECT_MANAGER)`.
- **Auto-Invite Safety Net ([`backend/cvat_integration/membership.py`](../../../backend/cvat_integration/membership.py)):** `OrgMembers.ensure()` invites linked VanoHub members into the CVAT org as `role="worker"` via `POST /api/invitations?org=<slug>` on member add, account link, assignee push, and full org sync. Requires the CVAT profile to have an `email` set; otherwise returns a warning. Additive only (VanoHub removal does not remove from CVAT).

---

## 4. Synchronization Pipeline ([`backend/cvat_integration/sync.py`](../../../backend/cvat_integration/sync.py))

```mermaid
sequenceDiagram
    participant View as VanoHub Read View
    participant Lock as Per-Org Sync Lock
    participant Sync as sync_if_stale()
    participant CVAT as CVAT REST API
    participant DB as PostgreSQL

    View->>Lock: acquire _sync_locks[project.pk]
    Lock->>Sync: check cvat_synced_at and _quick_synced_at
    alt Last full sync >= 120s ago (or never synced)
        Sync->>CVAT: list_org_projects -> list_project_tasks -> list_task_jobs
        Sync->>DB: upsert Dataset, Batch, Job + apply_cvat_job + track_progress
        Sync->>DB: lock_overdue_jobs()
        Sync->>CVAT: push_assignees() + ensure_org_members() + sync_issues()
        Sync->>AutoQC: auto_qc.poll()
    else Last quick sync >= 3s ago
        Sync->>CVAT: GET /api/jobs?org=<slug> (single paginated call)
        alt Unknown CVAT job detected
            Sync->>Sync: fallback to full sync_organization()
        else All jobs known
            Sync->>DB: diff (stage, state, assignee, frames, updated_date) -> _sync_one_job()
            Sync->>AutoQC: auto_qc.poll()
            Sync->>CVAT: push_assignees() for changed jobs
        end
    else Within 3s debounce window
        Sync-->>View: no-op (use cached DB rows)
    end
```

### Key Safeguards in `sync.py`
1. **Per-org concurrency lock (`_sync_locks`):** Serializes concurrent page-load requests per organization.
2. **Stale-read guard (`fetched_at`):** `_sync_one_job` locks the `Job` row with `select_for_update(of=("self",))` and skips the CVAT payload if `job.updated_at > fetched_at`.
3. **Annotation jobs only:** Ignores CVAT jobs where `type != "annotation"` (Ground Truth / consensus).
4. **Live object progress (`jobs/submissions.py:track_progress`):** Whenever CVAT's `updated_date` changes on an annotation-stage job, counts objects and logs an `ObjectCountLog` row.
5. **Per-job transactions:** `sync_organization` commits per-job rather than wrapping the whole org sync in one giant transaction, avoiding rollback mismatch after CVAT stage writes.
6. **Batch-scoped sync (`sync_batch`):** Used by `POST /api/projects/{id}/my/cvat-sync/` for worker-triggered refresh of active batches they participate in.

---

## 5. Outbound Assignee Push ([`backend/cvat_integration/assignee.py`](../../../backend/cvat_integration/assignee.py))

| `Job.status` / Flag | Authoritative Holder (`current_holder`) | CVAT `assignee` Pushed |
| --- | --- | --- |
| `approved` or `delivered` | `_NOT_MANAGED` | Untouched |
| `is_locked == True` | `None` | Cleared (`null`) |
| `pending_annotation`, `annotating`, `rework` | `job.annotator` | `annotator.cvat_account.cvat_user_id` (or `null` if unlinked/unassigned) |
| `pending_qc1`, `qc1_reviewing` | `job.qc1_reviewer` | `qc1_reviewer.cvat_account.cvat_user_id` (or `null` if unlinked/unassigned) |
| `pending_qc2` | `AuditSample(result="pending").auditor` | `auditor.cvat_account.cvat_user_id` (or `null` if unassigned/unlinked) |

- `schedule_assignee_push(job_ids)` executes `push_assignees_quietly(ids)` inside `transaction.on_commit(...)`.
- Before `PATCH /api/jobs/{id}`, `push_assignees()` ensures CVAT org membership via `OrgMembers.ensure()`.

---

## 6. Issues Sync & Round-0 Immutable FPY Snapshot

### Read-Only `CvatIssue` Sync ([`backend/cvat_integration/issues.py`](../../../backend/cvat_integration/issues.py))
- Runs during `sync_organization()` (and immediately after Auto-QC finds issues) with 2 org-scoped CVAT requests (`issues?org=<slug>`, `comments?org=<slug>`).
- Stores each issue's earliest comment in `CvatIssue.message`, flags bot issues (`owner.username == settings.AUTO_QC_BOT`, `is_auto_qc=True`), pins newly seen issues to the current `job.annotator_id`, and deletes `CvatIssue` rows removed from CVAT.
- `qc1_errors(project, annotator, since)` counts non-bot issues written by `Role.QC1` users (excluding the annotator).

### Immutable Round-0 FPY Snapshot ([`backend/cvat_integration/fpy_snapshot.py`](../../../backend/cvat_integration/fpy_snapshot.py) & [`backend/quality/issue_envelope.py`](../../../backend/quality/issue_envelope.py))
`capture_first_qc1_snapshot(job, result, ...)` executes **once** at round 0 (`rework_round == 0` and `first_qc1_result == ""`) from both `Qc1DecisionView` and `workflow.py`:
1. Freezes `Job.first_qc1_result` (`pass` | `reject`) and `Job.first_qc1_decided_at`.
2. Fetches `annotations` (`tracks`, `shapes`) and `data/meta` (`start_frame`, `stop_frame`, `frame_filter` step, `deleted_frames`, `included_frames`), compressing active spans via `extract_active_frame_spans`.
3. On round-0 `REJECT`, fetches job `issues` and earliest `comments`, parses optional structured envelopes (`parse_envelope`: `[CODE][severity][REF:...][FRAMES:a-b][PARAMS:verdict=edge;sub_code=...]`) and 16-float 3D cuboid positions (`decode_3d_position` extracting `track_id` from slot `10` or `shape_id` from slot `11`, encoding `id + 1`).
4. Filters out Auto-QC/pre-QC issues (`AUTO_QC_BOT`, `[AUTO-QC]`, `should_skip_preqc`), self-authored annotator issues, unlinked owners, and non-QC1 authors.
5. Writes the immutable JSON payload into `Job.first_qc1_fpy_snapshot` (`version: 1`) and records `ActivityLog(action="job.first_qc1_snapshot")`.

---

## 7. Auto-QC 2D Sidecar & ClickHouse Working Time

### Auto-QC 2D ([`backend/cvat_integration/auto_qc.py`](../../../backend/cvat_integration/auto_qc.py))
Annotator-only self-check (excluded from KPIs, FPY, QC1 errors, and `rework_round`):
1. Annotator toggles `Job.auto_qc_enabled` via `POST .../my/jobs/{id}/auto-qc/` (while in annotation, unlocked, and not `running`).
2. When Anno marks `annotation · completed` on CVAT with `holds_annotation(job)` true, `workflow.py` holds the job and calls `auto_qc.trigger(job)` → `POST {AUTO_QC_URL}/webhook` signed with `X-Signature-256: sha256=<HMAC-SHA256(AUTO_QC_SECRET, body)>`. On failure, falls through to QC1.
3. On sync, `auto_qc.poll()` queries `GET {AUTO_QC_URL}/qc-api/status?jobs=<ids>`:
   - `done` with errors/warnings → `auto_qc_state = "issues"`, sets CVAT `state = "rejected"` (no rework increment), calls `sync_issues()`.
   - `done` clean (`passed`), `skipped`, `failed`, or timed out (> `AUTO_QC_TIMEOUT_MINUTES`, default `10`) → calls `workflow.pass_annotation_to_qc1()`.

### ClickHouse Working Time ([`backend/analytics/working_time.py`](../../../backend/analytics/working_time.py))
- Active only when `CLICKHOUSE_URL` is non-empty (returns `None` otherwise).
- Sends parameterized `POST` SQL with `readonly=1` querying `sum(duration) AS ms` from `{CLICKHOUSE_DB}.events` where `scope = 'send:working_time'`.
- Strictly attributes durations matching `(cvat_job_id, job.annotator.cvat_account.cvat_user_id)` so QC review time never inflates annotator speed, returning `per_hour: None` when `hours < 1 minute`.
