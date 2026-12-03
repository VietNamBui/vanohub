"""Màn hình QC1 (thiết kế uxui_v2.pdf): Dashboard QC1 · Hàng đợi QC1 · Đạt QC1 / Trả về.

Chỉ thấy job mình là QC1 (job.qc1_reviewer = mình). Nhóm trong hàng đợi (ĐỀ XUẤT, chưa chốt):
- Chờ kiểm     = job ở bước QC1, state new, chưa từng bị trả về;
- Đang kiểm    = job ở bước QC1, state in progress (đã mở trên CVAT), chưa từng bị trả về;
- Cần kiểm lại = job ở bước QC1 sau khi đã bị trả về (Anno nộp lại, hoặc QC2 trả về cho QC1 kiểm lại);
- Đã xử lý     = job mình đã cho Đạt / Trả về và giờ đã sang bước khác.
"""

from datetime import datetime, time, timedelta
from typing import Any, cast

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.serializers import ProjectScopedPrimaryKeyRelatedField
from cvat_integration.client import CvatError
from cvat_integration.fpy_snapshot import capture_first_qc1_snapshot, prefetch_first_qc1_snapshot_inputs
from cvat_integration.sync import sync_if_stale
from projects.models import ActivityLog
from quality.models import AuditSample, ErrorCategory, ReviewError, ReviewStage

from .models import STAGE_STATUSES, FirstQc1Result, Job, JobStatus
from .serializers import JobDetailSerializer, JobSerializer
from .transitions import CvatUnavailable, cvat_client_for, move_job, start_job

QC1_STATUSES = set(STAGE_STATUSES["qc1"])


def decision_logs(project, user, start=None):
    """Các lần mình kết luận QC1 (Đạt → Chờ QC2, Trả về → Rework): ActivityLog "job.status" có after.by = mình."""
    logs = ActivityLog.objects.filter(
        project=project,
        action="job.status",
        after__by=user.id,
        before__status__in=list(QC1_STATUSES),
        after__status__in=[JobStatus.PENDING_QC2, JobStatus.REWORK],
    )
    if start:
        logs = logs.filter(created_at__gte=start)
    return logs


def bucket(job, processed_ids):
    if job.status in QC1_STATUSES:
        if job.rework_round > 0:
            return "recheck"
        return "doing" if job.status == JobStatus.QC1_REVIEWING else "waiting"
    return "done" if job.pk in processed_ids else None


def _queryset(view):
    user = view.request.user
    processed = set(decision_logs(view.project, user).values_list("job_id", flat=True))
    jobs = (
        Job.objects.filter(project=view.project, qc1_reviewer=user)
        .filter(Q(status__in=QC1_STATUSES) | Q(pk__in=processed))
        .select_related("project", "batch", "dataset", "annotator", "qc1_reviewer")
    )
    return jobs, processed


class Qc1JobsView(ProjectScopedViewMixin, APIView):
    """GET Hàng đợi QC1: [{...job, "bucket"}] + số lượng mỗi nhóm."""

    required_capabilities = {"*": Cap.REVIEW_QC1}

    def get(self, request, project_id):
        sync_if_stale(self.project, request.user)
        jobs, processed = _queryset(self)
        jobs = list(jobs.order_by("deadline", "id"))
        data = JobSerializer(jobs, many=True, context={"request": request}).data
        for row, job in zip(data, jobs, strict=True):
            row["bucket"] = bucket(job, processed)
        order = {"recheck": 0, "doing": 1, "waiting": 2, "done": 3}
        data = sorted(data, key=lambda r: order[r["bucket"]])
        counts = {key: sum(1 for r in data if r["bucket"] == key) for key in order}
        return Response({"results": data, "counts": {"all": len(data), **counts}})


def _detail(view, job, processed):
    data = JobDetailSerializer(job, context={"request": view.request}).data
    data["bucket"] = bucket(job, processed)
    data["last_return"] = None
    if job.status in QC1_STATUSES and job.rework_round:
        from .anno_views import last_return

        data["last_return"] = last_return(job, issues=data["issues"])
    return data


class Qc1JobDetailView(ProjectScopedViewMixin, APIView):
    required_capabilities = {"*": Cap.REVIEW_QC1}

    def get(self, request, project_id, pk):
        sync_if_stale(self.project, request.user)
        jobs, processed = _queryset(self)
        return Response(_detail(self, get_object_or_404(jobs, pk=pk), processed))


class Qc1ErrorSerializer(serializers.Serializer):
    category = ProjectScopedPrimaryKeyRelatedField(
        ErrorCategory.objects.filter(is_active=True),
        does_not_exist="Danh mục lỗi không thuộc organization này.",
    )
    location = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    description = serializers.CharField(max_length=1000)

    def validate_category(self, category):
        if category.project_id != self.context["project"].id:
            raise serializers.ValidationError("Danh mục lỗi không thuộc organization này.")
        if category.applies_to == ErrorCategory.AppliesTo.QC2:
            raise serializers.ValidationError("Danh mục lỗi này chỉ dùng cho QC2.")
        return category


