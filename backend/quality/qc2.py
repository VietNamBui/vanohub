"""QC2 theo frame (chốt 2026-11-25): MỌI job qua QC1 đều được QC2 kiểm, mỗi job kiểm ngẫu nhiên
`project.sampling_rate` % số frame (làm tròn lên, ít nhất 1 frame).

Mỗi lần job vào trạng thái Chờ QC2 (lần đầu hoặc sau rework) → một lượt QC2 (AuditSample) mới,
gom trong Audit đang mở của task (Batch). Frame được chọn cố định theo (job, vòng rework) nên
đồng bộ lại không làm đổi frame.
"""

import math
import random
from collections.abc import Iterable, Sequence
from typing import Any, Protocol

from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils import timezone

from accounts.models import Role, RoleAssignment, User, expand_roles
from jobs.models import DailyOutputRecord, Job, JobStatus, ObjectCountLog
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


def _resolve_issue_log_actors_bulk(
    jobs: Sequence[Job],
    issue_logs: list[tuple[int, int | None, Any]],
    qc1_by_job: dict[int, set[int]],
    qc2_by_job: dict[int, set[int]],
) -> None:
    if not issue_logs or not jobs:
        return
    job_by_id = {j.pk: j for j in jobs}
    project_ids = {j.project_id for j in jobs}
    actor_ids = sorted({actor_id for _, actor_id, _ in issue_logs if isinstance(actor_id, int)})
    raw_roles_by_pair: dict[tuple[int, int], list[str]] = {}
    for pid, uid, role in RoleAssignment.objects.filter(
        project_id__in=project_ids, user_id__in=actor_ids
    ).values_list("project_id", "user_id", "role"):
        raw_roles_by_pair.setdefault((pid, uid), []).append(role)

    referenced_issue_ids = sorted({
        iid
        for _, _, after in issue_logs
        if isinstance(after, dict)
        and isinstance((iid := after.get("job_issue_id")), int)
        and not isinstance(iid, bool)
    })
    issue_stages: dict[int, str] = {}
    if referenced_issue_ids:
        issue_stages = dict(JobIssue.objects.filter(pk__in=referenced_issue_ids).values_list("pk", "author_stage"))

    for jid, actor_id, after in issue_logs:
        if actor_id is None or jid not in job_by_id:
            continue
        job = job_by_id[jid]
        roles = expand_roles(raw_roles_by_pair.get((job.project_id, actor_id), ()))
        issue_id = after.get("job_issue_id") if isinstance(after, dict) else None
        issue_stage = issue_stages.get(issue_id) if isinstance(issue_id, int) else None
        has_qc1 = Role.QC1 in roles
        has_qc2 = Role.QC2 in roles
        qc1_ids = qc1_by_job[jid]
        qc2_ids = qc2_by_job[jid]
        if has_qc2 and not has_qc1:
            qc2_ids.add(actor_id)
        elif has_qc1 and not has_qc2:
            qc1_ids.add(actor_id)
        elif has_qc1 and has_qc2:
            if issue_stage == JobIssue.AuthorStage.QC2 or actor_id in qc2_ids:
                qc2_ids.add(actor_id)
            elif issue_stage == JobIssue.AuthorStage.QC1 or job.status not in (
                JobStatus.PENDING_QC2,
                JobStatus.APPROVED,
            ):
                qc1_ids.add(actor_id)
            else:
                qc2_ids.add(actor_id)
        elif issue_stage == JobIssue.AuthorStage.QC2 or job.status in (JobStatus.PENDING_QC2, JobStatus.APPROVED):
            qc2_ids.add(actor_id)
        else:
            qc1_ids.add(actor_id)


