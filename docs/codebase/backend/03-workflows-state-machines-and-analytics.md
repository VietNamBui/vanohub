# 03 — Backend Workflows, State Machines & Analytics

This guide traces how jobs transition from annotation to delivery, how QC2 frame-level audits work, how timelines and live alerts are derived, and how KPI, object delta, and FPY formulas are computed.

---

## 1. Job Lifecycle & CVAT Stage/State Machine

### State Machine Diagram

```mermaid
stateDiagram-v2
    [*] --> pending_annotation: CVAT sync (annotation / new)

    pending_annotation --> annotating: Open CVAT (in progress)
    rework --> annotating: Open CVAT (in progress)

    annotating --> pending_qc1: Anno completed (or Auto-QC passed/skipped/failed)
    pending_annotation --> pending_qc1: Anno completed directly
    rework --> pending_qc1: Anno resubmits (completed)

    annotating --> annotating: Auto-QC finds issues (annotation / rejected, NO rework increment)

    pending_qc1 --> qc1_reviewing: QC1 opens CVAT (validation / in progress)
    pending_qc1 --> pending_qc2: QC1 completed (round-0 FPY snapshot frozen)
    qc1_reviewing --> pending_qc2: QC1 completed (round-0 FPY snapshot frozen)
    pending_qc1 --> rework: QC1 rejected (rework_round++, round-0 FPY snapshot)
    qc1_reviewing --> rework: QC1 rejected (rework_round++, round-0 FPY snapshot)

    pending_qc2 --> approved: QC2 completed -> CVAT acceptance / completed
    pending_qc2 --> rework: QC2 rejected -> annotation / rejected (rework_round++)
    pending_qc2 --> pending_qc1: QC2 reject with to="qc1" (API only -> validation / new)

    approved --> delivered: PM Deliver (VanoHub only, terminal)
    delivered --> [*]
```

### Why QC1 and QC2 Share CVAT's `validation` Stage
In [`backend/cvat_integration/workflow.py`](../../../backend/cvat_integration/workflow.py), both QC1 and QC2 run inside CVAT stage **`validation`** because stock CVAT only permits opening review issues during `validation`. VanoHub disambiguates which phase a `validation` job is in via `Job.status`:
- `JobStatus.PENDING_QC1` / `JobStatus.QC1_REVIEWING` → **QC1 phase**.
- `JobStatus.PENDING_QC2` (or `qc2_phase=True` during `Qc1DecisionView`) → **QC2 phase**.
- Legacy CVAT jobs already in `acceptance · new` or `acceptance · in progress` still map to `PENDING_QC2` for backward compatibility.

### CVAT ↔ VanoHub Auto-Advance Rules (`workflow.py:apply_cvat_job`)

| Current Phase | Observed CVAT `(stage, state)` | VanoHub Pushes to CVAT | Resulting `Job.status` | Side Effects |
| --- | --- | --- | --- | --- |
| Annotation (Auto-QC **off**) | `("annotation", "completed")` | `("validation", "new")` | `pending_qc1` | Sets `annotation_completed_at`, counts objects, calls `record_submission()`, pushes assignee → QC1 |
| Annotation (Auto-QC **on**) | `("annotation", "completed")` | *(Held in `annotation`)* | Unchanged | Triggers `auto_qc.trigger()` → `auto_qc_state="running"`. Later `auto_qc.poll()` either rejects back to Anno (no rework increment) or calls `pass_annotation_to_qc1()` |
| QC1 (`pending_qc1` / `qc1_reviewing`) | `("validation", "completed")` *(or `acceptance` non-rejected)* | `("validation", "new")` | `pending_qc2` | Captures round-0 `first_qc1_fpy_snapshot` (`PASS`), sets `qc1_completed_at`, calls `auto_assign_from_task_audit()`, pushes assignee → QC2 (or clears if unassigned) |
| QC1 | `("validation", "rejected")` | `("annotation", "rejected")` | `rework` | Captures round-0 `first_qc1_fpy_snapshot` (`REJECT`), writes `BASELINE` `ObjectCountLog` (`annotator=None`), increments `rework_round` (sets `is_escalated` if `> max_rework_rounds`), pushes assignee → Anno |
| QC2 (`pending_qc2`) | `("validation", "completed")` *(or `acceptance` non-rejected)* | `("acceptance", "completed")` | `approved` | Closes pending `AuditSample` as `pass`, calls `maybe_close(audit)` |
| QC2 (`pending_qc2`) | `("validation", "rejected")` or `("acceptance", "rejected")` | `("annotation", "rejected")` | `rework` | Closes pending `AuditSample` as `reject`, calls `maybe_close(audit)`, writes `BASELINE` `ObjectCountLog`, increments `rework_round` (and `is_escalated` check), pushes assignee → Anno |
| Any (`delivered`) | Any | *(No status change)* | `delivered` | Terminal in VanoHub; only mirror fields `cvat_stage`/`cvat_state` update |

