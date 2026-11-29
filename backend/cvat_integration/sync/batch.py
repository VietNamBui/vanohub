"""Task/Batch-level CVAT import, status sync, and Dataset label inspection."""

from __future__ import annotations

import time
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from accounts.models import Role, RoleAssignment
from jobs.models import Job, JobStatus
from projects.models import Batch, Dataset, DataStatus
from quality.issues import CvatIssueSnapshot

from ..assignee import _close_quietly, schedule_assignee_push
from ..client import CvatNotFoundError
from ..schemas import CvatImportResult, CvatJobPayload, CvatSyncResult
from .assignment import build_assignee_sync_context, reconcile_inbound_assignee
from .common import (
    _DEFAULT_SYNC_TIMEOUT_SECONDS,
    _SYNC_ORG_LOCK_NS,
    _is_annotation_job,
    _linked_users,
    _mark_batch_source_missing,
    _maybe_notify_batch_ready_for_qc2,
    _parse_job,
    _parse_task,
    _sync_pkg,
)
from .objects import _count_job_objects_safe, _prefetch_job_issues, _should_prefetch_issues, _sync_checked_sample_counts
from .state import _apply_cvat_state, _ensure_qc2_sample_and_notify, _sync_single_remote_job


def _prefetch_batch_issues(
    cvat_jobs: list[CvatJobPayload],
    existing_jobs_qs: Any,
    client: Any,
) -> dict[int, tuple[CvatIssueSnapshot | None, str | None]]:
    sync_deadline = float(getattr(settings, "CVAT_SYNC_TIMEOUT_SECONDS", _DEFAULT_SYNC_TIMEOUT_SECONDS))
    started = time.monotonic()
    existing_by_cvat = {
        j.cvat_job_id: j
        for j in existing_jobs_qs.select_related("project", "batch", "dataset").filter(cvat_job_id__isnull=False)
        if j.cvat_job_id is not None
    }
    prefetched: dict[int, tuple[CvatIssueSnapshot | None, str | None]] = {}
    for cvat_job in cvat_jobs:
        if _should_prefetch_issues(cvat_job, existing_by_cvat.get(cvat_job.id)):
            prefetched[cvat_job.id] = _prefetch_job_issues(
                cvat_job,
                client,
                started=started,
                sync_deadline=sync_deadline,
            )
    return prefetched


