from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from accounts.datetime_utils import app_timezone, format_rfc3339_utc
from accounts.models import Role, User
from cvat_integration.assignee import schedule_assignee_push
from cvat_integration.models import CvatAccount
from jobs.models import DailyOutputRecord, FirstQc1Result, Job, JobStatus, ObjectCountLog, ReworkScope
from jobs.services import ensure_editable, ensure_not_escalated, lock_job, lock_job_with_batch
from jobs.submissions import record_qc_baseline
from projects.models import ActivityLog, DataStatus, EscalationPolicy, UserNotification
from projects.notifications import (
    notify_assigned,
    notify_escalated,
    notify_pm_rework_unassigned,
    notify_rework,
    summarize_review_errors,
    user_team_ids,
)

from .issues import acceptance_blocking_issues, materialize_reject_errors
from .models import AuditSample, JobIssue, ReviewError, ReviewStage
from .qc2 import ANNOTATOR_EVENTS, ensure_qc2_sample, get_stage_history

QC1_TABS = {
    "queue": [JobStatus.PENDING_QC1],
    "reviewing": [JobStatus.QC1_REVIEWING],
    "done": [JobStatus.QC1_PASSED, JobStatus.REWORK, JobStatus.PENDING_QC2, JobStatus.APPROVED, JobStatus.DELIVERED],
}
QC1_REVIEWABLE_STATUSES = {JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING}


def _qc1_team_pool_q(project: Any, user: Any) -> Q:
    """Chặn chặt theo team cho pool QC1: chỉ thấy/nhận job thuộc batch của team mình hoặc batch chung."""
    t_ids = user_team_ids(project, user)
    if t_ids:
        return Q(batch__team_id__in=t_ids) | Q(batch__team__isnull=True)
    return Q(batch__team__isnull=True)


def _qc1_pool_filter(project: Any, user: Any) -> Q:
    pool_filter = Q(
        qc1_reviewer__isnull=True,
        status=JobStatus.PENDING_QC1,
        is_locked=False,
        batch__status=DataStatus.ACTIVE,
        dataset__status=DataStatus.ACTIVE,
    ) & _qc1_team_pool_q(project, user)
    if project.escalation_policy == EscalationPolicy.BLOCK:
        pool_filter &= Q(is_escalated=False)
    return pool_filter


def _exclude_qc1_four_eyes_conflicts(project: Any, queryset: Any, user: Any) -> Any:
    hist_ann_job_ids = (
        ActivityLog.objects.filter(project=project, job_id__isnull=False)
        .filter(
            Q(
                actor=user,
                action__in=ANNOTATOR_EVENTS,
            )
            | Q(
                actor=user,
                action__in=("job.status", "job.assign"),
                after__event__in=ANNOTATOR_EVENTS,
            )
            | Q(
                actor=user,
                action="job.status",
                after__status__in=[JobStatus.ANNOTATING, JobStatus.PENDING_QC1],
            )
            | Q(action__in=("job.assign", "job.import"), before__annotator=user.pk)
            | Q(action__in=("job.assign", "job.import"), after__annotator=user.pk)
        )
        .values("job_id")
    )
    hist_ann_output_job_ids = DailyOutputRecord.objects.filter(job__project=project, user=user).values("job_id")
    hist_ann_obj_log_job_ids = ObjectCountLog.objects.filter(job__project=project, annotator=user).values("job_id")
    hist_qc2_sample_job_ids = (
        AuditSample.objects.filter(audit__project=project)
        .filter(Q(auditor=user) | Q(reviewed_by=user))
        .values("job_id")
    )
    hist_qc2_err_job_ids = ReviewError.objects.filter(
        job__project=project, stage=ReviewStage.QC2, reported_by=user
    ).values("job_id")
    hist_qc2_issue_job_ids = JobIssue.objects.filter(
        project=project,
        authority_status=JobIssue.AuthorityStatus.VALID,
        author_stage=JobIssue.AuthorStage.QC2,
        author=user,
    ).values("job_id")
    return queryset.exclude(
        Q(annotator=user)
        | Q(pk__in=hist_ann_job_ids)
        | Q(pk__in=hist_ann_output_job_ids)
        | Q(pk__in=hist_ann_obj_log_job_ids)
        | Q(pk__in=hist_qc2_sample_job_ids)
        | Q(pk__in=hist_qc2_err_job_ids)
        | Q(pk__in=hist_qc2_issue_job_ids)
    )


def _qc1_visible_jobs(project: Any, user: Any) -> Any:
    return _exclude_qc1_four_eyes_conflicts(project, Job.objects.filter(project=project), user).filter(
        Q(qc1_reviewer=user) | _qc1_pool_filter(project, user)
    )