### CVAT-Driven UI vs VanoHub API Transition Endpoints
- **CVAT-driven live UI:** Workers click **"Mở CVAT"**, calling `POST .../start/` (`start_job()` moves `new`/`rejected` → `in progress`), then complete or reject on CVAT; VanoHub syncs state back automatically.
- **VanoHub API transition endpoints (retained for API/tests):**
  - `POST .../my/jobs/{id}/submit/` (`MyJobSubmitView`) → `move_job(..., "validation", "new")`.
  - `POST .../qc1/jobs/{id}/pass/` & `.../return/` (`Qc1DecisionView`) → `move_job(...)`, recording `ReviewError` on return.
  - `POST .../audit-samples/{id}/pass/` & `.../reject/` (`AuditSampleViewSet`) → updates `AuditSample` & `Job`, calls `push_stage_quietly(...)` on commit (`to="anno"` → `annotation·rejected`; `to="qc1"` → `validation·new`).

---

## 2. Pipeline & Role Queue Buckets

### Data Queue 3×3+1 Pipeline ([`backend/jobs/pipeline.py`](../../../backend/jobs/pipeline.py))
Exposed via `GET .../job-queue/` and used as `?pipeline=<key>` filter on `GET .../jobs/`:

| Stage | `unassigned` (*Chưa assign*) | `waiting` (*Chưa bắt đầu*) | `doing` (*Đang làm*) |
| --- | --- | --- | --- |
| **`anno`** | Annotation status + `annotator IS NULL` | `pending_annotation` or `rework` + `annotator IS NOT NULL` | `annotating` + `annotator IS NOT NULL` |
| **`qc1`** | QC1 status + `qc1_reviewer IS NULL` | `pending_qc1` + `qc1_reviewer IS NOT NULL` | `qc1_reviewing` + `qc1_reviewer IS NOT NULL` |
| **`qc2`** | `pending_qc2` + no pending assigned `AuditSample` in an open `Audit` | `pending_qc2` + assigned pending sample + `cvat_state != "in progress"` | `pending_qc2` + assigned pending sample + `cvat_state == "in progress"` |
| **`done`** | *(Single combined bucket: `approved` or `delivered`)* | | |

