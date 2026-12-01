"""API cho thanh trên cùng của giao diện: chuông thông báo và ô tìm kiếm."""

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Protocol, TypedDict, cast

from django.db.models import Count, Max, Q
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import Cap, ProjectScopedViewMixin
from jobs.models import OPEN_STATUSES, STAGE_STATUSES, Job, JobStatus
from quality.models import Audit
from quality.qc2 import conclusion

from .models import Batch, Dataset, DataStatus
from .serializers import notification_prefs
from .views import member_rows

POSITION_LABEL = {"anno": "Anno", "qc1": "QC1", "qc2": "QC2"}
PM_PROGRESS_ALERT_KINDS = frozenset({"overdue", "due_soon", "audit", "audit_fail"})


class _ReadyBatchRow(Protocol):
    """Batch đã `.annotate(total, approved, delivered, last)` trong `compute_alerts`."""

    pk: int
    name: str
    total: int
    approved: int
    delivered: int
    last: datetime | None


class _NewTaskBatchRow(Protocol):
    """Batch đã `.annotate(assigned)` trong `compute_alerts`."""

    pk: int
    name: str
    created_at: datetime
    assigned: int


class _AlertItem(TypedDict):
    key: str
    kind: str
    title: str
    subtitle: str
    at: datetime
    link: dict[str, object]