def _check_qc1_access(job: Job, actor: Any) -> None:
    """Luật bốn mắt đa giai đoạn (kể cả lịch sử) + kiểm tra quyền sở hữu QC1, phạm vi team, khoá và escalation."""
    annotator_ids, _, qc2_ids = get_stage_history(job)
    if actor.id in annotator_ids:
        raise PermissionDenied("Luật bốn mắt: bạn không thể QC1 job đã từng do chính mình annotate.")
    if actor.id in qc2_ids:
        raise PermissionDenied("Luật bốn mắt: bạn không thể QC1 job đã từng do chính mình audit QC2.")
    if job.qc1_reviewer_id and job.qc1_reviewer_id != actor.id:
        raise PermissionDenied("Job này đã được giao cho người QC1 khác.")
    if not job.qc1_reviewer_id and job.batch.team_id:
        t_ids = user_team_ids(job.project, actor)
        if job.batch.team_id not in t_ids:
            raise PermissionDenied("Job thuộc batch của team khác — bạn không thể nhận kiểm tra.")
    ensure_editable(job)
    ensure_not_escalated(job)


@transaction.atomic
def start_qc1(job_id: int, *, project: Any, actor: Any, note: str = "") -> Job:
    """QC1 bắt đầu kiểm tra job: PENDING_QC1 -> QC1_REVIEWING (tự nhận nếu chưa có qc1_reviewer)."""
    job = lock_job(project, job_id)
    locked_actor = User.objects.select_for_update().get(pk=actor.pk)
    if not locked_actor.is_active or (
        not locked_actor.is_superuser and Role.QC1 not in locked_actor.get_project_roles(project)
    ):
        raise PermissionDenied("Bạn không còn vai trò QC1 hoạt động trong organization.")
    _check_qc1_access(job, locked_actor)
    if job.status != JobStatus.PENDING_QC1:
        raise ValidationError(
            f"Chỉ bắt đầu QC1 khi job ở trạng thái Chờ QC1 (hiện tại: {job.get_status_display()})."
        )
    if (
        job.cvat_job_id is not None
        and bool((getattr(settings, "CVAT_URL", "") or "").strip())
        and not CvatAccount.objects.filter(user=locked_actor).exists()
    ):
        raise ValidationError("Vui lòng liên kết tài khoản CVAT trước khi bắt đầu làm job trên CVAT.")

    now = timezone.now()
    job.status = JobStatus.QC1_REVIEWING
    job.status_changed_at = now
    update_fields = ["status", "status_changed_at", "updated_at"]
    if not job.qc1_reviewer_id:
        job.qc1_reviewer = locked_actor
        update_fields.append("qc1_reviewer")
    job.save(update_fields=update_fields)
    schedule_assignee_push([job.pk])
    ActivityLog.record(
        project=project,
        actor=locked_actor,
        action="qc1.start",
        target=job,
        job=job,
        before={"status": JobStatus.PENDING_QC1},
        after={"status": JobStatus.QC1_REVIEWING, "qc1_reviewer": locked_actor.username},
        note=note,
    )
    return job


@transaction.atomic
def qc1_pass(job_id: int, *, project: Any, actor: Any, comment: str = "") -> Job:
    """QC1 duyệt đạt (luồng tuyến tính Anno → QC1 → QC2 → PM):
    chuyển thẳng sang PENDING_QC2 và tạo lượt lấy mẫu QC2 (random hoặc stratified theo cấu hình).
    """
    job = lock_job_with_batch(project, job_id)
    _check_qc1_access(job, actor)
    if job.status not in QC1_REVIEWABLE_STATUSES:
        raise ValidationError(
            f"Chỉ có thể duyệt QC1 khi job đang Chờ QC1 hoặc Đang QC1 (hiện tại: {job.get_status_display()})."
        )
    blockers = acceptance_blocking_issues(job)
    if blockers:
        ids_str = ", ".join(f"#{b.cvat_issue_id}" for b in blockers[:5])
        raise ValidationError(
            f"Không thể duyệt đạt QC1 vì còn {len(blockers)} issue/yêu cầu làm rõ chưa xử lý ({ids_str})."
        )

    prev_status = job.status
    now = timezone.now()
    target_status = JobStatus.PENDING_QC2

    job.status = target_status
    job.status_changed_at = now
    job.qc1_completed_at = now
    update_fields = ["status", "status_changed_at", "qc1_completed_at", "updated_at"]
    if not job.first_qc1_result and job.total_rework_rounds == 0 and job.rework_round == 0:
        job.first_qc1_result = FirstQc1Result.PASS
        update_fields.append("first_qc1_result")
    if not job.qc1_reviewer_id:
        job.qc1_reviewer = actor
        update_fields.append("qc1_reviewer")
    job.save(update_fields=update_fields)
    record_qc_baseline(job, job.object_count, now)

    UserNotification.objects.filter(
        project=project,
        job=job,
        category=UserNotification.Category.REVIEW_NEEDED,
        is_pinned_pending=True,
    ).update(is_pinned_pending=False)

    ActivityLog.record(
        project=project,
        actor=actor,
        action="qc1.pass",
        target=job,
        job=job,
        before={"status": prev_status},
        after={
            "status": target_status,
            "by": actor.pk,
            "rework_round": job.rework_round,
            "deadline": format_rfc3339_utc(job.deadline),
        },
        note=comment,
    )

    sample = ensure_qc2_sample(job, actor=actor)
    if sample and sample.auditor:
        with timezone.override(app_timezone()):
            notify_assigned(project, job, sample.auditor, role_label="QC2", actor=actor)
    schedule_assignee_push([job.pk])
    if job.annotator and job.annotator.notify_qc_pass:
        is_first_pass = job.rework_round == 0 and job.total_rework_rounds == 0
        body = (
            "Job đạt QC1 ngay lần kiểm đầu — chuyển thẳng sang QC2."
            if is_first_pass
            else f"Job đạt QC1 sau vòng sửa {job.rework_round} — chuyển thẳng sang QC2."
        )
        UserNotification.objects.create(
            recipient=job.annotator,
            project=project,
            job=job,
            category=UserNotification.Category.QC_PASS,
            title=f"{job.name} đạt QC1",
            body=body,
            action_url=f"/projects/{project.id}/annotator/jobs/{job.id}",
        )
    return job


