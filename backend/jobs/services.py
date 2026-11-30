import logging
from datetime import timedelta
from typing import Any

from django.db import transaction
from django.db.models import Case, F, IntegerField, When
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from accounts.datetime_utils import PG_INT32_MAX, app_timezone, format_rfc3339_utc
from accounts.models import Role, User
from cvat_integration.assignee import schedule_assignee_push
from cvat_integration.client import CvatClient, CvatError
from projects.models import ActivityLog, Batch, DataStatus, EscalationPolicy, UserNotification
from projects.notifications import (
    notify_assigned,
    notify_deadline_changed,
    notify_job_submitted_for_qc1,
    notify_unassigned,
    qc1_review_targets,
    unpin_qc1_assignment_needed,
)
from quality.issues import import_job_issues, submit_blocking_issues

from .models import (
    OPEN_STATUSES,
    AnnotationSubmission,
    DailyOutputRecord,
    Job,
    JobStatus,
    ReworkScope,
    record_daily_output,
)
from .submissions import record_submission

logger = logging.getLogger(__name__)

ASSIGN_LOCKED_STATUSES = {JobStatus.QC1_PASSED, JobStatus.PENDING_QC2, JobStatus.APPROVED, JobStatus.DELIVERED}


def _iso(value):
    return format_rfc3339_utc(value)


def _count_unique_error_targets(errors) -> tuple[int, int]:
    """Đếm mục tiêu lỗi duy nhất, tách biệt (existing_cuboid_targets, missing_object_targets)."""
    existing: set[tuple[object, ...]] = set()
    missing: set[tuple[object, ...]] = set()
    for err in errors:
        if err.is_missing_object:
            if err.frame_number is not None:
                missing.add(("missing", err.frame_number, err.category_id))
            else:
                missing.add(("missing_err", err.id))
        elif err.frame_number is not None and err.cvat_object_id is not None:
            existing.add(("obj", err.frame_number, err.cvat_object_id))
        elif err.location and err.location.strip():
            existing.add(("loc", err.location.strip().lower()))
        else:
            existing.add(("err", err.id))
    return len(existing), len(missing)


def _qc1_review_targets(project, job) -> list[User]:
    """Xác định người nhận thông báo cần kiểm QC1: ưu tiên người được giao, sau đó QC1 cùng team, cuối cùng toàn org."""
    return qc1_review_targets(project, job)


def ensure_editable(job, *, allow_locked: bool = False):
    """Quy tắc chung trước khi sửa hoặc chuyển trạng thái một Job."""
    if job.is_locked and not allow_locked:
        raise ValidationError(f"Job {job} đang bị khoá.")
    if job.batch.status != DataStatus.ACTIVE:
        raise ValidationError(f"Task của job {job} đã khoá hoặc đã bàn giao.")
    if job.dataset.status != DataStatus.ACTIVE:
        raise ValidationError(f"Project của job {job} đã khoá.")
    if job.status == JobStatus.DELIVERED:
        raise ValidationError(f"Job {job} đã bàn giao.")


def ensure_not_escalated(job):
    """Chỉ chặn thao tác khi job bị Escalated và organization áp dụng chế độ BLOCK."""
    if job.is_escalated and job.project.escalation_policy == EscalationPolicy.BLOCK:
        raise ValidationError("Job đang ở trạng thái Escalated, chờ PM xử lý.")


def lock_job(project, job_id):
    """Khoá dòng Job bằng select_for_update(of=("self",)) để an toàn trên PostgreSQL."""
    job = (
        Job.objects.select_for_update(of=("self",))
        .select_related("batch", "dataset", "batch__team", "project", "annotator", "qc1_reviewer")
        .filter(pk=job_id, project=project)
        .first()
    )
    if job is None:
        raise NotFound("Không tìm thấy job trong organization.")
    return job


def lock_job_with_batch(project, job_id):
    """Khoá theo thứ tự chuẩn Batch → Job để tránh AB-BA deadlock với thao tác cấp Task."""
    batch_id = Job.objects.filter(pk=job_id, project=project).values_list("batch_id", flat=True).first()
    if batch_id is None:
        raise NotFound("Không tìm thấy job trong organization.")
    Batch.objects.select_for_update(of=("self",)).filter(pk=batch_id).first()
    job = lock_job(project, job_id)
    if job.batch_id != batch_id:
        raise ValidationError("Job vừa được chuyển task, vui lòng thử lại.")
    return job


