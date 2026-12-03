"""Màn hình Annotator (thiết kế uxui_anno.pdf): Dashboard Anno · Job của tôi · Nộp / Nộp lại.

Mọi API chỉ thấy job mà người gọi đang là Anno (job.annotator = mình).

Nhóm "Job của tôi" (ĐỀ XUẤT, chưa chốt):
- Đang làm  = job ở bước Anno, chưa từng bị trả về;
- Cần sửa   = job ở bước Anno sau khi bị QC1 / QC2 trả về (vòng rework > 0, chưa nộp lại);
- Đã nộp    = job đã qua bước Anno (đang QC1, chờ QC2, đã duyệt, đã bàn giao).
"""

import contextlib
from datetime import datetime, time, timedelta

from django.db import transaction
from django.db.models import F, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import Cap, ProjectScopedViewMixin
from analytics.metrics import period_start
from analytics.production import daily_output, kpi_line, kpi_targets, output_between, start_of_today
from cvat_integration import auto_qc
from cvat_integration.client import CvatError
from cvat_integration.issues import qc1_errors
from cvat_integration.sync import sync_if_stale
from quality.models import ReviewError

from .models import STAGE_STATUSES, AnnotationSubmission, Job, JobStatus
from .serializers import JobDetailSerializer, JobSerializer
from .submissions import record_submission
from .transitions import cvat_client_for, move_job, start_job

ANNO_STATUSES = set(STAGE_STATUSES["annotation"])


def bucket(job):
    if job.status in ANNO_STATUSES:
        return "fix" if job.rework_round > 0 else "doing"
    return "submitted"


def last_return(job, issues=None):
    """Lần bị trả về gần nhất: {"stage": "QC1" | "QC2", "by", "at", "note"} — None nếu chưa từng bị trả về."""
    log = (
        job.events.filter(
            Q(action="job.status", after__status=JobStatus.REWORK)
            | Q(action="qc2.reject", after__status=JobStatus.REWORK)
        )
        .select_related("actor")
        .order_by("-created_at", "-id")
        .first()
    )
    if log is None:
        return None
    before = (log.before or {}).get("status")
    stage = "QC1" if log.action == "job.status" and before in STAGE_STATUSES["qc1"] else "QC2"
    by_id = (log.after or {}).get("by")
    by = None
    if by_id:
        from accounts.models import User

        by = User.objects.filter(pk=by_id).first()
    by = by or log.actor or (job.qc1_reviewer if stage == "QC1" else None)
    # Lỗi QC ghi quanh thời điểm trả về (cùng bước) → nội dung cần sửa.
    window = (log.created_at - timedelta(hours=1), log.created_at + timedelta(hours=1))
    errors = ReviewError.objects.filter(job=job, stage=stage.lower(), created_at__range=window).select_related(
        "category"
    )
    parts = []
    for error in errors.order_by("created_at"):
        text = error.category.name
        if error.location:
            text += f" · frame {error.location}"
        if error.description:
            text += f". {error.description}"
        parts.append(text)
    return {
        "stage": stage,
        "by": {"id": by.id, "username": by.username, "full_name": by.get_full_name() or by.username} if by else None,
        "at": log.created_at,
        "note": "\n".join(parts) or (log.note if log.note and "CVAT" not in log.note else ""),
        "issues": issues if issues is not None else job_issues(job),
    }


def serialize_job_issue(issue):
    """Biểu diễn một CvatIssue cho UI VanoHub (Anno / QC1 / QC2 / PM)."""
    return {
        "id": issue.cvat_issue_id,
        "frame": issue.frame,
        "message": issue.message,
        "defect_code": issue.defect_code,
        "primary_category": issue.primary_category,
        "severity": issue.severity,
        "frame_start": issue.frame_start,
        "frame_end": issue.frame_end,
        "track_id": issue.track_id,
        "shape_id": issue.shape_id,
        "resolved": issue.resolved,
        "cvat_resolved": issue.cvat_resolved,
        "tampered": issue.tampered,
        "source_missing": issue.source_missing,
        "created_at": issue.created_at,
        "by": (issue.owner.get_full_name() or issue.owner.username) if issue.owner else None,
        "resolved_by": (issue.resolved_by.get_full_name() or issue.resolved_by.username)
        if issue.resolved_by_id and issue.resolved_by
        else None,
        "resolved_at": issue.resolved_at,
    }