def get_stage_history_bulk(jobs: Sequence[Job]) -> dict[int, tuple[set[int], set[int], set[int]]]:
    """Trả về {job_id: (annotator_ids, qc1_ids, qc2_ids)} cho danh sách job mà không gây N+1."""
    if not jobs:
        return {}
    job_ids = [j.pk for j in jobs]
    ann_by_job: dict[int, set[int]] = {j.pk: ({j.annotator_id} if j.annotator_id else set()) for j in jobs}
    qc1_by_job: dict[int, set[int]] = {j.pk: ({j.qc1_reviewer_id} if j.qc1_reviewer_id else set()) for j in jobs}
    qc2_by_job: dict[int, set[int]] = {j.pk: set() for j in jobs}

    for jid, action, after, actor_id in (
        ActivityLog.objects.filter(job_id__in=job_ids, actor_id__isnull=False)
        .filter(
            Q(action__in=ANNOTATOR_EVENTS + QC1_EVENTS)
            | Q(action__in=("job.status", "job.assign"), after__event__in=ANNOTATOR_EVENTS)
            | Q(action="job.status", after__event__in=QC1_EVENTS)
            | Q(action="job.status", after__status__in=[JobStatus.ANNOTATING, JobStatus.PENDING_QC1])
        )
        .values_list("job_id", "action", "after", "actor_id")
    ):
        if jid is None or actor_id is None:
            continue
        event_name = after.get("event") if isinstance(after, dict) else None
        if action in QC1_EVENTS or event_name in QC1_EVENTS:
            qc1_by_job[jid].add(actor_id)
        elif action in ANNOTATOR_EVENTS or (
            isinstance(after, dict)
            and (
                event_name in ANNOTATOR_EVENTS
                or (action == "job.status" and after.get("status") in (JobStatus.ANNOTATING, JobStatus.PENDING_QC1))
            )
        ):
            ann_by_job[jid].add(actor_id)

    for jid, before, after in ActivityLog.objects.filter(
        job_id__in=job_ids, action__in=("job.assign", "job.import")
    ).values_list("job_id", "before", "after"):
        if jid is None:
            continue
        for payload in (before, after):
            if not isinstance(payload, dict):
                continue
            ann_id = payload.get("annotator")
            if isinstance(ann_id, int) and not isinstance(ann_id, bool):
                ann_by_job[jid].add(ann_id)
            qc1_id = payload.get("qc1_reviewer")
            if isinstance(qc1_id, int) and not isinstance(qc1_id, bool):
                qc1_by_job[jid].add(qc1_id)

    for jid, user_id in DailyOutputRecord.objects.filter(job_id__in=job_ids).values_list("job_id", "user_id"):
        if jid is not None and user_id is not None:
            ann_by_job[jid].add(user_id)
    for jid, user_id in ObjectCountLog.objects.filter(job_id__in=job_ids, annotator_id__isnull=False).values_list(
        "job_id", "annotator_id"
    ):
        if jid is not None and user_id is not None:
            ann_by_job[jid].add(user_id)

    for jid, stage, reported_by_id in ReviewError.objects.filter(
        job_id__in=job_ids, reported_by_id__isnull=False
    ).values_list("job_id", "stage", "reported_by_id"):
        if jid is None or reported_by_id is None:
            continue
        if stage == ReviewStage.QC1:
            qc1_by_job[jid].add(reported_by_id)
        elif stage == ReviewStage.QC2:
            qc2_by_job[jid].add(reported_by_id)

    for jid, auditor_id, reviewed_by_id in AuditSample.objects.filter(job_id__in=job_ids).values_list(
        "job_id", "auditor_id", "reviewed_by_id"
    ):
        if jid is None:
            continue
        if auditor_id:
            qc2_by_job[jid].add(auditor_id)
        if reviewed_by_id:
            qc2_by_job[jid].add(reviewed_by_id)

    for jid, author_stage, author_id in JobIssue.objects.filter(
        job_id__in=job_ids,
        authority_status=JobIssue.AuthorityStatus.VALID,
        author_id__isnull=False,
        author_stage__in=[JobIssue.AuthorStage.QC1, JobIssue.AuthorStage.QC2],
    ).values_list("job_id", "author_stage", "author_id"):
        if jid is None or author_id is None:
            continue
        if author_stage == JobIssue.AuthorStage.QC1:
            qc1_by_job[jid].add(author_id)
        elif author_stage == JobIssue.AuthorStage.QC2:
            qc2_by_job[jid].add(author_id)

    issue_logs = [
        (jid, actor_id, after)
        for jid, actor_id, after in ActivityLog.objects.filter(
            job_id__in=job_ids,
            action__in=("issue.resolve", "issue.reopen"),
            actor_id__isnull=False,
        ).values_list("job_id", "actor_id", "after")
        if jid is not None
    ]
    _resolve_issue_log_actors_bulk(jobs, issue_logs, qc1_by_job, qc2_by_job)

    return {jid: (ann_by_job[jid], qc1_by_job[jid], qc2_by_job[jid]) for jid in job_ids}