def order_by_db06_priority(queryset, now=None):
    """Sắp xếp hàng đợi theo mức độ ưu tiên: quá hạn → sắp hạn (<= 24h) → rework → còn lại, deadline sớm trước."""
    now = now or timezone.now()
    soon_cutoff = now + timedelta(hours=24)
    return queryset.annotate(
        _db06_rank=Case(
            When(status__in=OPEN_STATUSES, deadline__lt=now, then=0),
            When(status__in=OPEN_STATUSES, deadline__lte=soon_cutoff, then=1),
            When(status=JobStatus.REWORK, then=2),
            default=3,
            output_field=IntegerField(),
        )
    ).order_by("_db06_rank", F("deadline").asc(nulls_last=True), "id")


@transaction.atomic
def start_annotation(job_id, *, project, actor, note=""):
    """Annotator bắt đầu gán nhãn hoặc sửa rework: PENDING_ANNOTATION / REWORK -> ANNOTATING."""
    job = lock_job(project, job_id)
    if job.annotator_id != actor.id:
        raise PermissionDenied("Bạn chỉ có thể thao tác trên job được giao cho mình.")
    ensure_editable(job)
    ensure_not_escalated(job)

    if job.status not in {JobStatus.PENDING_ANNOTATION, JobStatus.REWORK}:
        raise ValidationError(
            f"Chỉ bắt đầu gán nhãn khi job ở trạng thái Chờ annotate hoặc Rework "
            f"(hiện tại: {job.get_status_display()})."
        )

    prev_status = job.status
    now = timezone.now()
    job.status = JobStatus.ANNOTATING
    job.started_at = now
    job.status_changed_at = now
    job.save(update_fields=["status", "started_at", "status_changed_at", "updated_at"])
    ActivityLog.record(
        project=project,
        actor=actor,
        action="job.status",
        target=job,
        job=job,
        before={"status": prev_status},
        after={
            "status": JobStatus.ANNOTATING,
            "event": "annotator.start_rework" if prev_status == JobStatus.REWORK else "annotator.start",
            "rework_round": job.rework_round,
        },
        note=note,
    )
    schedule_assignee_push([job.pk])
    return job


def _validate_submit_object_count(object_count: Any) -> None:
    if object_count is not None and (
        isinstance(object_count, bool)
        or not isinstance(object_count, int)
        or object_count < 0
        or object_count > PG_INT32_MAX
    ):
        raise ValidationError({"object_count": f"Số object phải là số nguyên từ 0 đến {PG_INT32_MAX}."})


class SubmitBlockedByIssuesError(ValidationError):
    """Raised when Submit Gate blocks submission; carries typed int blocking_issue_ids for JSON responses."""

    def __init__(self, message_text: str, blocking_issue_ids: list[int]) -> None:
        self.message_text = message_text
        self.blocking_issue_ids = blocking_issue_ids
        super().__init__({"detail": message_text, "blocking_issue_ids": [str(i) for i in blocking_issue_ids]})