def job_issues(job):
    """Issue QC ghi trên CVAT vào job (không tính issue Auto QC hay issue Anno tự ghi): chưa sửa trước, rồi theo frame."""
    prefetched = getattr(job, "qc_issues", None)
    if prefetched is not None:
        rows = [
            i
            for i in prefetched
            if not i.is_auto_qc
            and (i.owner_id is None or (i.owner_id != job.annotator_id and i.owner_id != i.annotator_id))
        ]
    else:
        qs = job.cvat_issues.filter(is_auto_qc=False).exclude(owner_id__isnull=False, owner_id=F("annotator_id"))
        if job.annotator_id:
            qs = qs.exclude(owner_id=job.annotator_id)
        rows = list(qs.select_related("owner", "resolved_by"))
    rows.sort(key=lambda i: (i.resolved, i.frame, i.created_at, i.cvat_issue_id))
    return [serialize_job_issue(i) for i in rows]


def _my_jobs(view):
    return Job.objects.filter(project=view.project, annotator=view.request.user).select_related(
        "project", "batch", "dataset", "annotator", "qc1_reviewer"
    )


class MyJobsView(ProjectScopedViewMixin, APIView):
    """GET Job của tôi: [{...job, "bucket"}] + số lượng mỗi nhóm."""

    required_capabilities = {"*": Cap.ANNOTATE}

    def get(self, request, project_id):
        sync_if_stale(self.project, request.user)
        jobs = list(_my_jobs(self).order_by("deadline", "id"))
        data = JobSerializer(jobs, many=True, context={"request": request}).data
        for row, job in zip(data, jobs, strict=True):
            row["bucket"] = bucket(job)
            row["auto_qc"] = auto_qc.payload(job)
        counts = {key: sum(1 for j in jobs if bucket(j) == key) for key in ("doing", "submitted", "fix")}
        # Tab "Auto QC": job đang được tool kiểm hoặc tool vừa báo lỗi (chỉ Anno thấy).
        counts["autoqc"] = sum(
            1 for j in jobs if j.auto_qc_state in (auto_qc.RUNNING, auto_qc.ISSUES) and j.status in ANNO_STATUSES
        )
        order = {"fix": 0, "doing": 1, "submitted": 2}
        data = sorted(data, key=lambda r: order[r["bucket"]])
        return Response({"results": data, "counts": {"all": len(jobs), **counts}})


class MyJobDetailView(ProjectScopedViewMixin, APIView):
    required_capabilities = {"*": Cap.ANNOTATE}

    def get(self, request, project_id, pk):
        sync_if_stale(self.project, request.user)  # số object / trạng thái mới nhất từ CVAT (Anno vừa lưu)
        job = get_object_or_404(_my_jobs(self), pk=pk)
        data = JobDetailSerializer(job, context={"request": request}).data
        data["bucket"] = bucket(job)
        data["last_return"] = last_return(job, issues=data["issues"]) if job.rework_round else None
        data["auto_qc"] = auto_qc.payload(job, auto_qc_issues(job))
        return Response(data)


def auto_qc_issues(job):
    """Issue [AUTO-QC] tool ghi trên job: chưa sửa trước, rồi theo frame (chỉ màn Anno dùng)."""
    rows = sorted(job.cvat_issues.filter(is_auto_qc=True), key=lambda i: (i.resolved, i.frame, i.created_at))
    return [
        {
            "id": i.cvat_issue_id,
            "frame": i.frame,
            "message": i.message,
            "resolved": i.resolved,
            "created_at": i.created_at,
            "by": "Auto QC",
        }
        for i in rows
    ]


class MyJobAutoQcView(ProjectScopedViewMixin, APIView):
    """POST {"enabled": true|false} — Anno bật / tắt Auto QC cho job của mình (khi job còn ở bước Anno)."""

    required_capabilities = {"*": Cap.ANNOTATE}

    def post(self, request, project_id, pk):
        if not auto_qc.available():
            raise ValidationError("Tool Auto QC chưa được cấu hình.")
        enabled = request.data.get("enabled")
        if not isinstance(enabled, bool):
            raise ValidationError({"enabled": "Cần true hoặc false."})
        with transaction.atomic():
            job = get_object_or_404(_my_jobs(self).select_for_update(of=("self",)), pk=pk)
            if not auto_qc.payload(job)["can_toggle"]:
                raise ValidationError("Chỉ bật / tắt được khi job đang ở bước Anno và Auto QC không chạy.")
            job.auto_qc_enabled = enabled
            job.save(update_fields=["auto_qc_enabled", "updated_at"])
        return Response(auto_qc.payload(job, auto_qc_issues(job)))


