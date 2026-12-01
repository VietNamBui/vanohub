"""Diễn giải nhật ký (ActivityLog) của một job thành câu tiếng Việt cho mục "Lịch sử thay đổi".

Nhật ký lưu id người dùng và mã trạng thái; ở đây đổi ra tên người, tên trạng thái, ngày dd/mm.
"""

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from accounts.models import User

from .models import JobStatus

ROLE = {"annotator": "Anno", "qc1_reviewer": "QC1"}


def _status(value):
    try:
        return JobStatus(value).label
    except ValueError:
        return value or "—"


def _day(value):
    dt = parse_datetime(value) if isinstance(value, str) else value
    return timezone.localtime(dt).strftime("%d/%m") if dt else "—"


def describe(log, names):
    before, after = log.before or {}, log.after or {}

    def name(user_id):
        return names.get(user_id, f"#{user_id}") if user_id else None

    if log.action == "job.assign":
        parts = []
        for field, role in ROLE.items():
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
        return f"Đổi hạn: {_day(before.get('deadline'))} → {_day(after.get('deadline'))}"
    if log.action == "job.status":
        return f"Trạng thái: {_status(before.get('status'))} → {_status(after.get('status'))}"
    if log.action == "job.assign_qc2":
        return f"Giao QC2 cho {name(after.get('auditor'))} ({after.get('frames', '?')} frame mẫu)"
    if log.action == "qc2.assign_auditor":
        return f"Đổi QC2 phụ trách: {name(after.get('auditor_id')) or after.get('auditor')}"
    if log.action == "qc2.pass":
        return "QC2 đạt"
    if log.action == "qc2.reject":
        return f"QC2 trả về (vòng {after.get('rework_round', '?')}, {after.get('errors', 0)} lỗi)"
    if log.action == "job.deliver":
        return "Đã bàn giao (Deliver)"
    if log.action == "job.lock":
        return "Khoá job"
    if log.action == "job.unlock":
        return "Mở khoá job"
    if log.action == "job.resolve_escalation":
        return "Xử lý escalation, đặt lại số vòng sửa"
    return log.action


def job_history(job):
    """[{id, at, actor, action, summary, note}] — mới nhất trước."""
    logs = list(job.events.select_related("actor").order_by("-created_at", "-id"))
    ids = set()
    for log in logs:
        for data in (log.before or {}, log.after or {}):
            for key in ("annotator", "qc1_reviewer", "auditor", "auditor_id"):
                if isinstance(data.get(key), int):
                    ids.add(data[key])
    names = {u.pk: u.get_full_name() or u.username for u in User.objects.filter(pk__in=ids)}
    return [
        {
            "id": log.id,
            "at": log.created_at,
            "actor": (
                {
                    "id": log.actor.id,
                    "username": log.actor.username,
                    "full_name": log.actor.get_full_name() or log.actor.username,
                }
                if log.actor
                else None
            ),
            "action": log.action,
            "summary": describe(log, names),
            "note": log.note,
        }
        for log in logs
    ]


# ---------------------------------------------------------------- "Lịch sử" dạng các bước công việc

QC1_STATES = {JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING}
ANNO_STATES = {JobStatus.PENDING_ANNOTATION, JobStatus.ANNOTATING, JobStatus.REWORK}


def _brief(user):
    return (
        {"id": user.id, "username": user.username, "full_name": user.get_full_name() or user.username} if user else None
    )