def _prefetch_submit_cvat_state(
    pre_job: Job,
    *,
    project: Any,
    client: Any = None,
) -> tuple[bool, int | None, Any, bool]:
    """Refresh CVAT issues (if issue gate enabled) and count CVAT objects outside DB transactions.

    Both calls are strictly fail-open on CvatError to protect submitted_at / WIP / DH05 / DH06.
    Returns `(issue_sync_warning, fetched_object_count, fetched_job_meta, object_count_sync_warning)`.
    """
    if pre_job.cvat_job_id is None:
        return False, None, None, False

    issue_sync_warning = False
    object_count_sync_warning = False
    fetched_object_count: int | None = None
    fetched_job_meta: Any = None

    owned_client: Any = None
    active_client = client
    try:
        if active_client is None:
            try:
                owned_client = CvatClient(
                    organization=pre_job.project.cvat_org_slug or None,
                    timeout=10,
                    max_duration_seconds=12.0,
                )
                active_client = owned_client
            except CvatError as exc:
                logger.warning(
                    "CVAT client unavailable during submit for job %s (cvat_job_id=%s): %s",
                    pre_job.pk,
                    pre_job.cvat_job_id,
                    exc,
                )
                return bool(pre_job.project.issue_gate_enabled), None, None, True

        if pre_job.project.issue_gate_enabled:
            try:
                import_job_issues(
                    pre_job.pk,
                    project=project,
                    client=active_client,
                    timeout=5.0,
                    max_duration_seconds=10.0,
                    fail_on_lock_busy=False,
                    use_advisory_lock=False,
                )
            except CvatError as exc:
                issue_sync_warning = True
                logger.warning(
                    "CVAT issue refresh failed before submit for job %s (cvat_job_id=%s): %s",
                    pre_job.pk,
                    pre_job.cvat_job_id,
                    exc,
                )

        count_fn = getattr(active_client, "count_job_objects", None)
        if callable(count_fn):
            try:
                if (
                    isinstance(CvatClient, type)
                    and isinstance(active_client, CvatClient)
                    and type(active_client).count_job_objects is CvatClient.count_job_objects
                    and "count_job_objects" not in vars(active_client)
                ):
                    payload, fetched_job_meta = active_client.fetch_job_annotation_context(
                        pre_job.cvat_job_id,
                        allow_missing_meta=True,
                    )
                    raw_count = active_client.count_objects_from_context(
                        payload,
                        fetched_job_meta,
                        start_frame=pre_job.cvat_start_frame,
                        stop_frame=pre_job.cvat_stop_frame,
                    )
                elif isinstance(CvatClient, type) and isinstance(active_client, CvatClient):
                    raw_count = active_client.count_job_objects(
                        pre_job.cvat_job_id,
                        start_frame=pre_job.cvat_start_frame,
                        stop_frame=pre_job.cvat_stop_frame,
                        allow_missing_meta=True,
                    )
                else:
                    raw_count = count_fn(pre_job.cvat_job_id)
                if not isinstance(raw_count, int) or isinstance(raw_count, bool) or raw_count < 0:
                    raise CvatError(f"Số object trả về từ CVAT không hợp lệ: {raw_count!r}")
                fetched_object_count = raw_count
            except CvatError as exc:
                object_count_sync_warning = True
                logger.warning(
                    "CVAT object count failed before submit for job %s (cvat_job_id=%s): %s",
                    pre_job.pk,
                    pre_job.cvat_job_id,
                    exc,
                )
    finally:
        if owned_client is not None:
            owned_client.close()

    return issue_sync_warning, fetched_object_count, fetched_job_meta, object_count_sync_warning