def _hours(delta):
    hours = int(delta.total_seconds() // 3600)
    return f"{hours // 24} ngày" if hours >= 48 else f"{max(hours, 1)} giờ"


class ProjectAlertsView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/alerts/ — thông báo, tính từ dữ liệu hiện tại (không lưu bảng riêng).

    Mỗi thông báo có `key` cố định để giao diện nhớ đã đọc.
    - PM: toàn organization (overdue, rework, ready, audit, overload, new_task…), lọc theo Cấu hình → Chung.
    - Anno: chỉ job của mình (assigned, rework, due_soon, overdue).
    """

    required_capabilities = {"*": Cap.VIEW_PROJECT}

    def get(self, request, project_id):
        items = []
        if self.has_cap(Cap.VIEW_DASHBOARD):
            prefs = notification_prefs(self.project)
            allowed = {key for key, pref in prefs.items() if pref.get("app", True)}
            if not (request.user.notify_prefs or {}).get("progress", True):
                allowed -= PM_PROGRESS_ALERT_KINDS
            items += compute_alerts(self.project, allowed_kinds=allowed, limit=40)
        if self.has_cap(Cap.ANNOTATE):
            items += annotator_alerts(self.project, request.user)
        if self.has_cap(Cap.REVIEW_QC1):
            items += qc1_alerts(self.project, request.user)
        if self.has_cap(Cap.PERFORM_AUDIT):
            items += qc2_alerts(self.project, request.user)
        deduped = []
        seen = set()
        for item in sorted(items, key=lambda entry: entry["at"], reverse=True):
            if item["key"] not in seen:
                seen.add(item["key"])
                deduped.append(item)
        return Response(deduped[:40])


def _due_alerts(job, link, now, what):
    code = f"J-{job.cvat_job_id or job.pk}"
    if job.deadline and job.deadline < now:
        return [
            {
                "key": f"overdue:{job.pk}:{job.deadline.date()}",
                "kind": "overdue",
                "title": f"{code} quá hạn {_hours(now - job.deadline)}",
                "subtitle": f"{job.batch.name} · {what}",
                "at": job.deadline,
                "link": link,
            }
        ]
    if job.deadline and job.deadline < now + timedelta(hours=24):
        return [
            {
                "key": f"due_soon:{job.pk}:{job.deadline.date()}",
                "kind": "due_soon",
                "title": f"{code} sắp quá hạn",
                "subtitle": f"{job.batch.name} · hạn {timezone.localtime(job.deadline):%d/%m %H:%M}",
                "at": now,
                "link": link,
            }
        ]
    return []


def qc1_alerts(project, user):
    """QC1 (ĐỀ XUẤT): job mới vào hàng đợi (7 ngày), job cần kiểm lại, job sắp hạn / quá hạn."""
    now = timezone.now()
    wants_jobs = (user.notify_prefs or {}).get("progress", True)
    items = []
    queue = Job.objects.filter(
        project=project, qc1_reviewer=user, status__in=STAGE_STATUSES["qc1"], is_locked=False
    ).select_related("batch")
    for job in queue:
        code = f"J-{job.cvat_job_id or job.pk}"
        link = {"type": "qc1_job", "id": job.pk}
        changed = job.status_changed_at or job.updated_at
        if wants_jobs and job.rework_round:
            items.append(
                {
                    "key": f"recheck:{job.pk}:{job.rework_round}",
                    "kind": "rework",
                    "title": f"{code} cần kiểm lại (lần {job.rework_round})",
                    "subtitle": f"{job.batch.name} · Chờ QC1",
                    "at": changed,
                    "link": link,
                }
            )
        elif wants_jobs and changed >= now - timedelta(days=7):
            items.append(
                {
                    "key": f"qc1_new:{job.pk}:{changed:%Y%m%d%H%M}",
                    "kind": "assigned",
                    "title": f"{code} chờ kiểm",
                    "subtitle": f"{job.batch.name} · Anno đã nộp",
                    "at": changed,
                    "link": link,
                }
            )
        items += _due_alerts(job, link, now, "cần kiểm sớm")
    return items


def qc2_alerts(project, user):
    """QC2 (ĐỀ XUẤT): job mẫu được giao trong đợt audit đang mở, job mẫu sắp hạn / quá hạn."""
    from quality.models import Audit, AuditSample

    now = timezone.now()
    wants_jobs = (user.notify_prefs or {}).get("progress", True)
    items = []
    samples = AuditSample.objects.filter(
        audit__project=project, auditor=user, result=AuditSample.Result.PENDING, audit__status=Audit.Status.IN_PROGRESS
    ).select_related("job__batch", "audit")
    for sample in samples:
        job = sample.job
        code = f"J-{job.cvat_job_id or job.pk}"
        link = {"type": "qc2_audit", "id": sample.audit_id, "sample": sample.pk}
        if wants_jobs:
            items.append(
                {
                    "key": f"qc2_sample:{sample.pk}",
                    "kind": "audit",
                    "title": f"Được giao audit {code}",
                    "subtitle": f"{job.batch.name} · {len(sample.frames)} frame mẫu",
                    "at": job.status_changed_at or job.updated_at,
                    "link": link,
                }
            )
        items += _due_alerts(job, link, now, "chờ chấm")
    return items


def annotator_alerts(project, user):
    """Thông báo của Anno (ĐỀ XUẤT): được giao job mới (7 ngày gần đây), job bị trả về cần sửa,
    job sắp hạn (24 giờ) / quá hạn. Tắt "Giao job và trả về" trong Cài đặt → bỏ hai loại đầu."""
    from jobs.anno_views import last_return

    now = timezone.now()
    wants_jobs = (user.notify_prefs or {}).get("progress", True)
    items = []
    mine = Job.objects.filter(
        project=project, annotator=user, status__in=STAGE_STATUSES["annotation"], is_locked=False
    ).select_related("batch")
    for job in mine:
        code = f"J-{job.cvat_job_id or job.pk}"
        link = {"type": "my_job", "id": job.pk}
        due = f" · hạn {timezone.localtime(job.deadline):%d/%m}" if job.deadline else ""
        if wants_jobs and job.rework_round:
            back = last_return(job)
            items.append(
                {
                    "key": f"rework:{job.pk}:{job.rework_round}",
                    "kind": "rework",
                    "title": f"{back['stage'] if back else 'QC'} trả về {code} lần {job.rework_round}",
                    "subtitle": f"{job.batch.name} · Cần sửa",
                    "at": back["at"] if back else (job.status_changed_at or job.updated_at),
                    "link": link,
                }
            )
        elif wants_jobs and job.assigned_at and job.assigned_at >= now - timedelta(days=7):
            items.append(
                {
                    "key": f"assigned:{job.pk}:{job.assigned_at:%Y%m%d%H%M}",
                    "kind": "assigned",
                    "title": f"Được giao {code}",
                    "subtitle": f"{job.batch.name}{due}",
                    "at": job.assigned_at,
                    "link": link,
                }
            )
        if job.deadline and job.deadline < now:
            items.append(
                {
                    "key": f"overdue:{job.pk}:{job.deadline.date()}",
                    "kind": "overdue",
                    "title": f"{code} quá hạn {_hours(now - job.deadline)}",
                    "subtitle": f"{job.batch.name} · nộp sớm nhất có thể",
                    "at": job.deadline,
                    "link": link,
                }
            )
        elif job.deadline and job.deadline < now + timedelta(hours=24):
            items.append(
                {
                    "key": f"due_soon:{job.pk}:{job.deadline.date()}",
                    "kind": "due_soon",
                    "title": f"{code} sắp quá hạn",
                    "subtitle": f"{job.batch.name}{due} {timezone.localtime(job.deadline):%H:%M}",
                    "at": now,
                    "link": link,
                }
            )
    items.sort(key=lambda item: item["at"], reverse=True)
    return items[:40]


def compute_alerts(project, *, allowed_kinds=None, limit: int | None = 40):
    """Danh sách thông báo hiện tại của organization (mới nhất trước). Dùng cho chuông và email."""
    now = timezone.now()
    items: list[_AlertItem] = []
    wants = (lambda kind: True) if allowed_kinds is None else (lambda kind: kind in allowed_kinds)
    jobs = Job.objects.filter(project=project).select_related("batch")

    if wants("overdue"):
        for job in jobs.filter(deadline__lt=now, status__in=OPEN_STATUSES).order_by("-deadline")[:20]:
            if job.deadline is None:
                continue
            code = f"J-{job.cvat_job_id or job.pk}"
            items.append(
                {
                    "key": f"overdue:{job.pk}:{job.deadline.date()}",
                    "kind": "overdue",
                    "title": f"{code} quá hạn {_hours(now - job.deadline)}",
                    "subtitle": f"{job.batch.name} · {'Chờ giao lại' if job.is_locked else job.get_status_display()}",
                    "at": job.deadline,
                    "link": {"type": "job", "id": job.pk, "task": job.batch_id},
                }
            )
    if wants("due_soon"):
        for job in jobs.filter(
            deadline__gte=now, deadline__lt=now + timedelta(hours=24), status__in=OPEN_STATUSES
        ).order_by("deadline")[:20]:
            if job.deadline is None:
                continue
            code = f"J-{job.cvat_job_id or job.pk}"
            items.append(
                {
                    "key": f"due_soon:{job.pk}:{job.deadline.date()}",
                    "kind": "due_soon",
                    "title": f"{code} sắp quá hạn",
                    "subtitle": f"{job.batch.name} · hạn {timezone.localtime(job.deadline):%d/%m %H:%M}",
                    "at": now,
                    "link": {"type": "job", "id": job.pk, "task": job.batch_id},
                }
            )
    if wants("rework"):
        limit_rework = project.max_rework_rounds
        for job in jobs.filter(rework_round__gte=limit_rework, status__in=OPEN_STATUSES).order_by("-status_changed_at")[
            :10
        ]:
            code = f"J-{job.cvat_job_id or job.pk}"
            items.append(
                {
                    "key": f"rework:{job.pk}:{job.rework_round}",
                    "kind": "rework",
                    "title": f"{code} bị trả về lần {job.rework_round}",
                    "subtitle": f"{job.batch.name} · Chờ Anno sửa",
                    "at": job.status_changed_at or job.updated_at,
                    "link": {"type": "job", "id": job.pk, "task": job.batch_id},
                }
            )
    if wants("ready"):
        ready = (
            Batch.objects.filter(project=project)
            .exclude(status=DataStatus.DELIVERED)
            .annotate(
                total=Count("jobs"),
                approved=Count("jobs", filter=Q(jobs__status=JobStatus.APPROVED)),
                delivered=Count("jobs", filter=Q(jobs__status=JobStatus.DELIVERED)),
                last=Max("jobs__status_changed_at"),
            )
        )
        for batch in cast("Iterable[_ReadyBatchRow]", ready):
            if batch.total and batch.approved and batch.approved + batch.delivered == batch.total:
                items.append(
                    {
                        "key": f"ready:{batch.pk}:{batch.approved}",
                        "kind": "ready",
                        "title": batch.name,
                        "subtitle": "Sẵn sàng Deliver",
                        "at": batch.last or now,
                        "link": {"type": "queue", "tab": "done"},
                    }
                )
    if wants("audit") or wants("audit_fail"):
        for audit in Audit.objects.filter(
            project=project, status=Audit.Status.COMPLETED, completed_at__gte=now - timedelta(days=7)
        ).select_related("batch"):
            failed = conclusion(audit, project.audit_fail_error_rate)["verdict"] == "fail"
            kind = "audit_fail" if failed else "audit"
            if wants(kind):
                items.append(
                    {
                        "key": f"audit:{audit.pk}",
                        "kind": kind,
                        "title": f"Audit QC2 {audit.batch.name}",
                        "subtitle": "Không đạt — cân nhắc tăng % mẫu" if failed else "Đã đóng audit",
                        "at": audit.completed_at or now,
                        "link": {"type": "audit", "id": audit.pk},
                    }
                )
    if wants("cvat_unlinked") or wants("overload"):
        rows = member_rows(project)
        if wants("cvat_unlinked"):
            unlinked = [r for r in rows if not r["cvat_linked"]]
            if unlinked:
                items.append(
                    {
                        "key": f"cvat_unlinked:{len(unlinked)}:{now.date()}",
                        "kind": "cvat_unlinked",
                        "title": f"{len(unlinked)} thành viên chưa liên kết CVAT",
                        "subtitle": ", ".join(r["user"]["full_name"] for r in unlinked[:3])
                        + ("…" if len(unlinked) > 3 else ""),
                        "at": now,
                        "link": {"type": "cvat"},
                    }
                )
        if wants("overload"):
            for row in rows:
                if row["status"] == "overloaded":
                    name = row["user"]["full_name"]
                    items.append(
                        {
                            "key": f"overload:{row['user']['id']}:{now.date()}",
                            "kind": "overload",
                            "title": f"{name} đang quá tải",
                            "subtitle": f"{POSITION_LABEL[row['kpi']['key']]} · Đang giữ {row['held']['total']} job",
                            "at": now,
                            "link": {"type": "member", "id": row["user"]["id"]},
                        }
                    )
    if wants("new_task"):
        new_batches = Batch.objects.filter(project=project, created_at__gte=now - timedelta(days=3)).annotate(
            assigned=Count("jobs", filter=Q(jobs__annotator__isnull=False))
        )
        for new_batch in cast("Iterable[_NewTaskBatchRow]", new_batches):
            if new_batch.assigned == 0:
                items.append(
                    {
                        "key": f"new_task:{new_batch.pk}",
                        "kind": "new_task",
                        "title": f"{new_batch.name} vừa tạo",
                        "subtitle": "Chờ phân công Job",
                        "at": new_batch.created_at,
                        "link": {"type": "task", "id": new_batch.pk},
                    }
                )
    items.sort(key=lambda item: item["at"], reverse=True)
    return items if limit is None else items[:limit]


class ProjectSearchView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/search/?q= — tìm project, task, job (mã J-123 hoặc số), nhân sự.

    PM tìm toàn organization; Anno chỉ tìm trong job của mình (theo mã job hoặc tên task)."""

    required_capabilities = {"*": Cap.VIEW_PROJECT}

    def get(self, request, project_id):
        term = (request.query_params.get("q") or "").strip()
        empty = {"projects": [], "tasks": [], "jobs": [], "members": []}
        full = self.has_cap(Cap.VIEW_JOBS)
        personal = [cap for cap in (Cap.ANNOTATE, Cap.REVIEW_QC1, Cap.PERFORM_AUDIT) if self.has_cap(cap)]
        if not term or not (full or personal):
            return Response(empty)
        project = self.project
        digits = term.upper().removeprefix("J-").strip()
        job_q = Q(name__icontains=term) | Q(batch__name__icontains=term)
        if digits.isdigit():
            job_q |= Q(cvat_job_id=int(digits))
        jobs = Job.objects.filter(project=project).filter(job_q).select_related("batch").order_by("cvat_job_id")
        if not full:
            # Anno / QC1 / QC2: chỉ job của mình; "path" = trang mở job đó theo vai trò.
            from quality.models import AuditSample

            found, user = [], request.user
            if Cap.ANNOTATE in personal:
                found += [(j, f"anno/jobs?job={j.pk}") for j in jobs.filter(annotator=user)[:8]]
            if Cap.REVIEW_QC1 in personal:
                found += [(j, f"qc1/queue?job={j.pk}") for j in jobs.filter(qc1_reviewer=user)[:8]]
            if Cap.PERFORM_AUDIT in personal:
                samples = (
                    AuditSample.objects.filter(auditor=user, job__in=jobs)
                    .select_related("job__batch")
                    .order_by("-id")[:8]
                )
                found += [(s.job, f"qc2/audits/{s.audit_id}?sample={s.pk}") for s in samples]
            seen, rows = set(), []
            for j, path in found:
                if j.pk not in seen:
                    seen.add(j.pk)
                    rows.append(
                        {
                            "id": j.id,
                            "code": f"J-{j.cvat_job_id or j.pk}",
                            "task": j.batch_id,
                            "task_name": j.batch.name,
                            "path": path,
                        }
                    )
            return Response({**empty, "jobs": rows[:8]})
        jobs = jobs[:6]
        lowered = term.lower()
        members = [
            {"id": row["user"]["id"], "full_name": row["user"]["full_name"], "username": row["user"]["username"]}
            for row in member_rows(project)
            if lowered in row["user"]["full_name"].lower() or lowered in row["user"]["username"].lower()
        ][:6]
        return Response(
            {
                "projects": [
                    {"id": d.id, "name": d.name}
                    for d in Dataset.objects.filter(project=project, name__icontains=term)[:5]
                ],
                "tasks": [
                    {"id": b.id, "name": b.name, "dataset_name": b.dataset.name}
                    for b in Batch.objects.filter(project=project, name__icontains=term).select_related("dataset")[:6]
                ],
                "jobs": [
                    {"id": j.id, "code": f"J-{j.cvat_job_id or j.pk}", "task": j.batch_id, "task_name": j.batch.name}
                    for j in jobs
                ],
                "members": members,
            }
        )
