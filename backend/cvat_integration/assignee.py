"""Đồng bộ "ai đang giữ job" từ VanoHub sang assignee của CVAT job.

Quy tắc (ĐỀ XUẤT, chưa chốt): CVAT job chỉ có MỘT assignee, nên assignee = người đang giữ
job theo trạng thái trên VanoHub:
- Chờ annotate / Đang annotate / Rework → annotator
- Chờ QC1 / Đang QC1                   → người QC1
- Chờ QC2                               → QC2 được PM giao (Giao QC2); chưa giao → bỏ assignee
- Job bị khoá (quá hạn, chờ giao lại)    → bỏ assignee
- Đã duyệt / Đã bàn giao                → không động vào CVAT.

Người giữ job chưa liên kết CVAT → bỏ assignee bên CVAT (để người cũ không còn mở được job),
khi người đó liên kết xong thì đẩy lại. VanoHub là nơi phân công: nếu ai đó đổi assignee
trực tiếp trên CVAT, lần đồng bộ sau sẽ ghi đè.
"""

import logging

from django.db import transaction

from jobs.models import STAGE_STATUSES, Job, JobStatus

from .client import CvatClient, CvatError
from .membership import OrgMembers as _OrgMembers

logger = logging.getLogger(__name__)

_NOT_MANAGED = object()


def current_holder(job):
    """User đang giữ job, None nếu chưa giao, _NOT_MANAGED nếu trạng thái này không đồng bộ."""
    if job.status in (JobStatus.APPROVED, JobStatus.DELIVERED):
        return _NOT_MANAGED
    if job.is_locked:
        return None
    if job.status in STAGE_STATUSES["annotation"]:
        return job.annotator
    if job.status in STAGE_STATUSES["qc1"]:
        return job.qc1_reviewer
    if job.status == JobStatus.PENDING_QC2:
        sample = job.audit_samples.filter(result="pending").select_related("auditor").first()
        return sample.auditor if sample else None
    return _NOT_MANAGED


def _cvat_user_id(user):
    account = getattr(user, "cvat_account", None) if user else None
    return account.cvat_user_id if account else None


def push_assignees(jobs, client=None):
    """Đặt assignee CVAT cho các job (chỉ gọi CVAT khi khác giá trị đang có).
    Trước khi giao, tự thêm người nhận vào CVAT organization của job nếu họ chưa là thành viên.

    Trả về {"pushed": số job đã cập nhật, "waiting": số job mà người giữ chưa liên kết CVAT,
            "warnings": cảnh báo không tự thêm được vào organization}.
    Lỗi CVAT khi đặt assignee được ném ra (CvatError) để nơi gọi quyết định hiển thị hay chỉ ghi log.
    """
    pushed = waiting = 0
    warnings = []
    orgs = None
    for job in jobs:
        if not job.cvat_job_id:
            continue
        holder = current_holder(job)
        if holder is _NOT_MANAGED:
            continue
        target = _cvat_user_id(holder)
        if holder is not None and target is None:
            waiting += 1
        if job.cvat_assignee_id == target:
            continue
        client = client or CvatClient()
        if target is not None:
            orgs = orgs or _OrgMembers(client)
            try:
                warning = orgs.ensure(job.project, target)
            except CvatError as exc:  # không mời được vẫn giao job; chỉ cảnh báo
                warning = f"Không tự thêm được vào organization: {exc}"
            if warning and warning not in warnings:
                warnings.append(warning)
        client.set_job_assignee(job.cvat_job_id, target)
        job.cvat_assignee_id = target
        job.save(update_fields=["cvat_assignee_id"])
        pushed += 1
    return {"pushed": pushed, "waiting": waiting, "warnings": warnings}


def _jobs(job_ids):
    return Job.objects.filter(pk__in=job_ids, cvat_job_id__isnull=False).select_related(
        "project", "annotator__cvat_account", "qc1_reviewer__cvat_account"
    )


def push_assignees_quietly(job_ids):
    try:
        result = push_assignees(_jobs(job_ids))
    except CvatError as exc:
        # Việc giao trên VanoHub vẫn giữ nguyên; lần đồng bộ / liên kết sau sẽ thử lại.
        logger.warning("Không đẩy được assignee sang CVAT cho job %s: %s", list(job_ids), exc)
        return
    for warning in result["warnings"]:
        logger.warning("Job %s: %s", list(job_ids), warning)


def schedule_assignee_push(job_ids):
    """Gọi sau khi đổi người giữ job. Chạy khi transaction commit xong (không giữ khoá DB lúc gọi HTTP)."""
    ids = list(job_ids)
    if ids:
        transaction.on_commit(lambda: push_assignees_quietly(ids))


def jobs_held_by(user):
    """Các job có CVAT mà user đang (hoặc có thể đang) giữ — dùng khi user liên kết / huỷ liên kết."""
    from django.db.models import Q

    return _jobs(
        Job.objects.filter(
            Q(annotator=user, status__in=STAGE_STATUSES["annotation"])
            | Q(qc1_reviewer=user, status__in=STAGE_STATUSES["qc1"])
            | Q(status=JobStatus.PENDING_QC2, audit_samples__auditor=user,
                audit_samples__audit__status="in_progress")
        ).values("pk")
    ).distinct()
