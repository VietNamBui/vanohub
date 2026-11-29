"""QC2 theo frame (chốt 2026-11-25): MỌI job qua QC1 đều được QC2 kiểm, mỗi job kiểm ngẫu nhiên
`project.sampling_rate` % số frame (làm tròn lên, ít nhất 1 frame).

Mỗi lần job vào trạng thái Chờ QC2 (lần đầu hoặc sau rework) → một lượt QC2 (AuditSample) mới,
gom trong Audit đang mở của task (Batch). Frame được chọn cố định theo (job, vòng rework) nên
đồng bộ lại không làm đổi frame.
"""

import math
import random
from collections.abc import Iterable
from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import Count, Q

from accounts.models import Role, RoleAssignment, User, expand_roles
from jobs.models import DailyOutputRecord, Job, JobStatus
from projects.models import ActivityLog, Batch, SamplingMethod

from .models import Audit, AuditSample, JobIssue, ReviewError, ReviewStage

ANNOTATOR_EVENTS = (
    "annotator.claim",
    "annotator.start",
    "annotator.start_rework",
    "annotator.submit",
    "annotator.resubmit",
)
QC1_EVENTS = ("qc1.start", "qc1.pass", "qc1.reject")


def get_stage_history(job: Job) -> tuple[set[int], set[int], set[int]]:
    """Trả về (annotator_ids, qc1_ids, qc2_ids) gồm cả người hiện tại và lịch sử đa giai đoạn của job."""
    annotator_ids: set[int] = {job.annotator_id} if job.annotator_id else set()
    qc1_ids: set[int] = {job.qc1_reviewer_id} if job.qc1_reviewer_id else set()
    qc2_ids: set[int] = set()

    log_rows = (
        ActivityLog.objects.filter(job=job, actor_id__isnull=False)
        .filter(
            Q(action__in=ANNOTATOR_EVENTS + QC1_EVENTS)
            | Q(action__in=("job.status", "job.assign"), after__event__in=ANNOTATOR_EVENTS)
            | Q(action="job.status", after__event__in=QC1_EVENTS)
            | Q(action="job.status", after__status__in=[JobStatus.ANNOTATING, JobStatus.PENDING_QC1])
        )
        .values_list("action", "after", "actor_id")
    )
    for action, after, actor_id in log_rows:
        if actor_id is None:
            continue
        event_name = after.get("event") if isinstance(after, dict) else None
        if action in QC1_EVENTS or event_name in QC1_EVENTS:
            qc1_ids.add(actor_id)
        elif action in ANNOTATOR_EVENTS or (
            isinstance(after, dict)
            and (
                event_name in ANNOTATOR_EVENTS
                or (action == "job.status" and after.get("status") in (JobStatus.ANNOTATING, JobStatus.PENDING_QC1))
            )
        ):
            annotator_ids.add(actor_id)

    for before, after in ActivityLog.objects.filter(
        job=job, action__in=("job.assign", "job.import")
    ).values_list("before", "after"):
        for payload in (before, after):
            if not isinstance(payload, dict):
                continue
            ann_id = payload.get("annotator")
            if isinstance(ann_id, int) and not isinstance(ann_id, bool):
                annotator_ids.add(ann_id)
            qc1_id = payload.get("qc1_reviewer")
            if isinstance(qc1_id, int) and not isinstance(qc1_id, bool):
                qc1_ids.add(qc1_id)

    for user_id in DailyOutputRecord.objects.filter(job=job).values_list("user_id", flat=True):
        if user_id is not None:
            annotator_ids.add(user_id)

    for stage, reported_by_id in ReviewError.objects.filter(
        job=job, reported_by_id__isnull=False
    ).values_list("stage", "reported_by_id"):
        if reported_by_id is None:
            continue
        if stage == ReviewStage.QC1:
            qc1_ids.add(reported_by_id)
        elif stage == ReviewStage.QC2:
            qc2_ids.add(reported_by_id)

    for auditor_id, reviewed_by_id in AuditSample.objects.filter(job=job).values_list("auditor_id", "reviewed_by_id"):
        if auditor_id:
            qc2_ids.add(auditor_id)
        if reviewed_by_id:
            qc2_ids.add(reviewed_by_id)

    for author_stage, author_id in JobIssue.objects.filter(
        job=job,
        authority_status=JobIssue.AuthorityStatus.VALID,
        author_id__isnull=False,
        author_stage__in=[JobIssue.AuthorStage.QC1, JobIssue.AuthorStage.QC2],
    ).values_list("author_stage", "author_id"):
        if author_id is None:
            continue
        if author_stage == JobIssue.AuthorStage.QC1:
            qc1_ids.add(author_id)
        elif author_stage == JobIssue.AuthorStage.QC2:
            qc2_ids.add(author_id)

    issue_logs = list(
        ActivityLog.objects.filter(
            job=job,
            action__in=("issue.resolve", "issue.reopen"),
            actor_id__isnull=False,
        ).values_list("actor_id", "after")
    )
    if issue_logs:
        actor_ids = sorted({actor_id for actor_id, _ in issue_logs if isinstance(actor_id, int)})
        raw_roles_by_actor: dict[int, list[str]] = {}
        for uid, role in RoleAssignment.objects.filter(
            project=job.project, user_id__in=actor_ids
        ).values_list("user_id", "role"):
            raw_roles_by_actor.setdefault(uid, []).append(role)
        roles_by_actor = {uid: expand_roles(raw_roles_by_actor.get(uid, ())) for uid in actor_ids}

        referenced_issue_ids = sorted({
            iid
            for _, after in issue_logs
            if isinstance(after, dict)
            and isinstance((iid := after.get("job_issue_id")), int)
            and not isinstance(iid, bool)
        })
        issue_stages: dict[int, str] = {}
        if referenced_issue_ids:
            issue_stages = dict(
                JobIssue.objects.filter(pk__in=referenced_issue_ids).values_list("pk", "author_stage")
            )

        for actor_id, after in issue_logs:
            if actor_id is None:
                continue
            roles = roles_by_actor.get(actor_id, set())
            issue_id = after.get("job_issue_id") if isinstance(after, dict) else None
            issue_stage = issue_stages.get(issue_id) if isinstance(issue_id, int) else None
            has_qc1 = Role.QC1 in roles
            has_qc2 = Role.QC2 in roles
            if has_qc2 and not has_qc1:
                qc2_ids.add(actor_id)
            elif has_qc1 and not has_qc2:
                qc1_ids.add(actor_id)
            elif has_qc1 and has_qc2:
                if issue_stage == JobIssue.AuthorStage.QC2 or actor_id in qc2_ids:
                    qc2_ids.add(actor_id)
                elif issue_stage == JobIssue.AuthorStage.QC1:
                    qc1_ids.add(actor_id)
                elif job.status in (JobStatus.PENDING_QC2, JobStatus.APPROVED):
                    qc2_ids.add(actor_id)
                else:
                    qc1_ids.add(actor_id)
            else:
                if issue_stage == JobIssue.AuthorStage.QC2 or job.status in (JobStatus.PENDING_QC2, JobStatus.APPROVED):
                    qc2_ids.add(actor_id)
                else:
                    qc1_ids.add(actor_id)

    return annotator_ids, qc1_ids, qc2_ids


