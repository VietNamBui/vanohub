from datetime import datetime, time, timedelta
from typing import Any

from django.db.models import Count, F, Prefetch, Q
from django.db.models.functions import Greatest
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.datetime_utils import PG_INT32_MAX, app_timezone, format_rfc3339_utc, parse_int_param
from accounts.pagination import StandardPagination
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.validation import validated_dict
from cvat_integration.workflow import sync_if_stale
from jobs.history import last_return_for_job
from jobs.models import OPEN_STATUSES, Job, JobStatus
from jobs.serializers import JobDetailSerializer, JobSerializer
from jobs.services import order_by_db06_priority
from projects.models import ActivityLog

from ..models import Audit, AuditSample
from ..qc1 import (
    QC1_REVIEWABLE_STATUSES,
    QC1_TABS,
    _exclude_qc1_four_eyes_conflicts,
    _qc1_pool_filter,
    qc1_pass,
    qc1_reject,
    start_qc1,
)
from ..serializers import (
    PassSerializer,
    Qc1RejectSerializer,
    Qc1ReturnSerializer,
    Qc1StartSerializer,
)


def _qc1_decision_logs(project: Any, user: Any, start: datetime | None = None) -> Any:
    """Các lần user kết luận QC1 (Đạt hoặc Trả về Rework)."""
    logs = ActivityLog.objects.filter(project=project, job_id__isnull=False).filter(
        Q(action__in=["qc1.pass", "qc1.reject"], actor=user)
        | (
            Q(
                action="job.status",
                before__status__in=list(QC1_REVIEWABLE_STATUSES),
                after__status__in=[JobStatus.PENDING_QC2, JobStatus.QC1_PASSED, JobStatus.REWORK],
            )
            & (Q(actor=user) | Q(after__by=user.id))
        )
    )
    if start is not None:
        logs = logs.filter(created_at__gte=start)
    return logs


def _qc1_bucket_for_values(
    job_id: int,
    status: str,
    rework_round: int,
    total_rework_rounds: int,
    processed_ids: set[int],
) -> str | None:
    if status in QC1_REVIEWABLE_STATUSES:
        if rework_round > 0 or total_rework_rounds > 0:
            return "recheck"
        return "doing" if status == JobStatus.QC1_REVIEWING else "waiting"
    if job_id in processed_ids or status in QC1_TABS["done"]:
        return "done"
    return None