def job_steps(job):
    """Các bước công việc của job theo thời gian (mẫu thiết kế "Lịch sử"):

    Giao job → Anno → QC1 trả về (lỗi) → Anno làm lại (lần 1) → … → bước đang làm → các bước chưa tới.
    Mỗi bước: {"label", "sub", "at", "who", "state": done | returned | removed | current | todo}.
    """
    from quality.models import ReviewError

    logs = list(job.events.select_related("actor").order_by("created_at", "id"))
    ids = set()
    for log in logs:
        for data in (log.before or {}, log.after or {}):
            for key in ("annotator", "qc1_reviewer", "auditor", "auditor_id", "by"):
                if isinstance(data.get(key), int):
                    ids.add(data[key])
    users = {u.pk: u for u in User.objects.filter(pk__in=ids)}
    errors = list(ReviewError.objects.filter(job=job).select_related("category").order_by("created_at"))

    def who(user_id, fallback=None):
        return _brief(users.get(user_id)) if user_id else _brief(fallback)

    def error_near(stage, at):
        """Loại lỗi QC ghi gần thời điểm trả về (nếu có)."""
        close = [e for e in errors if e.stage == stage and abs((e.created_at - at).total_seconds()) < 3600]
        return ", ".join(dict.fromkeys(e.category.name for e in close)) or None

    steps, returns = [], 0
    for log in logs:
        before, after = log.before or {}, log.after or {}
        if log.action == "job.assign":
            for field, role in (("annotator", "Anno"), ("qc1_reviewer", "QC1")):
                if field not in after or before.get(field) == after.get(field):
                    continue
                old, new = before.get(field), after.get(field)
                if new and not old:
                    label = "Giao job" if role == "Anno" else "Giao QC1"
                    steps.append({"label": label, "sub": None, "at": log.created_at, "who": who(new), "state": "done"})
                elif new:
                    prev = who(old)
                    steps.append(
                        {
                            "label": f"Giao lại {role}",
                            "sub": f"thay {prev['full_name'] if prev else '—'}",
                            "at": log.created_at,
                            "who": who(new),
                            "state": "done",
                        }
                    )
                else:
                    steps.append(
                        {"label": f"Gỡ {role}", "sub": None, "at": log.created_at, "who": who(old), "state": "removed"}
                    )
        elif log.action == "job.assign_qc2":
            steps.append(
                {
                    "label": "Giao QC2",
                    "sub": f"{after.get('frames', '?')} frame mẫu",
                    "at": log.created_at,
                    "who": who(after.get("auditor")),
                    "state": "done",
                }
            )
        elif log.action == "qc2.assign_auditor":
            auditor_id = after.get("auditor_id")
            auditor_who = who(auditor_id) if isinstance(auditor_id, int) else None
            if auditor_who is None and after.get("auditor"):
                auditor_who = {"id": None, "username": after["auditor"], "full_name": after["auditor"]}
            steps.append({"label": "Đổi QC2", "sub": None, "at": log.created_at, "who": auditor_who, "state": "done"})
        elif log.action == "job.status":
            old, new, by = before.get("status"), after.get("status"), after.get("by")
            if new == JobStatus.PENDING_QC1 and old in ANNO_STATES:
                if returns:
                    steps.append(
                        {
                            "label": f"Anno làm lại (lần {returns})",
                            "sub": f"Rework {returns} · completed",
                            "at": log.created_at,
                            "who": who(by, job.annotator),
                            "state": "done",
                        }
                    )
                else:
                    steps.append(
                        {
                            "label": "Anno",
                            "sub": "completed",
                            "at": log.created_at,
                            "who": who(by, job.annotator),
                            "state": "done",
                        }
                    )
            elif new == JobStatus.PENDING_QC2 and old in QC1_STATES:
                steps.append(
                    {
                        "label": "QC1",
                        "sub": "completed",
                        "at": log.created_at,
                        "who": who(by, job.qc1_reviewer),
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
                        "who": who(by, job.qc1_reviewer if stage == "qc1" else None),
                        "state": "returned",
                    }
                )
            elif new == JobStatus.APPROVED:
                steps.append(
                    {"label": "Audit (QC2)", "sub": "completed", "at": log.created_at, "who": who(by), "state": "done"}
                )
        elif log.action == "qc2.reject":
            returns += 1
            to_qc1 = (log.after or {}).get("to") == "qc1"
            sub = error_near("qc2", log.created_at)
            steps.append(
                {
                    "label": "QC2 trả về QC1" if to_qc1 else "QC2 trả về",
                    "sub": (f"{sub} · QC1 kiểm lại" if sub else "QC1 kiểm lại") if to_qc1 else sub,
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
        elif log.action == "job.deliver":
            steps.append(
                {"label": "Delivery", "sub": None, "at": log.created_at, "who": _brief(log.actor), "state": "done"}
            )

    # Bước đang làm + các bước chưa tới. Bước đang làm ghi lúc người giữ bắt đầu (job sang in progress)
    # và chú thích "Đang làm" / "Chưa bắt đầu".
    status = job.status

    def started_at(state):
        for log in reversed(logs):
            if log.action == "job.status" and (log.after or {}).get("status") == state:
                return log.created_at
        return None

    def with_progress(sub, doing, label="Đang làm"):
        note = label if doing else "Chưa bắt đầu"
        return f"{sub} · {note}" if sub else note

    sample = job.audit_samples.filter(result="pending").select_related("auditor").first()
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
    elif status in QC1_STATES:
        doing = status == JobStatus.QC1_REVIEWING
        current = {
            "label": "QC1",
            "sub": with_progress(None, doing, "Đang kiểm") if job.qc1_reviewer_id else "Chờ giao QC1",
            "who": _brief(job.qc1_reviewer),
            "at": started_at(JobStatus.QC1_REVIEWING) if doing else None,
        }
        rest = ["Audit (QC2)", "Delivery"]
    elif status == JobStatus.PENDING_QC2:
        current = {
            "label": "Audit (QC2)",
            "sub": with_progress(None, job.cvat_state == "in progress", "Đang chấm") if sample else "Chờ giao QC2",
            "who": _brief(sample.auditor) if sample else None,
        }
        rest = ["Delivery"]
    else:  # APPROVED
        current, rest = {"label": "Delivery", "sub": "Sẵn sàng Deliver", "who": None}, []
    if current:
        steps.append({"at": None, **current, "state": "current"})
    steps += [{"label": label, "sub": None, "at": None, "who": None, "state": "todo"} for label in rest]
    return steps