@transaction.atomic
def qc1_reject(
    job_id: int,
    *,
    project: Any,
    actor: Any,
    errors: list[dict[str, Any]],
    comment: str = "",
    rework_scope: str = ReworkScope.PARTIAL,
) -> Job:
    """QC1 trả về Rework: ghi ReviewError (stage=QC1), tăng rework_round, vượt ngưỡng -> is_escalated + báo PM."""
    job = lock_job(project, job_id)
    _check_qc1_access(job, actor)
    if job.status not in QC1_REVIEWABLE_STATUSES:
        raise ValidationError(
            f"Chỉ có thể trả rework QC1 khi job đang Chờ QC1 hoặc Đang QC1 (hiện tại: {job.get_status_display()})."
        )

    prev_status = job.status
    was_first_qc1 = not job.first_qc1_result and job.total_rework_rounds == 0 and job.rework_round == 0

    round_at_review = max(job.total_rework_rounds, job.rework_round)
    err_count = materialize_reject_errors(
        job,
        project=project,
        stage=ReviewStage.QC1,
        actor=actor,
        errors=errors,
    )
    error_summary = summarize_review_errors(job, stage=ReviewStage.QC1, rework_round=round_at_review)

    cleared_inactive = False
    prev_annotator_name = ""
    if job.annotator is not None and not job.annotator.is_active:
        prev_annotator_name = job.annotator.username
        job.annotator = None
        cleared_inactive = True
    now = timezone.now()
    job.status = JobStatus.REWORK
    job.status_changed_at = now
    job.rework_round += 1
    job.total_rework_rounds = max(job.total_rework_rounds + 1, job.rework_round)
    job.rework_scope = rework_scope
    job.round_credited_objects = 0
    job.last_counted_objects = max(job.last_counted_objects, job.object_count)
    newly_escalated = False
    if job.rework_round > project.max_rework_rounds and not job.is_escalated:
        job.is_escalated = True
        newly_escalated = True
    update_fields = [
        "status",
        "status_changed_at",
        "rework_round",
        "total_rework_rounds",
        "rework_scope",
        "round_credited_objects",
        "last_counted_objects",
        "is_escalated",
        "updated_at",
    ]
    if cleared_inactive:
        update_fields.append("annotator")
    if was_first_qc1:
        job.first_qc1_result = FirstQc1Result.REJECT
        update_fields.append("first_qc1_result")
    if not job.qc1_reviewer_id:
        job.qc1_reviewer = actor
        update_fields.append("qc1_reviewer")
    job.save(update_fields=update_fields)
    record_qc_baseline(job, job.object_count, now)

    UserNotification.objects.filter(
        project=project,
        job=job,
        category=UserNotification.Category.REVIEW_NEEDED,
        is_pinned_pending=True,
    ).update(is_pinned_pending=False)
    schedule_assignee_push([job.pk])

    after_payload: dict[str, Any] = {
        "status": JobStatus.REWORK,
        "by": actor.pk,
        "rework_round": job.rework_round,
        "rework_scope": rework_scope,
        "errors": err_count,
        "escalated": job.is_escalated,
        "deadline": format_rfc3339_utc(job.deadline),
    }
    if cleared_inactive:
        after_payload["annotator_cleared_inactive"] = True
    ActivityLog.record(
        project=project,
        actor=actor,
        action="qc1.reject",
        target=job,
        job=job,
        before={"status": prev_status},
        after=after_payload,
        note=comment,
    )
    with timezone.override(app_timezone()):
        notify_rework(
            project,
            job,
            error_count=err_count,
            stage_label="QC1",
            reason=comment,
            error_summary=error_summary,
            rework_scope=rework_scope,
            actor=actor,
        )
    if cleared_inactive:
        notify_pm_rework_unassigned(project, job, previous_username=prev_annotator_name)
    if newly_escalated:
        notify_escalated(project, job, actor=actor)
    return job