def import_task_jobs(batch: Batch, task_id: int, actor: Any, client: Any = None) -> dict[str, Any]:
    """Tạo Job VanoHub cho mọi annotation job của một CVAT Task. Job đã có thì cập nhật."""
    if batch.status != DataStatus.ACTIVE or batch.dataset.status != DataStatus.ACTIVE:
        raise ValidationError("Batch hoặc Dataset đã khoá hoặc đã bàn giao.")
    if Batch.objects.filter(cvat_task_id=task_id).exclude(pk=batch.pk).exists():
        raise ValidationError({"cvat_task_id": f"CVAT task {task_id} đã được gắn với một batch khác."})

    pkg = _sync_pkg()
    project = batch.dataset.project
    if not pkg._try_advisory_lock(_SYNC_ORG_LOCK_NS, project.pk):
        raise ValidationError({"detail": "Organization này đang được đồng bộ từ CVAT, vui lòng đợi giây lát."})

    owned_client: Any = None
    try:
        if client is None:
            owned_client = pkg.CvatClient(organization=project.cvat_org_slug or None)
            client = owned_client
        task = _parse_task(client.get_task(task_id))
        if (
            batch.dataset.cvat_project_id
            and task.project_id is not None
            and task.project_id != batch.dataset.cvat_project_id
        ):
            raise ValidationError(
                {
                    "cvat_task_id": (
                        f"CVAT task {task_id} thuộc CVAT project {task.project_id}, "
                        f"không khớp dự án hiện tại ({batch.dataset.cvat_project_id})."
                    )
                }
            )

        cvat_jobs = [j for j in (_parse_job(raw) for raw in client.list_task_jobs(task_id)) if _is_annotation_job(j)]
        linked = _linked_users()
        assignee_ctx = build_assignee_sync_context(project)
        annotator_ids = set(
            RoleAssignment.objects.filter(project=project, role=Role.ANNOTATOR).values_list("user_id", flat=True)
        )
        prefetched_issues: dict[int, tuple[CvatIssueSnapshot | None, str | None]] = (
            _prefetch_batch_issues(
                cvat_jobs,
                Job.objects.filter(cvat_job_id__in=[cj.id for cj in cvat_jobs]),
                client,
            )
            if (project.issue_gate_enabled and cvat_jobs)
            else {}
        )
        created = updated = 0

        with transaction.atomic():
            locked_batch = (
                Batch.objects.select_for_update(of=("self",))
                .select_related("dataset__project")
                .get(pk=batch.pk)
            )
            if locked_batch.status != DataStatus.ACTIVE or locked_batch.dataset.status != DataStatus.ACTIVE:
                raise ValidationError("Batch hoặc Dataset đã khoá hoặc đã bàn giao.")
            if Batch.objects.filter(cvat_task_id=task_id).exclude(pk=locked_batch.pk).exists():
                raise ValidationError({"cvat_task_id": f"CVAT task {task_id} đã được gắn với một batch khác."})

            locked_batch.cvat_task_id = task_id
            locked_batch.source_missing = False
            locked_batch.last_synced_at = timezone.now()
            locked_batch.last_sync_status = Batch.SyncStatus.OK
            locked_batch.last_sync_error = ""
            try:
                with transaction.atomic():
                    locked_batch.save(
                        update_fields=[
                            "cvat_task_id",
                            "source_missing",
                            "last_synced_at",
                            "last_sync_status",
                            "last_sync_error",
                        ]
                    )
            except IntegrityError as exc:
                raise ValidationError({"cvat_task_id": f"CVAT task {task_id} đã được gắn với một batch khác."}) from exc

            locked_jobs = {
                j.cvat_job_id: j
                for j in Job.objects.select_for_update(of=("self",))
                .select_related("project", "batch", "dataset", "annotator", "qc1_reviewer")
                .filter(cvat_job_id__in=[cj.id for cj in cvat_jobs])
                .order_by("id")
            }
            qc1_passed_entered = False
            for cvat_job in cvat_jobs:
                issue_snap, issue_err = prefetched_issues.get(cvat_job.id, (None, None))
                created_one, updated_one, entered_qc1 = _sync_single_remote_job(
                    project=project,
                    dataset=locked_batch.dataset,
                    batch=locked_batch,
                    cvat_job=cvat_job,
                    existing_job=locked_jobs.get(cvat_job.id),
                    linked=linked,
                    annotator_ids=annotator_ids,
                    state_actor=actor,
                    create_log_actor=actor,
                    create_note=f"Nhập từ CVAT task {task_id}",
                    custom_job_name=f"{task.name or 'task'} · job {cvat_job.id}"[:200],
                    issue_snapshot=issue_snap,
                    issue_fetch_error=issue_err,
                    assignee_ctx=assignee_ctx,
                )
                if created_one:
                    created += 1
                if updated_one:
                    updated += 1
                if entered_qc1:
                    qc1_passed_entered = True

            if qc1_passed_entered:
                _maybe_notify_batch_ready_for_qc2(project, locked_batch, actor=actor)

        batch.cvat_task_id = locked_batch.cvat_task_id
        batch.source_missing = locked_batch.source_missing
        batch.last_synced_at = locked_batch.last_synced_at
        batch.last_sync_status = locked_batch.last_sync_status
        batch.last_sync_error = locked_batch.last_sync_error
        return CvatImportResult(
            task_name=task.name or None,
            created=created,
            updated=updated,
            total=len(cvat_jobs),
        ).model_dump()
    finally:
        if owned_client is not None:
            _close_quietly(owned_client)
        pkg._release_advisory_lock(_SYNC_ORG_LOCK_NS, project.pk)


