"""Đồng bộ trạng thái stage/state CVAT sau khi commit DB, tự khoá job quá hạn và sync_if_stale."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from jobs.models import Job, JobStatus
from projects.models import ActivityLog, Project

from .assignee import _release_advisory_lock, _try_advisory_lock, schedule_assignee_push
from .client import CvatClient, CvatError

logger = logging.getLogger(__name__)

_AUTO_SYNC_ADVISORY_NS = 0x56484153
SYNC_MIN_INTERVAL_SECONDS = 120


def push_job_stage_quietly(job_id: int, *, stage: str, state: str) -> None:
    """Đẩy stage/state của job sang CVAT sau khi transaction commit (ngoài lock DB).

    Chỉ chạy khi đã cấu hình CVAT_URL và job có cvat_job_id. Lỗi mạng CVAT chỉ ghi log cảnh báo
    để không huỷ kết quả thao tác đã lưu trên VanoHub.
    """
    if not getattr(settings, "CVAT_URL", ""):
        return

    def _push() -> None:
        if not getattr(settings, "CVAT_URL", ""):
            return
        row = (
            Job.objects.filter(pk=job_id, cvat_job_id__isnull=False)
            .select_related("project")
            .only("id", "cvat_job_id", "project__cvat_org_slug")
            .first()
        )
        if row is None or row.cvat_job_id is None:
            return
        try:
            with CvatClient(organization=row.project.cvat_org_slug or None, timeout=8) as client:
                client.update_job(row.cvat_job_id, stage=stage, state=state)
            Job.objects.filter(pk=job_id).update(cvat_stage=stage, cvat_state=state)
        except CvatError as exc:
            logger.warning("Không đẩy được stage/state job %s sang CVAT: %s", job_id, exc)

    transaction.on_commit(_push)


def lock_overdue_jobs(project: Project, actor: Any = None) -> list[int]:
    """Task bật auto_lock_overdue: khoá job quá hạn hơn auto_lock_after_hours giờ và bỏ giao trên CVAT."""
    hours = max(1, int(getattr(project, "auto_lock_after_hours", 24) or 24))
    limit = timezone.now() - timedelta(hours=hours)
    candidate_ids = list(
        Job.objects.filter(
            project=project,
            batch__auto_lock_overdue=True,
            is_locked=False,
            deadline__lt=limit,
            status__in=[
                JobStatus.PENDING_ANNOTATION,
                JobStatus.ANNOTATING,
                JobStatus.REWORK,
                JobStatus.PENDING_QC1,
                JobStatus.QC1_REVIEWING,
            ],
        )
        .order_by("id")
        .values_list("id", flat=True)
    )
    if not candidate_ids:
        return []
    locked_ids: list[int] = []
    with transaction.atomic():
        jobs = list(
            Job.objects.select_for_update(of=("self",))
            .filter(
                pk__in=candidate_ids,
                project=project,
                is_locked=False,
                deadline__lt=limit,
                status__in=[
                    JobStatus.PENDING_ANNOTATION,
                    JobStatus.ANNOTATING,
                    JobStatus.REWORK,
                    JobStatus.PENDING_QC1,
                    JobStatus.QC1_REVIEWING,
                ],
            )
            .order_by("id")
        )
        for job in jobs:
            job.is_locked = True
            job.save(update_fields=["is_locked", "updated_at"])
            ActivityLog.record(
                project=project,
                actor=actor,
                action="job.lock",
                target=job,
                job=job,
                before={"is_locked": False},
                after={"is_locked": True, "auto_locked": True},
                note=f"Tự khoá: quá hạn hơn {hours} giờ",
            )
            locked_ids.append(job.pk)
        if locked_ids:
            schedule_assignee_push(locked_ids)
    return locked_ids


def sync_if_stale(project: Project, actor: Any = None) -> dict[str, Any] | None:
    """Đồng bộ ngầm an toàn khi CVAT_AUTO_SYNC_ON_READ=True và lần đồng bộ trước đã quá hạn.

    Mặc định tắt trong test/môi trường không bật cờ để tránh chặn request GET; dùng PostgreSQL
    advisory lock thay vì threading.Lock để điều phối an toàn trên nhiều worker.
    """
    if (
        not getattr(settings, "CVAT_AUTO_SYNC_ON_READ", False)
        or not getattr(settings, "CVAT_URL", "")
        or not project.cvat_org_id
    ):
        return None
    now = timezone.now()
    if project.cvat_synced_at and (now - project.cvat_synced_at).total_seconds() < SYNC_MIN_INTERVAL_SECONDS:
        return None
    if not _try_advisory_lock(_AUTO_SYNC_ADVISORY_NS, project.pk):
        return None
    try:
        from .sync import sync_organization

        return sync_organization(project, actor)
    except CvatError:
        return None
    finally:
        _release_advisory_lock(_AUTO_SYNC_ADVISORY_NS, project.pk)