def get_stage_history(job: Job) -> tuple[set[int], set[int], set[int]]:
    """Trả về (annotator_ids, qc1_ids, qc2_ids) gồm cả người hiện tại và lịch sử đa giai đoạn của job."""
    return get_stage_history_bulk([job])[job.pk]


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


class FrameSampler(Protocol):
    """Giao diện cắm bộ chọn frame QC2 (random mặc định; stratified tuỳ chỉnh sau)."""

    def __call__(
        self,
        job: Job,
        candidates: list[int],
        count: int,
        rng: random.Random,
        /,
        *,
        audit: Audit | None = None,
    ) -> list[int]: ...


def _random_frame_sampler(
    job: Job,
    candidates: list[int],
    count: int,
    rng: random.Random,
    *,
    audit: Audit | None = None,
) -> list[int]:
    return sorted(rng.sample(candidates, count))


def _default_stratified_frame_sampler(
    job: Job,
    candidates: list[int],
    count: int,
    rng: random.Random,
    *,
    audit: Audit | None = None,
) -> list[int]:
    """Lấy mẫu phân tầng mặc định theo đoạn thời gian frame (sẵn sàng cắm thuật toán chuyên sâu qua register_frame_sampler)."""
    total = len(candidates)
    if count >= total:
        return list(candidates)
    picked: list[int] = []
    for idx in range(count):
        lo = (idx * total) // count
        hi = ((idx + 1) * total) // count
        stratum = candidates[lo:max(lo + 1, hi)]
        picked.append(rng.choice(stratum))
    return sorted(set(picked))


SAMPLERS: dict[str, FrameSampler] = {
    SamplingMethod.RANDOM: _random_frame_sampler,
    SamplingMethod.STRATIFIED: _default_stratified_frame_sampler,
}


def register_frame_sampler(method: str, sampler: FrameSampler) -> None:
    """Đăng ký bộ lấy mẫu frame tuỳ chỉnh (ví dụ stratified theo mật độ cuboid / kịch bản)."""
    SAMPLERS[method] = sampler


def qc2_candidates(project: Any) -> Any:
    """Ứng viên có vai trò QC2 (gồm cả PM kiêm QC2) đang hoạt động trong organization."""
    return (
        User.objects.filter(
            is_active=True,
            role_assignments__project=project,
            role_assignments__role__in=[Role.QC2, Role.PROJECT_MANAGER],
        )
        .distinct()
        .order_by("username")
    )