def sync_batch(
    batch: Batch,
    actor: Any,
    client: Any = None,
    count_objects: bool = False,
) -> dict[str, Any]:
    """Đồng bộ lại trạng thái (và tùy chọn: số cuboid/object-frame) của các job trong một batch."""
    if not batch.cvat_task_id:
        return CvatSyncResult(updated=0, total=0).model_dump()
    if batch.status != DataStatus.ACTIVE or batch.dataset.status != DataStatus.ACTIVE:
        raise ValidationError("Batch hoặc Dataset đã khoá hoặc đã bàn giao.")

    pkg = _sync_pkg()
    project = batch.dataset.project
    if not pkg._try_advisory_lock(_SYNC_ORG_LOCK_NS, project.pk):
        raise ValidationError({"detail": "Organization này đang được đồng bộ từ CVAT, vui lòng đợi giây lát."})

    owned_client: Any = None
    try:
        if client is None:
            owned_client = pkg.CvatClient(organization=project.cvat_org_slug or None)
            client = owned_client
        try:
            parsed_jobs = [
                j
                for j in (_parse_job(raw) for raw in client.list_task_jobs(batch.cvat_task_id))
                if _is_annotation_job(j)
            ]
        except CvatNotFoundError as exc:
            now = timezone.now()
            with transaction.atomic():
                locked_batch = (
                    Batch.objects.select_for_update(of=("self",))
                    .select_related("dataset")
                    .get(pk=batch.pk)
                )
                _mark_batch_source_missing(locked_batch, now=now, error_msg=str(exc))
            raise

        by_id = {j.id: j for j in parsed_jobs}
        linked = _linked_users()
        assignee_ctx = build_assignee_sync_context(project)

        # Thực hiện toàn bộ HTTP I/O đếm object NGOÀI transaction.atomic(); 404 theo từng job không làm vỡ cả batch.
        fetched_counts: dict[int, int] = {}
        prefetched_contexts: dict[int, tuple[Any, Any]] = {}
        missing_job_ids: set[int] = set()
        count_qs = batch.jobs.filter(cvat_job_id__isnull=False)
        if not count_objects:
            count_qs = count_qs.filter(count_sync_pending=True)
        target_cvat_ids = list(count_qs.values_list("cvat_job_id", flat=True))
        for cjid in target_cvat_ids:
            if cjid not in by_id:
                continue
            try:
                fetched_counts[cjid] = _count_job_objects_safe(
                    client,
                    by_id[cjid],
                    prefetched_contexts=prefetched_contexts,
                )
            except CvatNotFoundError:
                missing_job_ids.add(cjid)

        prefetched_issues: dict[int, tuple[CvatIssueSnapshot | None, str | None]] = (
            _prefetch_batch_issues(
                [j for cjid, j in by_id.items() if cjid not in missing_job_ids],
                batch.jobs,
                client,
            )
            if project.issue_gate_enabled
            else {}
        )

        updated = 0
        with transaction.atomic():
            locked_batch = (
                Batch.objects.select_for_update(of=("self",))
                .select_related("dataset__project")
                .get(pk=batch.pk)
            )
            if locked_batch.status != DataStatus.ACTIVE or locked_batch.dataset.status != DataStatus.ACTIVE:
                raise ValidationError("Batch hoặc Dataset đã khoá hoặc đã bàn giao.")

            jobs = (
                locked_batch.jobs.select_for_update(of=("self",))
                .select_related("project", "batch", "dataset", "annotator", "qc1_reviewer")
                .filter(cvat_job_id__isnull=False)
                .order_by("id")
            )
            qc1_passed_entered = False
            status_changed_ids: list[int] = []
            for job in jobs:
                assert job.cvat_job_id is not None
                cvat_job = by_id.get(job.cvat_job_id)
                if cvat_job is None or job.cvat_job_id in missing_job_ids:
                    if not job.source_missing and not job.is_locked and job.status != JobStatus.DELIVERED:
                        job.source_missing = True
                        job.save(update_fields=["source_missing", "updated_at"])
                        updated += 1
                    continue

                obj_count = fetched_counts.get(job.cvat_job_id)
                job_meta = prefetched_contexts.get(job.cvat_job_id, (None, None))[1]
                issue_snap, issue_err = prefetched_issues.get(job.cvat_job_id, (None, None))
                prev_status = job.status
                if _apply_cvat_state(
                    job,
                    cvat_job,
                    actor,
                    object_count=obj_count,
                    job_meta=job_meta,
                    linked=linked,
                    issue_snapshot=issue_snap,
                    issue_fetch_error=issue_err,
                ):
                    updated += 1
                    if job.status != prev_status:
                        status_changed_ids.append(job.pk)
                    if prev_status != JobStatus.QC1_PASSED and job.status == JobStatus.QC1_PASSED:
                        qc1_passed_entered = True
                if reconcile_inbound_assignee(job, cvat_job, linked=linked, ctx=assignee_ctx):
                    updated += 1

                _ensure_qc2_sample_and_notify(project, job, prev_status=prev_status, actor=actor)

            if qc1_passed_entered:
                _maybe_notify_batch_ready_for_qc2(project, locked_batch, actor=actor)

            locked_batch.source_missing = False
            locked_batch.last_synced_at = timezone.now()
            locked_batch.last_sync_status = Batch.SyncStatus.OK
            locked_batch.last_sync_error = ""
            locked_batch.save(
                update_fields=["source_missing", "last_synced_at", "last_sync_status", "last_sync_error"]
            )
            if status_changed_ids:
                schedule_assignee_push(status_changed_ids)

        if count_objects:
            present_by_id = {cjid: payload for cjid, payload in by_id.items() if cjid not in missing_job_ids}
            _sync_checked_sample_counts(
                client,
                present_by_id,
                project=project,
                batch=batch,
                prefetched_contexts=prefetched_contexts,
            )

        if project.auto_assign_on_sync:
            from jobs.auto_assign import smart_auto_assign

            smart_auto_assign(
                project,
                stage="annotation",
                actor=None,
                batch_id=locked_batch.pk,
                note="Tự động phân bổ sau đồng bộ task CVAT",
                push_cvat=True,
            )
            smart_auto_assign(
                project,
                stage="qc1",
                actor=None,
                batch_id=locked_batch.pk,
                note="Tự động phân bổ QC1 sau đồng bộ task CVAT",
                push_cvat=True,
            )

        batch.source_missing = locked_batch.source_missing
        batch.last_synced_at = locked_batch.last_synced_at
        batch.last_sync_status = locked_batch.last_sync_status
        batch.last_sync_error = locked_batch.last_sync_error
        return CvatSyncResult(updated=updated, total=len(by_id)).model_dump()
    finally:
        if owned_client is not None:
            _close_quietly(owned_client)
        pkg._release_advisory_lock(_SYNC_ORG_LOCK_NS, project.pk)


def dataset_labels(dataset: Dataset, client: Any = None) -> list[dict[str, Any]]:
    """Bộ nhãn của một CVAT project (Dataset) — chỉ đọc."""
    if not dataset.cvat_project_id:
        return []
    pkg = _sync_pkg()
    owned_client: Any = None
    try:
        if client is None:
            owned_client = pkg.CvatClient(organization=dataset.project.cvat_org_slug or None)
            client = owned_client
        return [
            {"id": label["id"], "name": label["name"], "color": label.get("color"), "type": label.get("type")}
            for label in client.list_project_labels(dataset.cvat_project_id)
        ]
    finally:
        if owned_client is not None:
            _close_quietly(owned_client)