def submit_annotation(job_id, *, project, actor, note="", object_count=None, client=None):
    """Annotator nộp bài sang hàng chờ QC1: ANNOTATING -> PENDING_QC1.

    Với job gắn CVAT, hệ thống đọc số cuboid (và làm mới CVAT issues nếu bật issue_gate_enabled)
    bên ngoài transaction (fail-open khi CVAT lỗi để không làm oan deadline DH05/DH06, đánh dấu
    `count_sync_pending=True` để đồng bộ bù ở lần cvat-sync kế tiếp), rồi kiểm tra Submit Gate
    bên trong transaction.atomic().
    """
    _validate_submit_object_count(object_count)
    pre_job = (
        Job.objects.select_related("batch", "dataset", "project")
        .filter(pk=job_id, project=project)
        .first()
    )
    if pre_job is None:
        raise NotFound("Không tìm thấy job trong organization.")
    if pre_job.annotator_id != actor.id:
        raise PermissionDenied("Bạn chỉ có thể nộp job được giao cho mình.")
    ensure_editable(pre_job)
    ensure_not_escalated(pre_job)
    if pre_job.status != JobStatus.ANNOTATING:
        raise ValidationError(
            f"Chỉ có thể nộp bài khi job ở trạng thái Đang annotate (hiện tại: {pre_job.get_status_display()})."
        )

    issue_sync_warning, cvat_fetched_count, cvat_fetched_meta, object_count_sync_warning = (
        _prefetch_submit_cvat_state(
            pre_job,
            project=project,
            client=client,
        )
    )

    with transaction.atomic():
        job = lock_job(project, job_id)
        if job.annotator_id != actor.id:
            raise PermissionDenied("Bạn chỉ có thể nộp job được giao cho mình.")
        ensure_editable(job)
        ensure_not_escalated(job)

        if job.status != JobStatus.ANNOTATING:
            raise ValidationError(
                f"Chỉ có thể nộp bài khi job ở trạng thái Đang annotate (hiện tại: {job.get_status_display()})."
            )

        blockers = submit_blocking_issues(job)
        if blockers:
            ids_str = ", ".join(f"#{b.cvat_issue_id}" for b in blockers[:5])
            raise SubmitBlockedByIssuesError(
                (
                    f"Không thể nộp bài vì còn {len(blockers)} issue chưa xử lý ({ids_str}). "
                    "Hãy đánh dấu đã sửa hoặc gửi phản hồi lỗi trước khi nộp."
                ),
                [b.pk for b in blockers],
            )

        prev_status = job.status
        prev_objects = job.object_count
        now = timezone.now()
        job.status = JobStatus.PENDING_QC1
        job.submitted_at = now
        job.annotation_completed_at = now
        job.status_changed_at = now
        update_fields = [
            "status",
            "submitted_at",
            "annotation_completed_at",
            "status_changed_at",
            "last_counted_objects",
            "round_credited_objects",
            "count_sync_pending",
            "updated_at",
        ]
        manual_object_count_applied = False
        if job.cvat_job_id is not None:
            # Job liên kết CVAT dùng số đếm đồng bộ từ CVAT làm nguồn chuẩn (tránh ghi đè tay khi nộp).
            if cvat_fetched_count is not None:
                job.object_count = cvat_fetched_count
                job.count_sync_pending = False
                update_fields.append("object_count")
            elif object_count_sync_warning:
                job.count_sync_pending = True
            if cvat_fetched_meta is not None:
                resolved_stop = cvat_fetched_meta.resolve_stop_frame(job.cvat_stop_frame)
                if resolved_stop is not None and job.cvat_stop_frame != resolved_stop:
                    job.cvat_stop_frame = resolved_stop
                    update_fields.append("cvat_stop_frame")
                frame_step = max(1, int(cvat_fetched_meta.frame_step or 1))
                if job.cvat_frame_step != frame_step:
                    job.cvat_frame_step = frame_step
                    update_fields.append("cvat_frame_step")
                deleted_frames = sorted(set(cvat_fetched_meta.deleted_frames))
                if job.cvat_deleted_frames != deleted_frames:
                    job.cvat_deleted_frames = deleted_frames
                    update_fields.append("cvat_deleted_frames")
                included_frames = (
                    sorted(set(cvat_fetched_meta.included_frames))
                    if cvat_fetched_meta.included_frames is not None
                    else None
                )
                if job.cvat_included_frames != included_frames:
                    job.cvat_included_frames = included_frames
                    update_fields.append("cvat_included_frames")
        else:
            job.count_sync_pending = False
            if object_count is not None:
                job.object_count = object_count
                update_fields.append("object_count")
                manual_object_count_applied = True

        # Tính sản lượng cuboid ghi bổ sung vào DailyOutputRecord:
        # - Không cộng đúp phần đã ghi qua đồng bộ CVAT trước QC.
        # - Vòng partial rework: chỉ tính trên các lỗi chưa bị hủy của ĐÚNG vòng hiện hành
        #   (max(total_rework_rounds, rework_round) - 1).
        # - Vòng full rework: tính theo khối lượng làm lại trừ phần đã ghi trong vòng hiện tại.
        is_rework = job.total_rework_rounds > 0 or job.rework_round > 0
        count_delta = max(0, job.object_count - job.last_counted_objects)
        if not is_rework:
            credited = count_delta
        elif job.rework_scope == ReworkScope.FULL:
            credited = max(0, job.object_count - job.round_credited_objects)
        else:
            active_round = max(job.total_rework_rounds, job.rework_round) - 1
            if active_round >= 0:
                active_errs = job.review_errors.filter(
                    rework_round=active_round,
                    is_voided=False,
                )
                existing_targets, missing_targets = _count_unique_error_targets(active_errs)
            else:
                existing_targets, missing_targets = 0, 0
            total_added_in_round = job.round_credited_objects + count_delta
            target_round_work = existing_targets + max(missing_targets, total_added_in_round)
            credited = max(0, target_round_work - job.round_credited_objects)

        job.last_counted_objects = max(job.last_counted_objects, job.object_count)
        job.round_credited_objects += credited
        job.save(update_fields=update_fields)
        record_submission(job, job.submitted_at, job.object_count, AnnotationSubmission.Source.VANOHUB)

        if credited > 0:
            record_daily_output(
                job=job,
                user=actor,
                object_count=credited,
                is_rework=is_rework,
                rework_round=max(job.total_rework_rounds, job.rework_round),
                source=DailyOutputRecord.Source.SUBMIT,
                at=job.submitted_at,
            )

        # Gỡ ghim thông báo rework/deadline/giao việc của job sau khi đã nộp xử lý (giữ nguyên dispute chờ PM).
        UserNotification.objects.filter(
            recipient=actor,
            project=project,
            job=job,
            category__in=[
                UserNotification.Category.REWORK,
                UserNotification.Category.DEADLINE,
                UserNotification.Category.ASSIGNED,
            ],
            is_pinned_pending=True,
        ).update(is_pinned_pending=False)

        before: dict[str, object] = {"status": prev_status}
        after: dict[str, object] = {
            "status": JobStatus.PENDING_QC1,
            "event": "annotator.resubmit" if is_rework else "annotator.submit",
            "rework_round": job.rework_round,
            "object_count": job.object_count,
            "credited_objects": credited,
            "deadline": _iso(job.deadline),
        }
        if job.count_sync_pending:
            after["count_sync_pending"] = True
        if (manual_object_count_applied or cvat_fetched_count is not None) and job.object_count != prev_objects:
            before["object_count"] = prev_objects

        ActivityLog.record(
            project=project,
            actor=actor,
            action="job.status",
            target=job,
            job=job,
            before=before,
            after=after,
            note=note,
        )
        auto_assigned_qc1 = False
        if project.auto_assign_on_submit and job.qc1_reviewer_id is None:
            from .auto_assign import smart_auto_assign

            assign_res = smart_auto_assign(
                project,
                stage="qc1",
                actor=None,
                push_cvat=False,
                already_locked_jobs=[job],
            )
            auto_assigned_qc1 = bool(assign_res.get("assigned_count"))

        if not auto_assigned_qc1:
            notify_job_submitted_for_qc1(project, job, actor=actor)
        schedule_assignee_push([job.pk])
        job._issue_sync_warning = issue_sync_warning
        job._object_count_sync_warning = object_count_sync_warning
        return job