def four_eyes_conflicts(job: Job) -> set[int]:
    """Luật bốn mắt cho QC2: chặn mọi người đã từng annotate hoặc QC1 job này (kể cả lịch sử)."""
    annotator_ids, qc1_ids, _ = get_stage_history(job)
    return annotator_ids | qc1_ids


def pick_auditor(job: Job) -> User | None:
    """Tự giao lượt QC2 cho người có vai trò QC2 (gán trực tiếp, không tính PM kiêm QC2)
    đang giữ ít lượt chờ kiểm nhất, trừ người đã annotate / QC1 job (luật bốn mắt).
    Khoá dòng User ứng viên trước rồi mới tính tải chờ kiểm để tránh phân lệch khi tranh chấp.
    Không có ai phù hợp → để trống cho PM phân.
    """
    blocked = four_eyes_conflicts(job)
    candidate_ids = sorted(
        set(
            User.objects.filter(
                is_active=True,
                role_assignments__project=job.project,
                role_assignments__role=Role.QC2,
            )
            .exclude(pk__in=blocked)
            .values_list("id", flat=True)
        )
    )
    if not candidate_ids:
        return None
    with transaction.atomic():
        locked_users = {
            u.pk: u
            for u in User.objects.select_for_update(of=("self",))
            .filter(pk__in=candidate_ids, is_active=True)
            .order_by("id")
        }
        valid_qc2_ids = set(
            RoleAssignment.objects.filter(
                project=job.project,
                role=Role.QC2,
                user_id__in=locked_users,
            ).values_list("user_id", flat=True)
        )
        if not valid_qc2_ids:
            return None
        load_by_user = dict(
            AuditSample.objects.filter(
                auditor_id__in=valid_qc2_ids,
                result=AuditSample.Result.PENDING,
                audit__project=job.project,
            )
            .values("auditor_id")
            .annotate(load=Count("id"))
            .values_list("auditor_id", "load")
        )
        chosen_id = min(valid_qc2_ids, key=lambda uid: (load_by_user.get(uid, 0), uid))
        return locked_users[chosen_id]