class Qc1DecisionView(ProjectScopedViewMixin, APIView):
    """POST .../qc1/jobs/<id>/pass/   → Đạt QC1: sang Chờ QC2 (vẫn stage validation — QC2 ghi issue ở đó).
    POST .../qc1/jobs/<id>/return/ → Trả về Anno sửa (stage annotation, rejected) kèm danh mục lỗi + lý do."""

    required_capabilities = {"*": Cap.REVIEW_QC1}
    decision = None

    def post(self, request, project_id, pk):
        errors = None
        if self.decision == "return":
            serializer = Qc1ErrorSerializer(data=request.data, context={"project": self.project})
            serializer.is_valid(raise_exception=True)
            errors = serializer.validated_data

        # Prefetch dữ liệu FPY vòng 0 ngoài transaction để không giữ row lock PostgreSQL trong lúc chờ CVAT HTTP.
        job_pre = get_object_or_404(Job.objects.filter(project=self.project), pk=pk)
        if job_pre.qc1_reviewer_id != request.user.id:
            raise PermissionDenied("Bạn không phải QC1 của job này.")
        if job_pre.status not in QC1_STATUSES:
            raise ValidationError("Job không còn ở bước QC1.")
        if job_pre.is_locked:
            raise ValidationError("Job đang bị khoá (quá hạn). Liên hệ PM.")

        client = cvat_client_for(job_pre)
        prefetched_snapshot = None
        if client is not None and job_pre.cvat_job_id and not job_pre.first_qc1_result and job_pre.rework_round == 0:
            try:
                prefetched_snapshot = prefetch_first_qc1_snapshot_inputs(
                    client,
                    job_pre.cvat_job_id,
                    timeout=10,
                    max_duration_seconds=20,
                )
            except CvatError as exc:
                raise CvatUnavailable() from exc

        with transaction.atomic():
            job = get_object_or_404(Job.objects.select_for_update(of=("self",)).filter(project=self.project), pk=pk)
            if job.qc1_reviewer_id != request.user.id:
                raise PermissionDenied("Bạn không phải QC1 của job này.")
            if job.status not in QC1_STATUSES:
                raise ValidationError("Job không còn ở bước QC1.")
            if job.is_locked:
                raise ValidationError("Job đang bị khoá (quá hạn). Liên hệ PM.")
            now = timezone.now()
            if self.decision == "pass":
                capture_first_qc1_snapshot(
                    job,
                    FirstQc1Result.PASS,
                    client=client,
                    actor=request.user,
                    now=now,
                    prefetched=prefetched_snapshot,
                    strict=True,
                )
                move_job(
                    job,
                    "validation",
                    "new",
                    request.user,
                    "QC1 đạt trên VanoHub → chuyển sang Chờ QC2",
                    client,
                    qc2_phase=True,
                )
                job.qc1_completed_at = now
            else:
                capture_first_qc1_snapshot(
                    job,
                    FirstQc1Result.REJECT,
                    client=client,
                    actor=request.user,
                    now=now,
                    prefetched=prefetched_snapshot,
                    strict=True,
                )
                errors = cast("dict[str, Any]", errors)  # decision == "return": validated_data đã gán ở trên
                category = errors["category"]
                ReviewError.objects.create(
                    job=job,
                    stage=ReviewStage.QC1,
                    rework_round=job.rework_round,
                    category=category,
                    severity=category.severity,
                    location=errors["location"],
                    description=errors["description"],
                    reported_by=request.user,
                )
                move_job(
                    job,
                    "annotation",
                    "rejected",
                    request.user,
                    f"QC1 trả về: {category.name}" + (f" · frame {errors['location']}" if errors["location"] else ""),
                    client,
                )
            job.save()
        jobs, processed = _queryset(self)
        return Response(_detail(self, get_object_or_404(jobs, pk=pk), processed))


class Qc1StartView(ProjectScopedViewMixin, APIView):
    """POST QC1 bấm "Mở CVAT": job Chờ QC1 → Đang QC1 (validation in progress)."""

    required_capabilities = {"*": Cap.REVIEW_QC1}

    def post(self, request, project_id, pk):
        with transaction.atomic():
            job = get_object_or_404(
                Job.objects.select_for_update().filter(project=self.project, qc1_reviewer=request.user), pk=pk
            )
            if job.status in QC1_STATUSES and not job.is_locked:
                start_job(job, "validation", request.user, "QC1 mở CVAT → bắt đầu kiểm (in progress)")
        return Response({"cvat_state": job.cvat_state, "status": job.status})


