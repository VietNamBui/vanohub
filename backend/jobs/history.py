"""Diễn giải nhật ký (ActivityLog) của một job thành lịch sử thay đổi và tiến trình các bước."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from accounts.datetime_utils import app_timezone
from accounts.models import User

from .models import Job, JobStatus

ROLE_LABELS = {"annotator": "Anno", "qc1_reviewer": "QC1"}
QC1_STATES = {JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING, JobStatus.QC1_PASSED}
ANNO_STATES = {JobStatus.PENDING_ANNOTATION, JobStatus.ANNOTATING, JobStatus.REWORK}


def _status_label(value: Any) -> str:
    try:
        return str(JobStatus(str(value)).label)
    except ValueError:
        return str(value) if value else "—"


def _day_str(value: Any) -> str:
    dt = parse_datetime(value) if isinstance(value, str) else value
    return timezone.localtime(dt, app_timezone()).strftime("%d/%m") if dt else "—"


def _brief(user: User | None) -> dict[str, Any] | None:
    if user is None:
        return None
    return {"id": user.id, "username": user.username, "full_name": user.get_full_name() or user.username}


def describe(log: Any, names: dict[int, str]) -> str:
    before = log.before if isinstance(log.before, dict) else {}
    after = log.after if isinstance(log.after, dict) else {}

    def name(val: Any) -> str | None:
        if isinstance(val, int) and not isinstance(val, bool):
            return names.get(val, f"#{val}")
        if isinstance(val, str) and val:
            return val
        return None

    if log.action == "job.assign":
        parts: list[str] = []
        for field, role in ROLE_LABELS.items():
            if field not in after:
                continue
            old, new = name(before.get(field)), name(after.get(field))
            if old == new:
                continue
            if old and new:
                parts.append(f"Đổi {role}: {old} → {new}")
            elif new:
                parts.append(f"Giao {role} cho {new}")
            else:
                parts.append(f"Gỡ {old} khỏi {role}")
        if after.get("unlocked"):
            parts.append("mở khoá job")
        return "; ".join(parts) or "Cập nhật người phụ trách"
    if log.action == "job.deadline":
        return f"Đổi hạn: {_day_str(before.get('deadline'))} → {_day_str(after.get('deadline'))}"
    if log.action == "job.status":
        if after.get("sub_action") == "job.deliver" or after.get("status") == JobStatus.DELIVERED:
            return "Đã bàn giao (Deliver)"
        return f"Trạng thái: {_status_label(before.get('status'))} → {_status_label(after.get('status'))}"
    if log.action == "qc1.start":
        return "Bắt đầu kiểm QC1"
    if log.action == "qc1.pass":
        return "QC1 đạt → chuyển sang QC2"
    if log.action == "qc1.reject":
        return f"QC1 trả về (vòng {after.get('rework_round', '?')}, {after.get('errors', 0)} lỗi)"
    if log.action == "qc2.assign_auditor":
        auditor_label = name(after.get("auditor_id") or after.get("auditor")) or "—"
        if after.get("frames") is not None:
            return f"Giao QC2 cho {auditor_label} ({after.get('frames')} frame mẫu)"
        return f"Đổi QC2 phụ trách: {auditor_label}"
    if log.action == "qc2.pass":
        return "QC2 đạt"
    if log.action == "qc2.reject":
        return f"QC2 trả về (vòng {after.get('rework_round', '?')}, {after.get('errors', 0)} lỗi)"
    if log.action == "batch.deliver":
        return "Đã bàn giao (Deliver)"
    if log.action == "job.lock":
        return "Khoá job"
    if log.action == "job.unlock":
        return "Mở khoá job"
    if log.action == "job.resolve_escalation":
        return "Xử lý escalation, đặt lại số vòng sửa"
    return str(log.action)


def job_history(job: Job) -> list[dict[str, Any]]:
    """[{id, at, actor, action, summary, note}] — mới nhất trước."""
    logs = list(job.events.select_related("actor").order_by("-created_at", "-id"))
    ids: set[int] = set()
    for log in logs:
        for data in (log.before or {}, log.after or {}):
            if not isinstance(data, dict):
                continue
            for key in ("annotator", "qc1_reviewer", "auditor", "auditor_id"):
                val = data.get(key)
                if isinstance(val, int) and not isinstance(val, bool):
                    ids.add(val)
    names = {u.pk: u.get_full_name() or u.username for u in User.objects.filter(pk__in=ids)}
    return [
        {
            "id": log.id,
            "at": log.created_at,
            "actor": _brief(log.actor),
            "action": log.action,
            "summary": describe(log, names),
            "note": log.note,
        }
        for log in logs
    ]


def job_steps(job: Job) -> list[dict[str, Any]]:
    """Các bước công việc của job theo thời gian: done | returned | removed | current | todo."""
    from quality.models import ReviewError

    logs = list(job.events.select_related("actor").order_by("created_at", "id"))
    ids: set[int] = set()
    for log in logs:
        for data in (log.before or {}, log.after or {}):
            if not isinstance(data, dict):
                continue
            for key in ("annotator", "qc1_reviewer", "auditor", "auditor_id", "by"):
                val = data.get(key)
                if isinstance(val, int) and not isinstance(val, bool):
                    ids.add(val)
    users = {u.pk: u for u in User.objects.filter(pk__in=ids)}
    errors = list(ReviewError.objects.filter(job=job).select_related("category").order_by("created_at"))

    def who(user_id: Any, fallback: User | None = None) -> dict[str, Any] | None:
        if isinstance(user_id, int) and not isinstance(user_id, bool):
            return _brief(users.get(user_id))
        return _brief(fallback)

    def error_near(stage: str, at: Any) -> str | None:
        near = [e for e in errors if e.stage == stage and abs((e.created_at - at).total_seconds()) < 3600]
        if not near:
            return None
        first = near[0]
        loc = f" · frame {first.location}" if first.location else ""
        more = f" (+{len(near) - 1})" if len(near) > 1 else ""
        return f"{first.category.name}{loc}{more}"

    steps: list[dict[str, Any]] = []
    returns = 0
    for log in logs:
        before = log.before if isinstance(log.before, dict) else {}
        after = log.after if isinstance(log.after, dict) else {}
        if log.action == "job.assign":
            for field, label in (("annotator", "Giao job"), ("qc1_reviewer", "Giao QC1")):
                if field not in after or after.get(field) == before.get(field):
                    continue
                if after.get(field):
                    steps.append(
                        {
                            "label": label,
                            "sub": "Đổi người nhận" if before.get(field) else None,
                            "at": log.created_at,
                            "who": who(after[field]),
                            "state": "done",
                        }
                    )
                else:
                    steps.append(
                        {
                            "label": f"Gỡ {ROLE_LABELS[field]}",
                            "sub": None,
                            "at": log.created_at,
                            "who": who(before.get(field)),
                            "state": "removed",
                        }
                    )
        elif log.action == "qc2.assign_auditor":
            frames = after.get("frames", "?")
            steps.append(
                {
                    "label": "Giao QC2",
                    "sub": f"{frames} frame mẫu" if frames != "?" else None,
                    "at": log.created_at,
                    "who": who(after.get("auditor_id"), log.actor),
                    "state": "done",
                }
            )
        elif log.action == "qc1.pass":
            steps.append(
                {
                    "label": "QC1",
                    "sub": "completed",
                    "at": log.created_at,
                    "who": _brief(log.actor) or _brief(job.qc1_reviewer),
                    "state": "done",
                }
            )
        elif log.action == "qc1.reject":
            returns += 1
            steps.append(
                {
                    "label": "QC1 trả về",
                    "sub": error_near("qc1", log.created_at),
                    "at": log.created_at,
                    "who": _brief(log.actor) or _brief(job.qc1_reviewer),
                    "state": "returned",
                }
            )
        elif log.action == "qc2.reject":
            returns += 1
            steps.append(
                {
                    "label": "QC2 trả về",
                    "sub": error_near("qc2", log.created_at),
                    "at": log.created_at,
                    "who": _brief(log.actor),
                    "state": "returned",
                }
            )
        elif log.action == "qc2.pass":
            steps.append(
                {
                    "label": "Audit (QC2)",
                    "sub": "completed",
                    "at": log.created_at,
                    "who": _brief(log.actor),
                    "state": "done",
                }
            )
        elif log.action == "batch.deliver" or (
            log.action == "job.status" and after.get("status") == JobStatus.DELIVERED
        ):
            steps.append({"label": "Delivery", "sub": None, "at": log.created_at, "who": _brief(log.actor), "state": "done"})
        elif log.action == "job.status":
            old, new, by = before.get("status"), after.get("status"), after.get("by")
            if new == JobStatus.PENDING_QC1 and old in ANNO_STATES:
                if returns:
                    steps.append(
                        {
                            "label": f"Anno làm lại (lần {returns})",
                            "sub": f"Rework {returns} · completed",
                            "at": log.created_at,
                            "who": who(by, log.actor or job.annotator),
                            "state": "done",
                        }
                    )
                else:
                    steps.append(
                        {
                            "label": "Anno",
                            "sub": "completed",
                            "at": log.created_at,
                            "who": who(by, log.actor or job.annotator),
                            "state": "done",
                        }
                    )
            elif new in (JobStatus.PENDING_QC2, JobStatus.QC1_PASSED) and old in QC1_STATES:
                steps.append(
                    {
                        "label": "QC1",
                        "sub": "completed",
                        "at": log.created_at,
                        "who": who(by, log.actor or job.qc1_reviewer),
                        "state": "done",
                    }
                )
            elif new == JobStatus.REWORK:
                returns += 1
                stage = "qc1" if old in QC1_STATES else "qc2"
                steps.append(
                    {
                        "label": f"{stage.upper()} trả về",
                        "sub": error_near(stage, log.created_at),
                        "at": log.created_at,
                        "who": who(by, log.actor or (job.qc1_reviewer if stage == "qc1" else None)),
                        "state": "returned",
                    }
                )
            elif new == JobStatus.APPROVED:
                steps.append(
                    {"label": "Audit (QC2)", "sub": "completed", "at": log.created_at, "who": who(by, log.actor), "state": "done"}
                )

    status = job.status

    def started_at(target_state: str) -> Any:
        for log in reversed(logs):
            after = log.after if isinstance(log.after, dict) else {}
            if log.action in ("job.status", "qc1.start") and after.get("status") == target_state:
                return log.created_at
        return None

    def with_progress(sub: str | None, doing: bool, doing_label: str = "Đang làm") -> str:
        note = doing_label if doing else "Chưa bắt đầu"
        return f"{sub} · {note}" if sub else note

    sample = job.audit_samples.filter(result="pending").select_related("auditor").order_by("-id").first()
    current: dict[str, Any] | None = None
    rest: list[str] = []
    if status == JobStatus.DELIVERED:
        current, rest = None, []
    elif status in ANNO_STATES:
        if not job.annotator_id:
            current = {"label": "Giao job", "sub": "Chờ giao người", "who": None}
        else:
            doing = status == JobStatus.ANNOTATING
            current = {
                "label": f"Anno làm lại (lần {returns})" if returns else "Anno",
                "sub": with_progress(f"Rework {returns}" if returns else None, doing),
                "who": _brief(job.annotator),
                "at": started_at(JobStatus.ANNOTATING) if doing else None,
            }
        rest = ["QC1", "Audit (QC2)", "Delivery"]
    elif status in (JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING):
        doing = status == JobStatus.QC1_REVIEWING
        current = {
            "label": "QC1",
            "sub": with_progress(None, doing, "Đang kiểm") if job.qc1_reviewer_id else "Chờ giao QC1",
            "who": _brief(job.qc1_reviewer),
            "at": started_at(JobStatus.QC1_REVIEWING) if doing else None,
        }
        rest = ["Audit (QC2)", "Delivery"]
    elif status in (JobStatus.PENDING_QC2, JobStatus.QC1_PASSED):
        current = {
            "label": "Audit (QC2)",
            "sub": with_progress(None, job.cvat_state == "in progress", "Đang chấm")
            if (sample and sample.auditor_id)
            else "Chờ giao QC2",
            "who": _brief(sample.auditor) if sample else None,
        }
        rest = ["Delivery"]
    else:
        current, rest = {"label": "Delivery", "sub": "Sẵn sàng Deliver", "who": None}, []

    if current:
        steps.append({"at": None, **current, "state": "current"})
    steps.extend({"label": label, "sub": None, "at": None, "who": None, "state": "todo"} for label in rest)
    return steps


def job_qc_issues_payload(job: Job) -> list[dict[str, Any]]:
    """Issue hợp lệ do QC1/QC2 tạo trên CVAT (từ quality.JobIssue): chưa giải quyết trước, rồi theo frame."""
    from quality.models import JobIssue

    qs = (
        JobIssue.objects.filter(
            job=job,
            authority_status=JobIssue.AuthorityStatus.VALID,
            source_missing=False,
            author_stage__in=[JobIssue.AuthorStage.QC1, JobIssue.AuthorStage.QC2],
        )
        .exclude(status=JobIssue.Status.NOT_AN_ISSUE)
        .select_related("author")
    )
    if job.annotator_id:
        qs = qs.exclude(author_id=job.annotator_id)
    rows = list(qs)
    rows.sort(key=lambda i: (i.status == JobIssue.Status.RESOLVED, i.frame_number, i.created_at))
    return [
        {
            "id": i.cvat_issue_id,
            "frame": i.frame_number,
            "message": i.message,
            "resolved": i.status == JobIssue.Status.RESOLVED,
            "created_at": i.created_at,
            "by": (i.author.get_full_name() or i.author.username) if i.author else None,
        }
        for i in rows
    ]


def last_return_for_job(job: Job) -> dict[str, Any] | None:
    """Lần bị trả về gần nhất: {"stage": "QC1" | "QC2", "by", "at", "note", "issues"}."""
    from django.db.models import Q

    from quality.models import ReviewError

    from .models import STAGE_STATUSES

    log = (
        job.events.filter(
            Q(action__in=["qc1.reject", "qc2.reject"]) | Q(action="job.status", after__status=JobStatus.REWORK)
        )
        .select_related("actor")
        .order_by("-created_at", "-id")
        .first()
    )
    if log is None:
        return None
    before = log.before if isinstance(log.before, dict) else {}
    after = log.after if isinstance(log.after, dict) else {}
    if log.action == "qc1.reject":
        stage = "QC1"
    elif log.action == "qc2.reject":
        stage = "QC2"
    else:
        stage = "QC1" if before.get("status") in STAGE_STATUSES["qc1"] else "QC2"

    by: User | None = None
    by_id = after.get("by")
    if isinstance(by_id, int) and not isinstance(by_id, bool):
        by = User.objects.filter(pk=by_id).first()
    by = by or log.actor or (job.qc1_reviewer if stage == "QC1" else None)

    window = (log.created_at - timedelta(hours=1), log.created_at + timedelta(hours=1))
    errors = (
        ReviewError.objects.filter(job=job, stage=stage.lower(), is_voided=False, created_at__range=window)
        .select_related("category")
        .order_by("created_at")
    )
    parts: list[str] = []
    for error in errors:
        text = error.category.name
        if error.location:
            text += f" · frame {error.location}"
        elif error.frame_number is not None:
            text += f" · frame {error.frame_number}"
        if error.description:
            text += f". {error.description}"
        parts.append(text)
    fallback_note = log.note if (log.note and "CVAT" not in log.note) else ""
    return {
        "stage": stage,
        "by": _brief(by),
        "at": log.created_at,
        "note": "\n".join(parts) or fallback_note,
        "issues": job_qc_issues_payload(job),
    }