def pick_frames(
    job: Job,
    rate: int,
    *,
    frame_step: int | None = None,
    deleted_frames: Iterable[int] | None = None,
    included_frames: Iterable[int] | None = None,
    stop_frame: int | None = None,
    meta: Any = None,
) -> list[int]:
    """Chọn cố định sampling_rate % frame hợp lệ của job theo (job.pk, max(total_rework_rounds, rework_round)).

    Hỗ trợ tùy chọn `frame_step`, `deleted_frames`, `included_frames`, `stop_frame` (hoặc `meta` từ CVAT)
    mà vẫn giữ nguyên kết quả định danh của các job thường khi không truyền bộ lọc.
    """
    start = max(0, int(getattr(job, "cvat_start_frame", 0) or 0))
    raw_step = frame_step if frame_step is not None else (getattr(meta, "frame_step", None) if meta is not None else getattr(job, "cvat_frame_step", None))
    step = max(1, int(raw_step or 1))
    raw_deleted = deleted_frames if deleted_frames is not None else (getattr(meta, "deleted_frames", None) if meta is not None else getattr(job, "cvat_deleted_frames", None))
    deleted_set = {f for f in (raw_deleted or ()) if isinstance(f, int) and not isinstance(f, bool)}
    raw_included = included_frames if included_frames is not None else (getattr(meta, "included_frames", None) if meta is not None else getattr(job, "cvat_included_frames", None))
    included_list = [f for f in raw_included if isinstance(f, int) and not isinstance(f, bool)] if raw_included is not None else None
    raw_stop = stop_frame if stop_frame is not None else getattr(job, "cvat_stop_frame", None)
    if meta is not None and hasattr(meta, "resolve_stop_frame"):
        resolved_stop = meta.resolve_stop_frame(raw_stop)
    else:
        resolved_stop = raw_stop

    # Non-cryptographic deterministic sampling per (job, cumulative rework round)
    rng = random.Random(f"{job.pk}:{max(job.total_rework_rounds, job.rework_round)}")

    if included_list is not None:
        candidates = sorted(
            {
                f
                for f in included_list
                if f >= start and (resolved_stop is None or f <= resolved_stop) and f not in deleted_set
            }
        )
        if not candidates:
            return []
        count = min(len(candidates), max(1, math.ceil(len(candidates) * rate / 100)))
        return sorted(rng.sample(candidates, count))

    if step == 1 and not deleted_set and resolved_stop is None:
        if job.frame_count <= 0:
            return []
        total = job.frame_count
        count = min(total, max(1, math.ceil(total * rate / 100)))
        return [start + offset for offset in sorted(rng.sample(range(total), count))]

    if resolved_stop is not None:
        if resolved_stop < start:
            return []
        raw_frames = range(start, resolved_stop + 1, step)
    else:
        if job.frame_count <= 0:
            return []
        raw_frames = range(start, start + job.frame_count * step, step)
    candidates = [f for f in raw_frames if f not in deleted_set]
    if not candidates:
        return []
    count = min(len(candidates), max(1, math.ceil(len(candidates) * rate / 100)))
    return sorted(rng.sample(candidates, count))


def ensure_qc2_sample(job: Job) -> AuditSample | None:
    """Job đang Chờ QC2 mà chưa có lượt QC2 đang chờ → tạo lượt mới. Trả về lượt QC2 (hoặc None)."""
    if job.status != JobStatus.PENDING_QC2:
        return None
    with transaction.atomic():
        batch = Batch.objects.select_for_update(of=("self",)).get(pk=job.batch_id)
        locked_job = Job.objects.select_for_update(of=("self",)).select_related("project", "batch").get(pk=job.pk)
        if locked_job.status != JobStatus.PENDING_QC2:
            return None
        pending = AuditSample.objects.filter(job=locked_job, result=AuditSample.Result.PENDING).first()
        if pending is not None:
            return pending
        project = locked_job.project
        audit = Audit.objects.filter(batch=batch, status=Audit.Status.IN_PROGRESS).first()
        if audit is None:
            try:
                with transaction.atomic():
                    audit = Audit.objects.create(
                        project=project,
                        batch=batch,
                        method=SamplingMethod.RANDOM,
                        sampling_rate=project.sampling_rate,
                        seed=0,
                        eligible_count=0,
                    )
            except IntegrityError:
                audit = Audit.objects.get(batch=batch, status=Audit.Status.IN_PROGRESS)
        try:
            with transaction.atomic():
                return AuditSample.objects.create(
                    audit=audit,
                    job=locked_job,
                    rework_round=max(locked_job.total_rework_rounds, locked_job.rework_round),
                    frames=pick_frames(locked_job, project.sampling_rate),
                    auditor=pick_auditor(locked_job),
                )
        except IntegrityError:
            return AuditSample.objects.get(job=locked_job, result=AuditSample.Result.PENDING)