class MyJobSubmitView(ProjectScopedViewMixin, APIView):
    """POST Nộp / Nộp lại: job chuyển sang Chờ QC1 (stage validation trên CVAT), người giữ job đổi sang QC1.

    Tương đương bấm "Finish the job" trên CVAT. CVAT lỗi → không đổi gì, báo lỗi để Anno thử lại
    (tránh lệch: VanoHub đã "Chờ QC1" mà CVAT vẫn ở annotation).
    """

    required_capabilities = {"*": Cap.ANNOTATE}

    def post(self, request, project_id, pk):
        with transaction.atomic():
            job = get_object_or_404(_my_jobs(self).select_for_update(of=("self",)), pk=pk)
            if job.annotator_id != request.user.id:
                raise PermissionDenied("Bạn không còn phụ trách job này.")
            if job.is_locked:
                raise ValidationError("Job đang bị khoá (quá hạn). Liên hệ PM để được mở lại.")
            if job.status not in ANNO_STATUSES:
                raise ValidationError("Job đã được nộp.")
            resubmit = job.rework_round > 0
            client = cvat_client_for(job)
            move_job(
                job,
                "validation",
                "new",
                request.user,
                f"Anno {'nộp lại' if resubmit else 'nộp'} trên VanoHub → chuyển sang QC1",
                client,
            )
            if client is not None:
                with contextlib.suppress(CvatError):  # sản lượng Anno = số object của job lúc nộp
                    job.object_count = client.count_job_objects(job.cvat_job_id)
            job.annotation_completed_at = timezone.now()
            job.save()
            record_submission(job, job.annotation_completed_at, job.object_count, AnnotationSubmission.Source.VANOHUB)
        job = get_object_or_404(_my_jobs(self), pk=pk)
        data = JobDetailSerializer(job, context={"request": request}).data
        data["bucket"] = bucket(job)
        data["last_return"] = None
        return Response(data)


class MyJobStartView(ProjectScopedViewMixin, APIView):
    """POST Anno bấm "Mở CVAT": job new / bị trả về → in progress (Đang annotate)."""

    required_capabilities = {"*": Cap.ANNOTATE}

    def post(self, request, project_id, pk):
        with transaction.atomic():
            job = get_object_or_404(_my_jobs(self).select_for_update(of=("self",)), pk=pk)
            if job.status in ANNO_STATUSES and not job.is_locked:
                start_job(job, "annotation", request.user, "Anno mở CVAT → bắt đầu làm (in progress)")
        return Response({"cvat_state": job.cvat_state, "status": job.status})


def _week_label(day):
    return f"T{day.isocalendar()[1]}"


class MyDashboardView(ProjectScopedViewMixin, APIView):
    """GET Dashboard Anno (công thức ĐỀ XUẤT, chưa chốt — xem docstring từng mục)."""

    required_capabilities = {"*": Cap.ANNOTATE}

    def get(self, request, project_id):
        project, user = self.project, request.user
        sync_if_stale(project, request.user)  # Anno vừa lưu trên CVAT → sản lượng hôm nay cập nhật ngay
        targets = kpi_targets(project)
        today_output = output_between(project, start_of_today()).get(user.id, {})
        days = max(7, min(int(request.query_params.get("days", 14) or 14), 31))
        mine = Job.objects.filter(project=project, annotator=user)

        return Response(
            {
                "unit": _unit(project),
                "kpi_today": kpi_line("anno", today_output, targets),
                # Sản lượng = tổng object của các job nộp trong ngày.
                "daily": [{"date": row["date"], "value": row["anno"]} for row in daily_output(project, user.id, days)],
                "target": targets["anno"],
                # Số lỗi sai: issue QC1 ghi trên CVAT vào job của mình, 30 ngày (1 issue = 1 lỗi).
                "errors": _errors(project, user),
                "fpy": _fpy(project, mine),
                "on_time": _on_time(mine),
                "held": _held(mine),
                # Tốc độ của mình: object / giờ làm thực tế (ClickHouse của CVAT); None = chưa kết nối ClickHouse.
                "speed": _my_speed(project, user),
            }
        )


def _errors(project, user, days=30):
    issues = list(qc1_errors(project, user, period_start(days)).order_by("-created_at"))
    open_count = sum(1 for i in issues if not i.resolved)
    return {
        "days": days,
        "total": len(issues),
        "open": open_count,
        "resolved": len(issues) - open_count,
        "recent": [
            {
                "id": i.cvat_issue_id,
                "job_id": i.job_id,
                "code": f"J-{i.job.cvat_job_id or i.job_id}",
                "frame": i.frame,
                "message": i.message,
                "resolved": i.resolved,
                "created_at": i.created_at,
            }
            for i in issues[:20]
        ],
    }