class Qc1JobViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Không gian làm việc Level 1 QC:
    xem hàng chờ QC1 (chặn chặt theo team ở pool), nhận kiểm tra, Pass hoặc Reject/Return trả về Rework.
    """

    pagination_class = StandardPagination
    lookup_value_regex = r"\d+"
    required_capabilities = {"*": Cap.PERFORM_QC1}

    def get_serializer_class(self) -> Any:
        return JobDetailSerializer if self.action == "retrieve" else JobSerializer

    def _base_queryset(self) -> Any:
        return (
            Job.objects.filter(project=self.project)
            .select_related("batch", "dataset", "batch__team", "annotator", "qc1_reviewer", "project")
            .annotate(
                _active_rework_error_count=Count(
                    "review_errors",
                    filter=Q(
                        status__in=[JobStatus.REWORK, JobStatus.ANNOTATING],
                        review_errors__is_voided=False,
                        review_errors__rework_round=Greatest(F("total_rework_rounds"), F("rework_round")) - 1,
                    )
                    & (Q(rework_round__gt=0) | Q(total_rework_rounds__gt=0)),
                    distinct=True,
                )
            )
            .prefetch_related(
                Prefetch(
                    "audit_samples",
                    queryset=AuditSample.objects.filter(
                        audit__status=Audit.Status.IN_PROGRESS,
                        result=AuditSample.Result.PENDING,
                    )
                    .select_related("auditor")
                    .order_by("-id"),
                    to_attr="open_samples",
                )
            )
        )

    def _exclude_four_eyes_conflicts(self, queryset: Any, user: Any) -> Any:
        return _exclude_qc1_four_eyes_conflicts(self.project, queryset, user)

    def get_queryset(self) -> Any:
        user = self.request.user
        queryset = self._exclude_four_eyes_conflicts(self._base_queryset(), user)
        pool_filter = _qc1_pool_filter(self.project, user)

        if self.action == "retrieve":
            processed_ids = _qc1_decision_logs(self.project, user).values("job_id")
            return queryset.filter(Q(qc1_reviewer=user) | pool_filter | Q(pk__in=processed_ids))

        p = self.request.query_params
        scope = p.get("scope", "mine")
        if scope == "pool":
            queryset = queryset.filter(pool_filter)
        elif scope == "all":
            queryset = queryset.filter(Q(qc1_reviewer=user) | pool_filter)
        else:
            queryset = queryset.filter(qc1_reviewer=user)

        now = timezone.now()
        tab = p.get("tab")
        if tab in QC1_TABS:
            queryset = queryset.filter(status__in=QC1_TABS[tab])
        if p.get("status"):
            queryset = queryset.filter(status__in=p["status"].split(","))
        if p.get("batch"):
            queryset = queryset.filter(batch_id=parse_int_param(p["batch"], "batch"))
        if p.get("annotator"):
            queryset = queryset.filter(annotator_id=parse_int_param(p["annotator"], "annotator"))
        if p.get("overdue") == "1":
            queryset = queryset.filter(deadline__lt=now, status__in=OPEN_STATUSES)
        if p.get("due_soon") == "1":
            queryset = queryset.filter(
                deadline__gte=now, deadline__lte=now + timedelta(hours=24), status__in=OPEN_STATUSES
            )
        if p.get("search"):
            term = p["search"].strip()
            cond = Q(name__icontains=term) | Q(batch__name__icontains=term) | Q(annotator__username__icontains=term)
            if term.isdigit():
                num = int(term)
                if num <= PG_INT32_MAX:
                    cond |= Q(cvat_job_id=num) | Q(pk=num)
            queryset = queryset.filter(cond)
        ordering = p.get("ordering")
        if ordering in {"deadline", "-deadline", "rework_round", "-rework_round", "updated_at", "-updated_at"}:
            queryset = queryset.order_by(ordering, "id")
        else:
            queryset = order_by_db06_priority(queryset, now=now)
        return queryset

    def list(self, request: Any, *args: Any, **kwargs: Any) -> Response:
        sync_if_stale(self.project, request.user)
        queryset = self.filter_queryset(self.get_queryset())
        processed_ids = set(
            int(jid) for jid in _qc1_decision_logs(self.project, request.user).values_list("job_id", flat=True) if jid
        )
        recheck_q = Q(status__in=list(QC1_REVIEWABLE_STATUSES)) & (Q(rework_round__gt=0) | Q(total_rework_rounds__gt=0))
        doing_q = Q(status=JobStatus.QC1_REVIEWING, rework_round=0, total_rework_rounds=0)
        waiting_q = Q(status=JobStatus.PENDING_QC1, rework_round=0, total_rework_rounds=0)
        done_q = ~Q(status__in=list(QC1_REVIEWABLE_STATUSES)) & (
            Q(status__in=QC1_TABS["done"]) | Q(pk__in=processed_ids)
        )
        agg = queryset.aggregate(
            waiting=Count("id", filter=waiting_q, distinct=True),
            doing=Count("id", filter=doing_q, distinct=True),
            recheck=Count("id", filter=recheck_q, distinct=True),
            done=Count("id", filter=done_q, distinct=True),
        )
        counts = {
            "waiting": int(agg["waiting"] or 0),
            "doing": int(agg["doing"] or 0),
            "recheck": int(agg["recheck"] or 0),
            "done": int(agg["done"] or 0),
        }
        counts["all"] = counts["waiting"] + counts["doing"] + counts["recheck"] + counts["done"]

        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            rows = list(serializer.data)
            for row in rows:
                row["bucket"] = _qc1_bucket_for_values(
                    int(row["id"]),
                    str(row["status"]),
                    int(row.get("rework_round") or 0),
                    int(row.get("total_rework_rounds") or 0),
                    processed_ids,
                )
            response = self.get_paginated_response(rows)
            if isinstance(response.data, dict):
                response.data["counts"] = counts
            return response

        rows = list(self.get_serializer(queryset, many=True).data)
        for row in rows:
            row["bucket"] = _qc1_bucket_for_values(
                int(row["id"]),
                str(row["status"]),
                int(row.get("rework_round") or 0),
                int(row.get("total_rework_rounds") or 0),
                processed_ids,
            )
        return Response({"results": rows, "counts": counts})

    def retrieve(self, request: Any, *args: Any, **kwargs: Any) -> Response:
        instance = self.get_object()
        return self._detail(instance)

    def _parse_job_pk(self, pk: Any) -> int:
        try:
            return parse_int_param(pk, "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy job trong organization.") from exc

    def _detail(self, job: Job) -> Response:
        fresh = self._base_queryset().get(pk=job.pk)
        processed_ids = set(
            int(jid)
            for jid in _qc1_decision_logs(self.project, self.request.user).values_list("job_id", flat=True)
            if jid
        )
        data = dict(JobDetailSerializer(fresh, context=self.get_serializer_context()).data)
        data["bucket"] = _qc1_bucket_for_values(
            fresh.pk,
            fresh.status,
            fresh.rework_round,
            fresh.total_rework_rounds,
            processed_ids,
        )
        data["last_return"] = (
            last_return_for_job(fresh) if (fresh.rework_round > 0 or fresh.total_rework_rounds > 0) else None
        )
        return Response(data)

    @extend_schema(request=Qc1StartSerializer, responses={200: JobDetailSerializer})
    @action(detail=True, methods=["post"])
    def start(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        """Bắt đầu kiểm tra QC1 (PENDING_QC1 -> QC1_REVIEWING; tự nhận nếu job chưa có qc1_reviewer)."""
        job_id = self._parse_job_pk(pk)
        data = validated_dict(Qc1StartSerializer(data=request.data))
        updated = start_qc1(
            job_id,
            project=self.project,
            actor=request.user,
            note=data["note"],
        )
        return self._detail(updated)

    @extend_schema(request=PassSerializer, responses={200: JobDetailSerializer})
    @action(detail=True, methods=["post"], url_path="pass")
    def pass_(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        """Duyệt đạt QC1 (chuyển thẳng sang PENDING_QC2 + tạo mẫu frame QC2)."""
        job_id = self._parse_job_pk(pk)
        data = validated_dict(PassSerializer(data=request.data))
        updated = qc1_pass(
            job_id,
            project=self.project,
            actor=request.user,
            comment=data["comment"],
        )
        return self._detail(updated)

    @extend_schema(request=Qc1RejectSerializer, responses={200: JobDetailSerializer})
    @action(detail=True, methods=["post"])
    def reject(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        """Trả về Rework từ QC1: bắt buộc ghi ít nhất 1 lỗi (ReviewError stage=qc1)."""
        job_id = self._parse_job_pk(pk)
        data = validated_dict(Qc1RejectSerializer(data=request.data, context=self.get_serializer_context()))
        updated = qc1_reject(
            job_id,
            project=self.project,
            actor=request.user,
            errors=data["errors"],
            comment=data["comment"],
            rework_scope=data["rework_scope"],
        )
        return self._detail(updated)

    @extend_schema(request=Qc1ReturnSerializer, responses={200: JobDetailSerializer})
    @action(detail=True, methods=["post"], url_path="return")
    def return_job(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        """Trả về Rework rút gọn 1 lỗi (tương thích màn hình QC1 mới)."""
        job_id = self._parse_job_pk(pk)
        data = validated_dict(Qc1ReturnSerializer(data=request.data, context=self.get_serializer_context()))
        updated = qc1_reject(
            job_id,
            project=self.project,
            actor=request.user,
            errors=[
                {
                    "category": data["category"],
                    "location": data["location"],
                    "description": data["description"],
                }
            ],
            comment=data["description"],
        )
        return self._detail(updated)


def _week_start(day: Any) -> Any:
    return day - timedelta(days=day.weekday())


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class Qc1DashboardView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/qc1/dashboard/ — chỉ số cá nhân của QC1 (lượt kiểm, đúng hạn, lỗi bỏ sót, hàng đợi)."""

    required_capabilities = {"*": Cap.PERFORM_QC1}

    def get(self, request: Any, project_id: Any) -> Response:
        project, user = self.project, request.user
        tz = app_timezone()
        now = timezone.localtime(timezone.now(), tz)
        today = now.date()
        target = project.kpi_qc1_target
        first_day = today - timedelta(days=13)
        window_start = timezone.make_aware(datetime.combine(first_day - timedelta(weeks=6), time.min), tz)

        logs = list(
            _qc1_decision_logs(project, user, window_start).values_list("job_id", "action", "after", "created_at")
        )
        deadlines = dict(Job.objects.filter(pk__in={j for j, _, _, _ in logs if j}).values_list("pk", "deadline"))

        def day_of(at: datetime) -> Any:
            return timezone.localtime(at, tz).date()

        daily = [
            {
                "date": (first_day + timedelta(days=i)).isoformat(),
                "value": sum(1 for _, _, _, at in logs if day_of(at) == first_day + timedelta(days=i)),
            }
            for i in range(14)
        ]
        today_logs = [(j, action_name, after or {}) for j, action_name, after, at in logs if day_of(at) == today]

        def first_check(action_name: str, after: dict[str, Any]) -> bool:
            round_val = int(after.get("rework_round", after.get("round", 0)) or 0)
            is_rework = action_name == "qc1.reject" or after.get("status") == JobStatus.REWORK
            return round_val == (1 if is_rework else 0)

        queue = list(
            _exclude_qc1_four_eyes_conflicts(
                project,
                Job.objects.filter(
                    project=project,
                    qc1_reviewer=user,
                    status__in=list(QC1_REVIEWABLE_STATUSES),
                    is_locked=False,
                ),
                user,
            ).order_by("deadline", "id")
        )

        weeks: list[dict[str, Any]] = []
        monday = _week_start(today)
        for i in range(5, -1, -1):
            start = monday - timedelta(weeks=i)
            in_week = [(j, at) for j, _, _, at in logs if start <= day_of(at) < start + timedelta(weeks=1)]
            ok = 0
            for j, at in in_week:
                deadline_at = deadlines.get(j) if j is not None else None
                if deadline_at is None or at <= deadline_at:
                    ok += 1
            weeks.append({
                "week": f"T{start.isocalendar()[1]}",
                "total": len(in_week),
                "on_time": ok,
                "value": round(ok * 100 / len(in_week), 1) if in_week else None,
            })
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
        return Response({
            "kpi_today": {
                "value": done_today,
                "target": target,
                "unit": "job",
                "percent": round(done_today * 100 / target) if target else 0,
            },
            "daily": daily,
            "target": target,
            "today": {
                "first": sum(1 for _, act, a in today_logs if first_check(act, a)),
                "recheck": sum(1 for _, act, a in today_logs if not first_check(act, a)),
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
                "recheck": sum(1 for j in queue if j.rework_round or j.total_rework_rounds),
                "overdue": sum(1 for j in queue if j.is_overdue),
                "jobs": [
                    {
                        "id": j.pk,
                        "code": f"J-{j.cvat_job_id or j.pk}",
                        "deadline": format_rfc3339_utc(j.deadline),
                        "is_overdue": j.is_overdue,
                        "recheck": bool(j.rework_round or j.total_rework_rounds),
                    }
                    for j in queue[:3]
                ],
            },
        })