def _week_start(day):
    return day - timedelta(days=day.weekday())


class Qc1DashboardView(ProjectScopedViewMixin, APIView):
    """GET Dashboard QC1 (công thức ĐỀ XUẤT, chưa chốt):
    - Lượt kiểm = số lần mình kết luận (Đạt hoặc Trả về) trong ngày; kiểm đầu = job chưa từng bị trả về.
    - Tỷ lệ đúng hạn = lượt kiểm kết luận trước hạn của job, theo tuần.
    - Lỗi bỏ sót = lượt QC2 Trả về / lượt QC2 đã chấm, trên job mình đã cho Đạt (30 ngày).
    """

    required_capabilities = {"*": Cap.REVIEW_QC1}

    def get(self, request, project_id):
        project, user = self.project, request.user
        now = timezone.localtime()
        today = now.date()
        target = project.kpi_qc1_target or 0
        first_day = today - timedelta(days=13)
        logs = list(
            decision_logs(
                project, user, timezone.make_aware(datetime.combine(first_day - timedelta(weeks=6), time.min))
            ).values_list("job_id", "after", "created_at")
        )
        deadlines = dict(Job.objects.filter(pk__in=list({j for j, _, _ in logs})).values_list("pk", "deadline"))

        def day_of(at):
            return timezone.localtime(at).date()

        daily = [
            {
                "date": (first_day + timedelta(days=i)).isoformat(),
                "value": sum(1 for _, _, at in logs if day_of(at) == first_day + timedelta(days=i)),
            }
            for i in range(14)
        ]
        today_logs = [(j, a) for j, a, at in logs if day_of(at) == today]

        def first_check(after):
            # Trả về: vòng rework đã +1 trong log → lần kiểm đầu khi round == 1; Đạt: round == 0.
            return (after.get("round") or 0) == (1 if after.get("status") == JobStatus.REWORK else 0)

        jobs = Job.objects.filter(project=project, qc1_reviewer=user, status__in=QC1_STATUSES, is_locked=False)
        queue = list(jobs.order_by("deadline", "id"))
        weeks = []
        monday = _week_start(today)
        for i in range(5, -1, -1):
            start = monday - timedelta(weeks=i)
            in_week = [(j, at) for j, _, at in logs if start <= day_of(at) < start + timedelta(weeks=1)]
            ok = sum(1 for j, at in in_week if deadlines.get(j) is None or at <= deadlines[j])
            weeks.append(
                {
                    "week": f"T{start.isocalendar()[1]}",
                    "total": len(in_week),
                    "on_time": ok,
                    "value": round(ok * 100 / len(in_week), 1) if in_week else None,
                }
            )
        prev = next((w["value"] for w in reversed(weeks[:-1]) if w["value"] is not None), None)
        cur = weeks[-1]

        passed_jobs = Job.objects.filter(project=project, qc1_reviewer=user)
        samples = list(
            AuditSample.objects.filter(job__in=passed_jobs, reviewed_at__gte=now - timedelta(days=30))
            .exclude(result=AuditSample.Result.PENDING)
            .order_by("-reviewed_at")
            .values_list("result", "job_id")
        )
        missed = sum(1 for r, _ in samples if r == AuditSample.Result.REJECT)
        done_today = len(today_logs)
        return Response(
            {
                "kpi_today": {
                    "value": done_today,
                    "target": target,
                    "unit": "job",
                    "percent": round(done_today * 100 / target) if target else 0,
                },
                "daily": daily,
                "target": target,
                "today": {
                    "first": sum(1 for _, a in today_logs if first_check(a)),
                    "recheck": sum(1 for _, a in today_logs if not first_check(a)),
                    "waiting": len(queue),
                },
                "on_time": {
                    "weeks": weeks,
                    "value": cur["value"],
                    "on_time": cur["on_time"],
                    "total": cur["total"],
                    "week": cur["week"],
                    "delta": round(cur["value"] - prev, 1) if cur["value"] is not None and prev is not None else None,
                },
                "missed": {
                    "value": round(missed * 100 / len(samples), 1) if samples else None,
                    "missed": missed,
                    "judged": len(samples),
                    "jobs": len({j for r, j in samples if r == AuditSample.Result.REJECT}),
                    "recent": [r for r, _ in samples[:6]],
                },
                "queue": {
                    "total": len(queue),
                    "recheck": sum(1 for j in queue if j.rework_round),
                    "overdue": sum(1 for j in queue if j.is_overdue),
                    "jobs": [
                        {
                            "id": j.pk,
                            "code": f"J-{j.cvat_job_id or j.pk}",
                            "deadline": j.deadline,
                            "is_overdue": j.is_overdue,
                            "recheck": bool(j.rework_round),
                        }
                        for j in queue[:3]
                    ],
                },
            }
        )