### Personal Workbench Buckets
- **Annotator (`MyJobsView`, [`backend/jobs/anno_views.py`](../../../backend/jobs/anno_views.py)):** `fix` (annotation status + `rework_round > 0`), `doing` (annotation status + `rework_round == 0`), `submitted` (past annotation), plus `autoqc` count (`auto_qc_state in ("running", "issues")` while in annotation).
- **QC1 (`Qc1JobsView`, [`backend/jobs/qc1_views.py`](../../../backend/jobs/qc1_views.py)):** `recheck` (QC1 status + `rework_round > 0`), `doing` (`qc1_reviewing` + `rework_round == 0`), `waiting` (`pending_qc1` + `rework_round == 0`), and `done` (jobs in reviewer's `decision_logs()` no longer in QC1).

---

## 3. QC2 Frame-Level Audit Workflow ([`backend/quality/qc2.py`](../../../backend/quality/qc2.py))

1. **Entering QC2:** Every job passing QC1 enters `pending_qc2`.
   - If its `Batch` already has an `in_progress` **Task-scope `Audit`** with an `auditor` free of four-eyes conflicts, `auto_assign_from_task_audit(job)` immediately creates a pending `AuditSample`.
   - Otherwise, the job waits in `GET .../jobs/qc2-queue/`.
2. **Assigning QC2 (two PM paths):**
   - **Per-job ("Giao QC2"):** `POST .../jobs/{id}/assign-qc2/ {"auditor": uid}` calls `ensure_qc2_sample()`, reusing an open Task-scope audit or auto-creating a Job-scope `Audit` at `default_rate(batch)` (`dataset.sampling_rate_override or project.sampling_rate`).
   - **Bulk Audit creation ("Tạo audit"):** `POST .../audits/` supports `scope="task"` (multiple tasks, auto-assigning current and future `pending_qc2` jobs, skipping four-eyes conflicts) or `scope="job"` (explicit `pending_qc2` jobs, replacing any existing pending sample with the new rate/auditor).
3. **Deterministic Frame Sampling (`pick_frames(job, rate)`):**
   - Computes `count = min(total, max(1, ceil(total * rate / 100)))` where `total = max(job.frame_count, 1)`.
   - Seeds `random.Random(f"{job.pk}:{job.rework_round}")` and adds `job.cvat_start_frame` so auditor reassignment never changes sampled frames, while a subsequent rework round draws a new sample.
4. **Frame Marking (`POST .../audit-samples/{id}/mark/`):**
   - Records per-frame status in `AuditSample.frame_marks` (`ok`, `error` with active `ErrorCategory` + note, or `none` to clear) without concluding the job. Progress is computed by `qc2_views.py:frame_progress`.
5. **Audit Verdict & Auto-Close (`conclusion()`, `maybe_close()`):**
   - `error_rate = round(rejected * 100 / judged, 1)`; `verdict = "pass"` if `error_rate <= project.audit_fail_error_rate` else `"fail"`.
   - `maybe_close(audit)` sets `Audit.status = "completed"` when ≥1 sample exists, zero `pending` samples remain, and (for `scope="task"`) zero batch jobs remain outside `{approved, delivered}`.
   - PMs can reopen (`POST .../audits/{id}/reopen/`) or bump sampling rate by `+10%` capped at `100%` (`POST .../audits/{id}/raise-rate/`).

---

## 4. Locking, Escalations & Customer Delivery

### Dataset, Batch & Overdue Job Locking
- **Dataset / Batch lock (`POST .../lock/`, `.../unlock/`):** Toggles `DataStatus.ACTIVE ↔ LOCKED` (cannot change `DELIVERED`). `jobs/views.py:ensure_editable()` rejects PM mutations when `batch.status != ACTIVE`, `dataset.status != ACTIVE`, or `job.status == DELIVERED`.
- **Deadline cascade:** Updating `Batch.deadline` cascades to all non-`APPROVED`, non-`DELIVERED` jobs in that batch.
- **Overdue auto-lock (`workflow.py:lock_overdue_jobs`):** During `sync_organization`, unlocked annotation/QC1 jobs in batches with `auto_lock_overdue=True` whose `deadline < now - project.auto_lock_after_hours` become `is_locked=True` and are unassigned on CVAT (`current_holder` returns `None`).
- **Unlock via reassignment:** `assign_job(..., allow_locked=True)` unlocks the job when PM reassigns it.

### Escalations
- Entering `REWORK` increments `rework_round`. When `rework_round > project.max_rework_rounds`, `is_escalated` becomes `True`.
- `POST .../jobs/{id}/resolve-escalation/` optionally reassigns `annotator`, clears `is_escalated = False`, and resets `rework_round = 0` while preserving `ActivityLog` and `ReviewError` history.

### Customer Delivery (Two Endpoints)
1. **Job-level delivery (`POST .../jobs/deliver/`):** Accepts `{"ids": [...]}` (all `APPROVED`), marks jobs `DELIVERED` (`delivered_at = now`), creates one `Delivery` row per affected `Batch`, and if no non-`DELIVERED` jobs remain in a batch, sets `Batch.status = DELIVERED` and closes its `in_progress` audits.
2. **Batch-level delivery (`POST .../deliveries/`):** Requires active non-`DELIVERED` batch, ≥1 job, all jobs `APPROVED`, and zero pending `AuditSample`s; atomically creates `Delivery`, marks batch and all jobs `DELIVERED`, and closes `in_progress` audits.

---

## 5. Activity Trail, Timelines & Computed Alerts

- **`ActivityLog` (`projects/models.py`):** Immutable audit log recorded on every state transition, assignment, lock, settings change, member action, audit action, announcement, and guideline publish.
- **Job Histories ([`backend/jobs/history.py`](../../../backend/jobs/history.py)):**
  - `job_history(job)` — reverse-chronological Vietnamese summary feed.
  - `job_steps(job)` — chronological stepper (`done` / `returned` / `removed` / `current` / `todo`) pairing rejection logs with `ReviewError` categories logged within ±1 hour.
- **Live Alert Bell (`ProjectAlertsView` in [`backend/projects/shell_views.py`](../../../backend/projects/shell_views.py)):**
  - Computed dynamically (up to 40 deduplicated items with deterministic `key`s):
    - **PM (`compute_alerts`):** `overdue`, `due_soon` (<24h), `rework` (`>= max_rework_rounds`), `ready` (all batch jobs approved/delivered), `audit` / `audit_fail` (last 7d), `cvat_unlinked`, `overload` (`held >= overload_job_threshold`), `new_task` (created in last 3d with 0 assigned jobs). Filtered by `Project.notification_prefs` and user's `notify_prefs.progress`.
    - **Annotator / QC1 / QC2:** personal `assigned`/`qc1_new`/`audit`, `rework`, `due_soon`, `overdue`.
- **PM Email Digest (`manage.py send_alert_emails`):** Filters `compute_alerts` by `email=True` events (defaults: `overdue`, `rework`, `audit_fail`), claims alert keys into `Project.emailed_alert_keys` (last 2000) under a `Project` row lock, sends email to PMs with non-empty `email`, and rolls back keys on SMTP failure.

---

## 6. KPI, Production & 3-Level FPY Formulas

### Incremental Object Output ([`backend/jobs/submissions.py`](../../../backend/jobs/submissions.py), [`backend/analytics/production.py`](../../../backend/analytics/production.py))
- Every object is credited **once**, on the day it appears, updated whenever CVAT's `updated_date` changes during annotation:
  - `credited_logs(project, start, end)` subtracts the immediately preceding `ObjectCountLog.object_count` of the same job (`delta = current - previous`) for logs where `annotator IS NOT NULL`.
  - When QC1/QC2 rejects a job (or on first sight of an in-progress job), VanoHub inserts a `BASELINE` log with `annotator=None` so QC object edits never credit or penalize the annotator.
- Daily KPI targets (`production.py`):
  - **Annotator:** `sum(credited)` objects vs `Project.kpi_annotation_target` (`400`).
  - **QC1:** jobs with `qc1_completed_at` in window vs `Project.kpi_qc1_target` (`8`).
  - **QC2:** `AuditSample`s with `reviewed_at` in window vs `Project.kpi_qc2_target` (`5`).
- **Primary position (multi-role):** `qc2 > qc1 > anno` (`PRIMARY_ORDER`).
- **Member status:** `offline` if `last_seen_at` is null or `> 24h` old; else `overloaded` if `held_total >= overload_job_threshold`; else `onboard`.

### 3-Level First Pass Yield (FPY) & Edge Deviance ([`backend/analytics/fpy.py`](../../../backend/analytics/fpy.py))
Measured strictly from the **immutable round-0 QC1 decision** (`Job.first_qc1_result`, `Job.first_qc1_decided_at`, `Job.first_qc1_fpy_snapshot`), with fallback to the earliest QC1 `ActivityLog` transition for pre-migration jobs:

1. **Level 1 — Per-Track / Per-Shape Frame FPY (within one Job):**
   - Active frames come from round-0 `annotations` + `meta` (`frame_filter` step, `deleted_frames`, `included_frames`, `outside` keyframes).
   - `F_fail`: active frames hit by any valid QC1 issue with `verdict == "fail"`.
   - `F_edge`: active frames hit by `verdict == "edge"` minus `F_fail` (`fail` takes precedence).
   - `FPY(track) = (F_total - F_fail - F_edge) / F_total × 100%`
   - `Edge Deviance(track) = F_edge / F_total × 100%`
2. **Level 2 — Job / Batch / Dataset / Project Track FPY (`CL14` micro-average):**
   - Entities are classified `fail` (any fail issue), `edge` (only edge issues), or `pass` (none).
   - Missing-object issues (`eff_code == "EXI-MISS"` with no `track_id`/`shape_id`) add `T_missing` to failures and denominator:
   - `Denominator = T_r0 + T_missing`
   - `FPY_track = T_pass / (T_r0 + T_missing) × 100%`
   - `Edge Deviance_track = T_edge / (T_r0 + T_missing) × 100%`
   - Batch, Dataset, and Project rollups sum numerators and denominators (**micro-average**).
3. **Level 3 — Job-Level FPY (`CL01`):**
   - `passed`: `first_qc1_result == "pass"`.
   - `edge_only`: `first_qc1_result == "reject"` with ≥1 valid QC1 issue and **all** issues having `verdict == "edge"` (none missing-object).
   - `failed`: all other round-0 rejects.
   - `FPY_job = passed / (passed + edge_only + failed) × 100%`
   - `Edge Deviance_job = edge_only / (passed + edge_only + failed) × 100%`

### Quality & Speed Metrics ([`backend/analytics/metrics.py`](../../../backend/analytics/metrics.py), [`backend/analytics/working_time.py`](../../../backend/analytics/working_time.py))
- **QC1 Return Rate:** `qc1_returned / (qc1_passed + qc1_returned) × 100%`.
- **QC2 Audit Pass Rate:** `qc2_passed / (qc2_passed + qc2_rejected) × 100%`.
- **QC1 Miss Rate:** `qc2_rejected / (qc2_passed + qc2_rejected) × 100%`.
- **Annotator Return Rate (`people_quality`):** `rework_events / anno_submissions × 100%`.
- **Annotator Speed (`object / hour`):** `credited_objects / active_cvat_hours` (where `active_cvat_hours` sums ClickHouse `send:working_time` durations strictly matching `(cvat_job_id, annotator_cvat_user_id)` and requires `hours >= 1 minute`).
- **Pending-Definition Metrics (`analytics/views.py`):** `quality_cl`, `defect_error_rate`, `estimated_completion`, `error_percent_in_job`, and `audit_speed` explicitly return `value: null` with `status: "pending_definition"`.