def assign_job(job, data, actor, project, *, push_cvat=True, allow_locked: bool = False):
    ensure_editable(job, allow_locked=allow_locked)
    if job.status in ASSIGN_LOCKED_STATUSES:
        raise ValidationError(
            f"Không thể đổi annotator hoặc người QC1 khi job ở trạng thái {job.get_status_display()}."
        )
    if (
        "annotator" in data
        and data["annotator"] is None
        and job.status
        in (
            JobStatus.ANNOTATING,
            JobStatus.REWORK,
            JobStatus.PENDING_QC1,
            JobStatus.QC1_REVIEWING,
        )
    ):
        raise ValidationError(
            {"annotator": f"Không thể bỏ annotator khi job đang ở trạng thái {job.get_status_display()}."}
        )
    if (
        "qc1_reviewer" in data
        and data["qc1_reviewer"] is None
        and job.status == JobStatus.QC1_REVIEWING
    ):
        raise ValidationError(
            {"qc1_reviewer": f"Không thể bỏ người QC1 khi job đang ở trạng thái {job.get_status_display()}."}
        )

    lock_user_ids = sorted({
        user.pk
        for field in ("annotator", "qc1_reviewer")
        if (user := data.get(field)) is not None
    })
    locked_users: dict[int, User] = {}
    if lock_user_ids:
        locked_users = {
            u.pk: u
            for u in User.objects.select_for_update().filter(pk__in=lock_user_ids).order_by("id")
        }

    resolved_data = dict(data)
    for field, role, label in (
        ("annotator", Role.ANNOTATOR, "Annotator"),
        ("qc1_reviewer", Role.QC1, "Người QC1"),
    ):
        if field in resolved_data and resolved_data[field] is not None:
            locked_user = locked_users.get(resolved_data[field].pk)
            if not locked_user or not locked_user.is_active or role not in locked_user.get_project_roles(project):
                raise ValidationError(f"{label} phải là người có vai trò {Role(role).label} trong organization.")
            resolved_data[field] = locked_user

    from quality.qc2 import get_stage_history

    annotator_ids, qc1_ids, qc2_ids = get_stage_history(job)
    new_annotator = resolved_data.get("annotator", job.annotator)
    new_qc1 = resolved_data.get("qc1_reviewer", job.qc1_reviewer)
    new_ann_id = new_annotator.pk if new_annotator else None
    new_qc1_id = new_qc1.pk if new_qc1 else None

    if new_ann_id and new_ann_id == new_qc1_id:
        raise ValidationError("Luật bốn mắt: người QC1 không được là annotator của chính job đó.")
    if "annotator" in resolved_data and new_ann_id and new_ann_id in (qc1_ids | qc2_ids):
        raise ValidationError("Luật bốn mắt: người này đã tham gia QC1 hoặc QC2 job này.")
    if "qc1_reviewer" in resolved_data and new_qc1_id and new_qc1_id in (annotator_ids | qc2_ids):
        raise ValidationError("Luật bốn mắt: người này đã annotate hoặc QC2 job này.")

    prev_annotator = job.annotator
    prev_qc1 = job.qc1_reviewer
    assign_note = (resolved_data.get("note") or "").strip()
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    save_fields: list[str] = []
    for field in ("annotator", "qc1_reviewer"):
        if field in resolved_data:
            before[field] = getattr(job, f"{field}_id")
            setattr(job, field, resolved_data[field])
            after[field] = resolved_data[field].pk if resolved_data[field] else None
            save_fields.append(field)
    if "annotator" in after and after["annotator"] != before.get("annotator"):
        job.assigned_at = timezone.now() if job.annotator_id else None
        save_fields.append("assigned_at")
    if allow_locked and job.is_locked:
        job.is_locked = False
        after["unlocked"] = True
        save_fields.append("is_locked")
    if save_fields:
        job.save(update_fields=[*dict.fromkeys(save_fields), "updated_at"])
    ActivityLog.record(
        project=project,
        actor=actor,
        action="job.assign",
        target=job,
        job=job,
        before=before,
        after=after,
        note=assign_note,
    )
    with timezone.override(app_timezone()):
        if "annotator" in after and after["annotator"] != before.get("annotator"):
            if prev_annotator is not None:
                notify_unassigned(
                    project,
                    job,
                    prev_annotator,
                    role_label="Annotator",
                    reason=assign_note,
                    actor=actor,
                )
            if after["annotator"]:
                notify_assigned(
                    project,
                    job,
                    job.annotator,
                    role_label="Annotator",
                    actor=actor,
                    reason=assign_note,
                )
        if "qc1_reviewer" in after and after["qc1_reviewer"] != before.get("qc1_reviewer"):
            if prev_qc1 is not None:
                notify_unassigned(
                    project,
                    job,
                    prev_qc1,
                    role_label="QC1",
                    reason=assign_note,
                    actor=actor,
                )
            if after["qc1_reviewer"]:
                notify_assigned(
                    project,
                    job,
                    job.qc1_reviewer,
                    role_label="QC1",
                    actor=actor,
                    reason=assign_note,
                )
                unpin_qc1_assignment_needed(project, job)
    if push_cvat:
        schedule_assignee_push([job.pk])


def set_job_deadline(job, deadline, note, actor, project):
    ensure_editable(job)
    clean_note = (note or "").strip()
    if job.deadline is not None and deadline != job.deadline and not clean_note:
        raise ValidationError({"note": "Vui lòng nhập lý do khi thay đổi deadline đã đặt."})
    before = job.deadline
    job.deadline = deadline
    job.save(update_fields=["deadline", "updated_at"])
    ActivityLog.record(
        project=project,
        actor=actor,
        action="job.deadline",
        target=job,
        job=job,
        before={"deadline": _iso(before)},
        after={"deadline": _iso(deadline)},
        note=clean_note,
    )
    if before != deadline:
        with timezone.override(app_timezone()):
            notify_deadline_changed(
                project,
                old_deadline=before,
                new_deadline=deadline,
                reason=clean_note,
                actor=actor,
                job=job,
            )