def _my_speed(project, user):
    from analytics.working_time import anno_speed

    def mine(start, end):
        data = anno_speed(project, start, end)
        if data is None:
            return None
        row = next((u for u in data["by_user"] if u["user"]["id"] == user.id), None)
        return row or {"objects": 0, "hours": 0, "per_hour": None}

    today = start_of_today()
    now = timezone.now() + timedelta(seconds=1)
    current = mine(today, now)
    if current is None:
        return None
    week = mine(today - timedelta(days=7), today)  # trung bình 7 ngày trước để so
    return {
        "per_hour": current["per_hour"],
        "objects": current["objects"],
        "hours": current["hours"],
        "week_per_hour": week["per_hour"] if week else None,
    }


def _unit(project):
    kind = (project.data_type or "").lower()
    return "cuboid" if "cuboid" in kind or "3d" in kind or "lidar" in kind else "object"


def _fpy(project, jobs, weeks=6):
    """FPY cá nhân theo tuần (CL01 + Edge Deviance + CL14 track FPY theo quyết định QC1 đầu tiên)."""
    from analytics.fpy import aggregate_fpy

    today = timezone.localtime().date()
    monday = today - timedelta(days=today.weekday())
    first = monday - timedelta(weeks=weeks - 1)
    job_list = list(jobs)
    rows = []
    for i in range(weeks):
        week_start = first + timedelta(weeks=i)
        w_start_dt = timezone.make_aware(datetime.combine(week_start, time.min))
        w_end_dt = timezone.make_aware(datetime.combine(week_start + timedelta(weeks=1), time.min))
        agg = aggregate_fpy(project, job_list, start=w_start_dt, end=w_end_dt)
        jf = agg["job_fpy"]
        rows.append(
            {
                "week": _week_label(week_start),
                "passed": jf["total"],
                "first_pass": jf["passed"],
                "edge_only": jf["edge_only"],
                "edge_deviance": jf["edge_deviance"],
                "value": jf["value"],
                "track_fpy": agg["track_fpy"],
            }
        )
    current = rows[-1]
    previous = next((r["value"] for r in reversed(rows[:-1]) if r["value"] is not None), None)
    return {
        "weeks": rows,
        "value": current["value"],
        "edge_deviance": current["edge_deviance"],
        "passed": current["passed"],
        "first_pass": current["first_pass"],
        "edge_only": current["edge_only"],
        "track_fpy": current["track_fpy"],
        "week": current["week"],
        "delta": round(current["value"] - previous, 1)
        if current["value"] is not None and previous is not None
        else None,
    }


def _on_time(jobs, weeks=5):
    """Nộp đúng hạn: job đã nộp (qua bước Anno) trong `weeks` tuần, nộp trước hạn của job."""
    today = timezone.localtime().date()
    monday = today - timedelta(days=today.weekday())
    first = monday - timedelta(weeks=weeks - 1)
    rows = {
        (first + timedelta(weeks=i)): {"week": _week_label(first + timedelta(weeks=i)), "on_time": 0, "late": 0}
        for i in range(weeks)
    }
    for done_at, deadline in jobs.filter(annotation_completed_at__isnull=False).values_list(
        "annotation_completed_at", "deadline"
    ):
        day = timezone.localtime(done_at).date()
        week = day - timedelta(days=day.weekday())
        if week in rows:
            rows[week]["on_time" if deadline is None or done_at <= deadline else "late"] += 1
    data = list(rows.values())
    on_time = sum(r["on_time"] for r in data)
    total = on_time + sum(r["late"] for r in data)
    best = max(data, key=lambda r: r["on_time"]) if total else None
    return {
        "weeks": data,
        "on_time": on_time,
        "total": total,
        "value": round(on_time * 100 / total, 1) if total else None,
        "best_week": best["week"] if best and best["on_time"] else None,
    }


def _held(jobs):
    held = list(jobs.filter(status__in=STAGE_STATUSES["annotation"], is_locked=False).order_by("deadline", "id"))
    rows = [
        {
            "id": j.pk,
            "code": f"J-{j.cvat_job_id or j.pk}",
            "bucket": bucket(j),
            "deadline": j.deadline,
            "is_overdue": j.is_overdue,
            "status": j.status,
        }
        for j in held
    ]
    rows.sort(key=lambda r: r["bucket"] != "fix")
    return {
        "total": len(rows),
        "fix": sum(1 for r in rows if r["bucket"] == "fix"),
        "doing": sum(1 for r in rows if r["bucket"] == "doing"),
        "jobs": rows[:3],
    }