def pick_frames(
    job: Job,
    rate: int,
    *,
    method: str | None = None,
    audit: Audit | None = None,
    frame_step: int | None = None,
    deleted_frames: Iterable[int] | None = None,
    included_frames: Iterable[int] | None = None,
    stop_frame: int | None = None,
    meta: Any = None,
) -> list[int]:
    """Chọn cố định sampling_rate % frame hợp lệ của job theo (job.pk, max(total_rework_rounds, rework_round)).

    Hỗ trợ phương pháp lấy mẫu `random` (mặc định) hoặc `stratified` (qua SAMPLERS), cùng các bộ lọc
    `frame_step`, `deleted_frames`, `included_frames`, `stop_frame` mà vẫn bảo toàn kết quả định danh.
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

    effective_method = method or (audit.method if audit is not None else SamplingMethod.RANDOM)
    sampler = SAMPLERS.get(effective_method, _random_frame_sampler)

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
        return sampler(job, candidates, count, rng, audit=audit)

    if step == 1 and not deleted_set and resolved_stop is None:
        if job.frame_count <= 0:
            return []
        total = job.frame_count
        count = min(total, max(1, math.ceil(total * rate / 100)))
        if sampler is _random_frame_sampler:
            return [start + offset for offset in sorted(rng.sample(range(total), count))]
        candidates = [start + offset for offset in range(total)]
        return sampler(job, candidates, count, rng, audit=audit)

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
    return sampler(job, candidates, count, rng, audit=audit)


def default_rate(batch: Batch) -> int:
    override = getattr(batch.dataset, "sampling_rate_override", None)
    return int(override if override is not None else batch.project.sampling_rate)


def open_audit_for(job: Job, actor: Any = None) -> Audit:
    """Đợt audit đang mở của task chứa job — ưu tiên đợt phạm vi Task; chưa có thì tạo đợt phạm vi Task."""
    audit = (
        Audit.objects.filter(batch_id=job.batch_id, status=Audit.Status.IN_PROGRESS)
        .order_by("-scope", "id")
        .first()
    )
    if audit is not None:
        return audit
    project = job.project
    created_by = actor if actor and getattr(actor, "is_authenticated", False) else None
    try:
        with transaction.atomic():
            return Audit.objects.create(
                project=project,
                batch_id=job.batch_id,
                scope=Audit.Scope.TASK,
                method=project.sampling_method or SamplingMethod.RANDOM,
                stratify_by=project.stratify_by or "",
                sampling_rate=default_rate(job.batch),
                seed=0,
                eligible_count=0,
                created_by=created_by,
            )
    except IntegrityError:
        return Audit.objects.filter(
            batch_id=job.batch_id,
            scope=Audit.Scope.TASK,
            status=Audit.Status.IN_PROGRESS,
        ).get()


def ensure_qc2_sample(
    job: Job,
    *,
    auditor: User | None = None,
    actor: Any = None,
    audit: Audit | None = None,
) -> AuditSample | None:
    """Job đang Chờ QC2 mà chưa có lượt QC2 đang chờ → tạo lượt mới. Trả về lượt QC2 (hoặc None)."""
    if job.status != JobStatus.PENDING_QC2:
        return None
    with transaction.atomic():
        Batch.objects.select_for_update(of=("self",)).get(pk=job.batch_id)
        locked_job = (
            Job.objects.select_for_update(of=("self",))
            .select_related("project", "batch", "batch__dataset")
            .get(pk=job.pk)
        )
        if locked_job.status != JobStatus.PENDING_QC2:
            return None
        pending = AuditSample.objects.filter(job=locked_job, result=AuditSample.Result.PENDING).first()
        if pending is not None:
            return pending
        resolved_audit = audit or open_audit_for(locked_job, actor=actor)
        conflicts = four_eyes_conflicts(locked_job)
        chosen_auditor: User | None = None
        if auditor is not None and auditor.pk not in conflicts:
            chosen_auditor = auditor
        elif resolved_audit.auditor_id and resolved_audit.auditor_id not in conflicts:
            chosen_auditor = resolved_audit.auditor
        else:
            chosen_auditor = pick_auditor(locked_job)
        try:
            with transaction.atomic():
                return AuditSample.objects.create(
                    audit=resolved_audit,
                    job=locked_job,
                    rework_round=max(locked_job.total_rework_rounds, locked_job.rework_round),
                    frames=pick_frames(
                        locked_job,
                        resolved_audit.sampling_rate,
                        method=resolved_audit.method,
                        audit=resolved_audit,
                    ),
                    auditor=chosen_auditor,
                )
        except IntegrityError:
            return AuditSample.objects.get(job=locked_job, result=AuditSample.Result.PENDING)


def conclusion(audit: Audit, threshold: int) -> dict[str, Any]:
    """{"judged", "rejected", "pending", "error_rate", "verdict": pass | fail | None}."""
    counts = audit.samples.aggregate(
        judged=Count("id", filter=~Q(result=AuditSample.Result.PENDING)),
        rejected=Count("id", filter=Q(result=AuditSample.Result.REJECT)),
        pending=Count("id", filter=Q(result=AuditSample.Result.PENDING)),
    )
    judged = int(counts["judged"] or 0)
    rejected = int(counts["rejected"] or 0)
    pending = int(counts["pending"] or 0)
    rate = round(rejected * 100 / judged, 1) if judged else None
    verdict = None if rate is None else ("pass" if rate <= threshold else "fail")
    return {"judged": judged, "rejected": rejected, "pending": pending, "error_rate": rate, "verdict": verdict}


def maybe_close(audit: Audit) -> bool:
    """Đóng đợt audit khi đã chấm xong toàn bộ mẫu.

    - Đợt phạm vi Job (`scope="job"`): chốt ngay khi không còn mẫu `pending`.
    - Đợt phạm vi Task do PM chủ động tạo (`scope="task"`, có `auditor`): chốt khi không còn mẫu `pending`
      và mọi job trong task đã `approved` / `delivered`.
    - Đợt phạm vi Task mặc định theo vòng đời task (`scope="task"`, `auditor=None`): giữ `in_progress` cho tới khi
      task được bàn giao (`Delivery`).
    """
    if audit.status != Audit.Status.IN_PROGRESS:
        return False
    if audit.scope == Audit.Scope.TASK and audit.auditor_id is None:
        return False
    samples = audit.samples.all()
    if not samples.exists() or samples.filter(result=AuditSample.Result.PENDING).exists():
        return False
    if audit.scope == Audit.Scope.TASK and audit.batch.jobs.exclude(
        status__in=[JobStatus.APPROVED, JobStatus.DELIVERED]
    ).exists():
        return False
    audit.status = Audit.Status.COMPLETED
    audit.completed_at = timezone.now()
    audit.save(update_fields=["status", "completed_at"])
    return True


def assign_qc2_sample(
    project: Any,
    sample: AuditSample,
    job: Job,
    *,
    auditor: User,
    actor: Any,
    note: str = "",
) -> AuditSample:
    """Kiểm tra luật 4-eyes / khoá / issue chặn rồi phân (lại) auditor QC2 cho lượt AuditSample."""
    from rest_framework.exceptions import ValidationError

    from accounts.datetime_utils import app_timezone
    from jobs.services import ensure_editable, ensure_not_escalated
    from projects.notifications import notify_assigned, notify_unassigned

    from .issues import acceptance_blocking_issues

    ensure_editable(job)
    ensure_not_escalated(job)
    if auditor.pk in four_eyes_conflicts(job):
        raise ValidationError("Luật bốn mắt: QC2 không được là Anno / QC1 của chính job đó.")
    blockers = acceptance_blocking_issues(job)
    if blockers:
        ids_str = ", ".join(f"#{b.cvat_issue_id}" for b in blockers[:5])
        raise ValidationError(f"Không thể giao QC2 vì còn {len(blockers)} issue chưa xử lý ({ids_str}).")

    prev_auditor = sample.auditor
    if sample.auditor_id != auditor.pk:
        sample.auditor = auditor
        sample.save(update_fields=["auditor"])

    ActivityLog.record(
        project=project,
        actor=actor,
        action="qc2.assign_auditor",
        target=job,
        job=job,
        before={
            "auditor": prev_auditor.username if prev_auditor else None,
            "auditor_id": prev_auditor.pk if prev_auditor else None,
        },
        after={
            "auditor": auditor.username,
            "auditor_id": auditor.pk,
            "frames": len(sample.frames),
        },
        note=note,
    )
    with timezone.override(app_timezone()):
        if prev_auditor is not None and prev_auditor.pk != auditor.pk:
            notify_unassigned(
                project,
                job,
                prev_auditor,
                role_label="QC2",
                reason=note,
                actor=actor,
            )
        if prev_auditor is None or prev_auditor.pk != auditor.pk:
            notify_assigned(
                project,
                job,
                auditor,
                role_label="QC2",
                actor=actor,
                reason=note,
            )
    return sample
