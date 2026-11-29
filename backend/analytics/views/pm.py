"""Dashboard & KPI. Tổng hợp dữ liệu từ projects, jobs, quality, teams.

QUY ƯỚC:
- CL02, CL05, CL11 trả về giá trị thực khi đã đồng bộ `AuditSample.checked_object_count` (chỉ fallback `value=None`, `status="pending_definition"` trước khi đồng bộ); NS04, DB02/DB03 chưa chốt định nghĩa nên trả về `value=None` kèm `status="pending_definition"`.
- Múi giờ nghiệp vụ cắt ngày cố định theo Asia/Ho_Chi_Minh (settings.APP_TIME_ZONE).
"""

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from django.db.models import (
    Count,
    Exists,
    OuterRef,
    Q,
    Sum,
)
from django.db.models.functions import Greatest
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.datetime_utils import (
    format_local_datetime,
    format_rfc3339_utc,
)
from accounts.models import Role, RoleAssignment, User
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.serializers import UserBriefSerializer
from cvat_integration.models import CvatAssigneeOutbox
from jobs.models import (
    ACTIVE_ANNOTATOR_STATUSES,
    OPEN_STATUSES,
    STAGE_STATUSES,
    SUBMITTED_OR_DONE_STATUSES,
    AnnotatorRequest,
    DailyOutputRecord,
    Job,
    JobStatus,
)
from projects.models import ActivityLog, Batch, DataStatus, Delivery
from quality.issues import acceptance_blocking_batch_ids
from quality.models import Audit, AuditSample, JobIssue, ReviewError, ReviewStage
from teams.models import Team, TeamMember

from ..kpi import (
    evaluate_batch_delivery_cl12,
    full_flow_fpy,
    member_kpi,
    period_workdays,
    quality_gate,
    recent_completion_rate,
    workflow_timings,
)
from ..metrics import (
    ACTIVE_QC1_STATUSES,
    BLOCKING_QC2_STATUSES,
    DONE,
    REACHED_QC2,
    _format_decimal,
    _fpy_stats,
    _latest_decided_sample_ids,
    _metric,
    _output_date_bounds,
    _pct,
    _period_window,
    _qc2_quality_metrics,
    _reworked_q,
    _severity_breakdown,
)


def _pm_batch_delivery_summary(project: Any, now: datetime) -> dict[str, int]:
    """Compute batch readiness, QC2-confirm eligibility, and on-time/overdue delivery counts."""
    blocking_batch_ids = acceptance_blocking_batch_ids(project) if project.issue_gate_enabled else set()
    batch_rows = list(
        Batch.objects.filter(project=project)
        .annotate(
            has_job=Exists(Job.objects.filter(batch_id=OuterRef("pk"))),
            has_unapproved_job=Exists(Job.objects.filter(batch_id=OuterRef("pk")).exclude(status=JobStatus.APPROVED)),
            has_qc1_passed_job=Exists(Job.objects.filter(batch_id=OuterRef("pk"), status=JobStatus.QC1_PASSED)),
            has_blocking_qc2_job=Exists(Job.objects.filter(batch_id=OuterRef("pk"), status__in=BLOCKING_QC2_STATUSES)),
            has_locked_job=Exists(Job.objects.filter(batch_id=OuterRef("pk"), is_locked=True)),
            has_pending_qc2_sample=Exists(
                AuditSample.objects.filter(audit__batch_id=OuterRef("pk"), result=AuditSample.Result.PENDING)
            ),
        )
        .values(
            "id",
            "status",
            "deadline",
            "dataset__status",
            "has_job",
            "has_unapproved_job",
            "has_qc1_passed_job",
            "has_blocking_qc2_job",
            "has_locked_job",
            "has_pending_qc2_sample",
        )
    )
    total_batches = len(batch_rows)
    delivered_batches = sum(1 for b in batch_rows if b["status"] == DataStatus.DELIVERED)
    ready_candidates = [
        b["id"]
        for b in batch_rows
        if b["status"] == DataStatus.ACTIVE
        and b["dataset__status"] == DataStatus.ACTIVE
        and b["has_job"]
        and not b["has_unapproved_job"]
        and not b["has_pending_qc2_sample"]
        and not b["has_locked_job"]
        and b["id"] not in blocking_batch_ids
    ]
    cl12_by_batch = evaluate_batch_delivery_cl12(project, ready_candidates) if ready_candidates else {}
    ready_batches = sum(1 for bid in ready_candidates if cl12_by_batch[bid]["status"] != "fail")
    batches_ready_for_qc2_confirm = sum(
        1
        for b in batch_rows
        if b["status"] == DataStatus.ACTIVE
        and b["dataset__status"] == DataStatus.ACTIVE
        and b["has_qc1_passed_job"]
        and not b["has_blocking_qc2_job"]
        and not b["has_locked_job"]
        and b["id"] not in blocking_batch_ids
    )
    deliveries = list(
        Delivery.objects.filter(project=project, reopened_at__isnull=True).values_list(
            "batch_id", "delivered_at", "batch__deadline"
        )
    )
    delivered_batch_ids = {batch_id for batch_id, _, _ in deliveries}
    due_delivered = [(delivered_at, dl) for _, delivered_at, dl in deliveries if dl is not None]
    on_time_deliveries = sum(1 for delivered_at, dl in due_delivered if delivered_at is not None and delivered_at <= dl)
    late_deliveries = len(due_delivered) - on_time_deliveries
    overdue_undelivered = sum(
        1
        for b in batch_rows
        if b["status"] != DataStatus.DELIVERED
        and b["id"] not in delivered_batch_ids
        and b["deadline"] is not None
        and b["deadline"] < now
    )
    return {
        "total_batches": total_batches,
        "delivered_batches": delivered_batches,
        "ready_batches": ready_batches,
        "batches_ready_for_qc2_confirm": batches_ready_for_qc2_confirm,
        "on_time_deliveries": on_time_deliveries,
        "late_deliveries": late_deliveries,
        "overdue_undelivered": overdue_undelivered,
        "due_deliveries": len(due_delivered) + overdue_undelivered,
    }


def _pm_pending_decisions(project: Any, batches_ready_for_qc2_confirm: int, escalated_jobs: int) -> dict[str, int]:
    """Compute PM inbox pending decision counters deduplicating linked unclear JobIssues and requests."""
    pending_qc2_samples = AuditSample.objects.filter(
        audit__project=project,
        audit__status=Audit.Status.IN_PROGRESS,
        result=AuditSample.Result.PENDING,
    ).count()
    pending_requests = AnnotatorRequest.objects.filter(
        project=project, status=AnnotatorRequest.Status.PENDING_PM
    ).count()
    unclear_issues_qs = JobIssue.objects.filter(
        project=project,
        authority_status=JobIssue.AuthorityStatus.VALID,
        source_missing=False,
        status=JobIssue.Status.UNCLEAR,
    )
    pending_issue_rulings = unclear_issues_qs.count()
    overlapping_issue_requests = (
        AnnotatorRequest.objects.filter(
            project=project,
            status=AnnotatorRequest.Status.PENDING_PM,
            job_issue__in=unclear_issues_qs,
        )
        .values("job_issue_id")
        .distinct()
        .count()
    )
    return {
        "batches_ready_for_qc2_confirm": batches_ready_for_qc2_confirm,
        "batches_ready_for_qc2": batches_ready_for_qc2_confirm,
        "pending_qc2_samples": pending_qc2_samples,
        "pending_requests": pending_requests,
        "pending_issue_rulings": pending_issue_rulings,
        "escalated_jobs": escalated_jobs,
        "escalated": escalated_jobs,
        "total": (
            batches_ready_for_qc2_confirm
            + pending_qc2_samples
            + pending_requests
            + pending_issue_rulings
            - overlapping_issue_requests
            + escalated_jobs
        ),
    }


def _pm_active_member_count(project: Any, jobs: Any) -> int:
    active_user_ids = (
        set(
            jobs.filter(status__in=ACTIVE_ANNOTATOR_STATUSES, annotator__isnull=False).values_list(
                "annotator_id", flat=True
            )
        )
        | set(
            jobs.filter(status__in=ACTIVE_QC1_STATUSES, qc1_reviewer__isnull=False).values_list(
                "qc1_reviewer_id", flat=True
            )
        )
        | set(
            AuditSample.objects.filter(
                audit__project=project,
                audit__status=Audit.Status.IN_PROGRESS,
                result=AuditSample.Result.PENDING,
                auditor__isnull=False,
            ).values_list("auditor_id", flat=True)
        )
    )
    return len(active_user_ids)


def _pm_alerts(jobs: Any, now: datetime) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    for job in jobs.filter(is_escalated=True).select_related("batch")[:10]:
        alerts.append({
            "level": "error",
            "type": "escalated",
            "job": job.id,
            "message": f"{job.name} vượt số vòng rework ({job.rework_round})",
        })
    for job in jobs.filter(deadline__lt=now, status__in=OPEN_STATUSES).order_by("deadline")[:10]:
        alerts.append({
            "level": "warning",
            "type": "overdue",
            "job": job.id,
            "message": f"{job.name} quá hạn từ {format_local_datetime(job.deadline)}",
        })
    for job in jobs.filter(
        deadline__gte=now, deadline__lte=now + timedelta(hours=24), status__in=OPEN_STATUSES
    ).order_by("deadline")[:10]:
        alerts.append({
            "level": "info",
            "type": "due_soon",
            "job": job.id,
            "message": f"{job.name} đến hạn lúc {format_local_datetime(job.deadline)}",
        })
    return alerts


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class ProjectOverviewView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/overview/?period=day|week|month"""

    required_capabilities = {"*": Cap.VIEW_DASHBOARD}

    def get(self, request: Any, project_id: Any) -> Response:
        project = self.project
        now = timezone.now()
        since, until, _, _ = _period_window(request, now=now)
        jobs = Job.objects.filter(project=project)

        totals = jobs.aggregate(
            total=Count("id"),
            objects=Sum("object_count"),
            frames=Sum("frame_count"),
            done=Count("id", filter=Q(status__in=DONE)),
            anno_passed=Count("id", filter=Q(status__in=SUBMITTED_OR_DONE_STATUSES)),
            qc1_passed=Count("id", filter=Q(status__in=REACHED_QC2)),
            reworked=Count("id", filter=_reworked_q()),
            sum_rounds=Sum(Greatest("total_rework_rounds", "rework_round")),
            escalated=Count("id", filter=Q(is_escalated=True)),
            overdue=Count("id", filter=Q(deadline__lt=now, status__in=OPEN_STATUSES)),
        )
        total_jobs = totals["total"] or 0
        done_jobs = totals["done"] or 0
        remaining_jobs = total_jobs - done_jobs

        by_status = dict(jobs.values_list("status").annotate(n=Count("id")))
        by_stage = {stage: sum(by_status.get(s, 0) for s in statuses) for stage, statuses in STAGE_STATUSES.items()}
        stage_progress = {
            "annotation_passed": _pct(totals["anno_passed"] or 0, total_jobs),
            "qc1_passed": _pct(totals["qc1_passed"] or 0, total_jobs),
            "qc2_approved": _pct(done_jobs, total_jobs),
        }

        batch_summary = _pm_batch_delivery_summary(project, now)
        total_batches = batch_summary["total_batches"]
        delivered_batches = batch_summary["delivered_batches"]
        ready_batches = batch_summary["ready_batches"]
        overdue_undelivered = batch_summary["overdue_undelivered"]
        escalated_jobs = totals["escalated"] or 0
        pending_decisions = _pm_pending_decisions(
            project, batch_summary["batches_ready_for_qc2_confirm"], escalated_jobs
        )

        fpy = _fpy_stats(jobs)
        active_errors = ReviewError.objects.filter(job__project=project, is_voided=False)
        errors_by_category = [
            {"category": r["category__name"], "count": r["n"]}
            for r in active_errors.values("category__name").annotate(n=Count("id")).order_by("-n")[:10]
        ]
        errors_by_severity = _severity_breakdown(active_errors)

        dispute_agg = AnnotatorRequest.objects.filter(
            project=project,
            request_type=AnnotatorRequest.RequestType.ERROR_DISPUTE,
            status__in=[AnnotatorRequest.Status.RESOLVED, AnnotatorRequest.Status.REJECTED],
        ).aggregate(
            total=Count("id"),
            resolved=Count("id", filter=Q(status=AnnotatorRequest.Status.RESOLVED)),
        )
        dispute_overturn = _pct(dispute_agg["resolved"] or 0, dispute_agg["total"] or 0)

        samples = AuditSample.objects.filter(audit__project=project).exclude(result=AuditSample.Result.PENDING)
        qc2 = samples.aggregate(decided=Count("id"), passed=Count("id", filter=Q(result=AuditSample.Result.PASS)))
        latest_sample_ids = _latest_decided_sample_ids(samples)
        qc2_cl_metrics = _qc2_quality_metrics(samples, latest_sample_ids=latest_sample_ids)

        submitted = ActivityLog.objects.filter(
            project=project,
            action="job.status",
            after__status=JobStatus.PENDING_QC1,
            created_at__gte=since,
            created_at__lte=until,
        ).count()

        workdays = period_workdays(request, since, until)
        kpi = member_kpi(project, since, until, workdays, request=request)
        timings = workflow_timings(project, since, until)
        last_sync = project.cvat_synced_at
        if last_sync is None:
            last_sync = (
                Batch.objects.filter(project=project, last_synced_at__isnull=False)
                .order_by("-last_synced_at")
                .values_list("last_synced_at", flat=True)
                .first()
            )
        rework_cycle = timings["rework_cycle"]
        e2e = timings["end_to_end"]
        dead_outbox_count = CvatAssigneeOutbox.objects.filter(
            project=project, status=CvatAssigneeOutbox.Status.DEAD
        ).count()
        overdue_datasets = (
            project.datasets.filter(deadline__lt=now)
            .filter(
                ~Exists(Job.objects.filter(dataset_id=OuterRef("pk")))
                | Exists(Job.objects.filter(dataset_id=OuterRef("pk")).exclude(status__in=DONE))
            )
            .count()
        )
        is_project_overdue = bool(
            project.deadline and project.deadline < now and (total_jobs == 0 or done_jobs < total_jobs)
        )

        return Response({
            "counts": {
                "datasets": project.datasets.count(),
                "overdue_datasets": overdue_datasets,
                "batches": total_batches,
                "ready_batches": ready_batches,
                "delivered_batches": delivered_batches,
                "overdue_batches": overdue_undelivered,
                "jobs": total_jobs,
                "remaining_jobs": remaining_jobs,
                "escalated": escalated_jobs,
                "overdue": totals["overdue"],
                "project_deadline": format_rfc3339_utc(project.deadline),
                "is_project_overdue": is_project_overdue,
            },
            "by_status": by_status,
            "by_stage": by_stage,
            "stage_progress": stage_progress,
            "pending_decisions": pending_decisions,
            "errors_by_category": errors_by_category,
            "errors_by_severity": errors_by_severity,
            "metrics": {
                "total_objects": _metric(totals["objects"] or 0, formula="Tổng object-frame đồng bộ từ CVAT"),
                "total_frames": _metric(totals["frames"] or 0),
                "progress": _metric(
                    _pct(done_jobs, total_jobs),
                    formula="Job Đã duyệt + Đã bàn giao ÷ tổng job",
                ),
                "remaining_jobs": _metric(remaining_jobs, formula="Tổng job − job Đã duyệt/Đã bàn giao (TD07)"),
                "delivery_readiness": _metric(
                    _pct(ready_batches + delivered_batches, total_batches),
                    formula="Batch sẵn sàng giao + đã giao ÷ tổng batch (TD08)",
                    ready_batches=ready_batches,
                    delivered_batches=delivered_batches,
                    total_batches=total_batches,
                ),
                "delivered_rate": _metric(
                    _pct(delivered_batches, total_batches),
                    formula="Batch đã bàn giao ÷ tổng batch (TD09)",
                ),
                "delivery_on_time_rate": _metric(
                    _pct(batch_summary["on_time_deliveries"], batch_summary["due_deliveries"]),
                    formula="Batch bàn giao đúng hạn ÷ (batch đã giao có deadline + batch quá hạn chưa giao) × 100% (DH07)",
                    on_time_deliveries=batch_summary["on_time_deliveries"],
                    due_deliveries=batch_summary["due_deliveries"],
                    late_deliveries=batch_summary["late_deliveries"],
                    overdue_undelivered=overdue_undelivered,
                ),
                "rework_rate": _metric(
                    _pct(totals["reworked"] or 0, total_jobs),
                    formula="Job từng bị rework (total_rework_rounds > 0) ÷ tổng job (RW02)",
                ),
                "avg_rework_rounds": _metric(
                    round((totals["sum_rounds"] or 0) / total_jobs, 2) if total_jobs else None,
                    formula="Tổng lượt trả sửa ÷ số job (RW03)",
                ),
                "avg_rework_hours": _metric(
                    rework_cycle["mean_hours"],
                    formula="TB thời gian từ trả sửa đến nộp lại (RW06)",
                    median_hours=rework_cycle["median_hours"],
                    count=rework_cycle["count"],
                ),
                "end_to_end_cycle_hours": _metric(
                    e2e["median_hours"],
                    formula="Trung vị giờ từ lần giao đầu đến khi QC2 duyệt (NS08)",
                    mean_hours=e2e["mean_hours"],
                    count=e2e["count"],
                ),
                "first_pass_yield": _metric(
                    fpy["value"],
                    formula="Job đạt QC1 lần đầu ÷ job đã có kết quả QC1 lần đầu (CL01)",
                    passed=fpy["passed"],
                    total=fpy["total"],
                ),
                "full_flow_fpy": full_flow_fpy(jobs),
                "recent_completion_rate": recent_completion_rate(project, now),
                "qc2_pass_rate": _metric(
                    _pct(qc2["passed"], qc2["decided"]),
                    formula="Mẫu QC2 Pass ÷ mẫu đã audit (AU05)",
                ),
                "quality_cl": qc2_cl_metrics["quality_cl"],
                "edge_rate": qc2_cl_metrics["edge_rate"],
                "defect_error_rate": qc2_cl_metrics["defect_error_rate"],
                "defect_rate_by_severity": qc2_cl_metrics["defect_rate_by_severity"],
                "dispute_overturn_rate": _metric(
                    dispute_overturn,
                    formula="error_dispute resolved ÷ (resolved + rejected) × 100% (CL09)",
                    resolved=dispute_agg["resolved"] or 0,
                    total=dispute_agg["total"] or 0,
                ),
                "kpi_compliance_rate": kpi["kpi_compliance_rate"],
                "under_threshold_rate": kpi["under_threshold_rate"],
                "estimated_completion": _metric(
                    None, status="pending_definition", formula="Chưa chốt cách ước tính (DB02/DB03)"
                ),
                "qc_unit_progress": _metric(
                    None,
                    status="unavailable",
                    formula="Chưa tách bộ đếm sản lượng đơn vị kiểm QC1/QC2 riêng (TD04).",
                ),
                "preprocessing_progress": _metric(
                    None,
                    status="unavailable",
                    formula="Tiền xử lý dữ liệu nằm ngoài phạm vi VanoHub (TD12).",
                ),
                "submitted_in_period": _metric(submitted, formula="Số lần job chuyển sang Chờ QC1 trong kỳ"),
                "active_members": _metric(
                    _pm_active_member_count(project, jobs),
                    formula="Số người duy nhất đang giữ việc mở trên Anno, QC1 và QC2 (TD11)",
                ),
            },
            "thresholds": {
                "quality_cl": _format_decimal(project.quality_cl_threshold),
                "defect_error_rate": _format_decimal(project.defect_rate_threshold),
            },
            "under_threshold_members": kpi["under_threshold_members"],
            "kpi_targets": kpi["kpi_targets"],
            "workflow_timings": timings,
            "quality_gate": quality_gate(
                project,
                qc2_cl_metrics,
                critical_errors_qs=active_errors,
                latest_sample_ids=latest_sample_ids,
            ),
            "freshness": {
                "last_cvat_sync_at": format_rfc3339_utc(last_sync),
                "dead_outbox_count": dead_outbox_count,
            },
            "alerts": _pm_alerts(jobs, now),
        })


def _period_output_context(project: Any, request: Any, user_ids: set[int]) -> tuple[str | None, int | None, dict[int, int]]:
    """Đọc kỳ tùy chọn cho bảng xếp hạng/thành viên; trả về (None, None, {}) nếu không truyền."""
    params = getattr(request, "query_params", {})
    if not any(k in params for k in ("period", "date_from", "date_to")):
        return None, None, {}
    now = timezone.now()
    since, until, _, _ = _period_window(request, now=now)
    workdays = period_workdays(request, since, until)
    start_day, end_day = _output_date_bounds(since, until, request)
    period_label = str(params.get("period") or "custom")
    period_outputs: dict[int, int] = {}
    if user_ids:
        period_outputs = {
            int(r["user_id"]): int(r["total"] or 0)
            for r in DailyOutputRecord.objects.filter(
                project=project,
                user_id__in=user_ids,
                work_date__gte=start_day,
                work_date__lte=end_day,
            )
            .values("user_id")
            .annotate(total=Sum("object_count"))
        }
    return period_label, workdays, period_outputs


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class TeamRankingView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/team-ranking/ — so sánh team theo sản lượng thực tế (SL05, KPI10, không N+1)."""

    required_capabilities = {"*": Cap.VIEW_DASHBOARD}

    def get(self, request: Any, project_id: Any) -> Response:
        teams = list(Team.objects.filter(project=self.project))
        team_members: dict[int, set[int]] = defaultdict(set)
        all_member_ids: set[int] = set()
        for team_id, user_id in TeamMember.objects.filter(
            team__project=self.project, user__is_active=True
        ).values_list("team_id", "user_id"):
            team_members[team_id].add(user_id)
            all_member_ids.add(user_id)

        output_by_user: dict[int, dict[str, int]] = {}
        job_stats_by_user: dict[int, dict[str, Any]] = {}
        qc2_errors_by_user: dict[int, int] = {}

        if all_member_ids:
            for r in (
                DailyOutputRecord.objects.filter(project=self.project, user_id__in=all_member_ids)
                .values("user_id", "is_rework")
                .annotate(total=Sum("object_count"))
            ):
                bucket = output_by_user.setdefault(r["user_id"], {"fp": 0, "rw": 0})
                if r["is_rework"]:
                    bucket["rw"] += int(r["total"] or 0)
                else:
                    bucket["fp"] += int(r["total"] or 0)

            legacy_done_q = Q(status__in=DONE, _has_tracked_output=False)
            job_stats_by_user = {
                row["annotator_id"]: row
                for row in Job.objects.filter(project=self.project, annotator_id__in=all_member_ids)
                .annotate(_has_tracked_output=Exists(DailyOutputRecord.objects.filter(job_id=OuterRef("pk"))))
                .values("annotator_id")
                .annotate(
                    total=Count("id"),
                    done=Count("id", filter=Q(status__in=DONE)),
                    legacy_objects=Sum("object_count", filter=legacy_done_q),
                    reworked=Count("id", filter=_reworked_q()),
                    escalated=Count("id", filter=Q(is_escalated=True)),
                )
            }
            qc2_errors_by_user = dict(
                ReviewError.objects.filter(
                    job__project=self.project,
                    job__annotator_id__in=all_member_ids,
                    stage=ReviewStage.QC2,
                    is_voided=False,
                )
                .values("job__annotator_id")
                .annotate(n=Count("id"))
                .values_list("job__annotator_id", "n")
            )

        period_label, workdays, period_outputs = _period_output_context(self.project, request, all_member_ids)
        active_annotator_ids: set[int] = set()
        if workdays is not None:
            active_annotator_ids = set(
                RoleAssignment.objects.filter(project=self.project, role=Role.ANNOTATOR, user__is_active=True)
                .values_list("user_id", flat=True)
            )
        daily_target = self.project.kpi_annotation_target

        rows = []
        for team in teams:
            member_ids = team_members[team.id]
            total = sum(job_stats_by_user[uid]["total"] for uid in member_ids if uid in job_stats_by_user)
            done = sum(job_stats_by_user[uid]["done"] for uid in member_ids if uid in job_stats_by_user)
            legacy_objs = sum(
                int(job_stats_by_user[uid]["legacy_objects"] or 0) for uid in member_ids if uid in job_stats_by_user
            )
            reworked = sum(job_stats_by_user[uid]["reworked"] for uid in member_ids if uid in job_stats_by_user)
            escalated = sum(job_stats_by_user[uid]["escalated"] for uid in member_ids if uid in job_stats_by_user)
            qc2_errors = sum(qc2_errors_by_user.get(uid, 0) for uid in member_ids)
            fp_objs = sum(output_by_user.get(uid, {}).get("fp", 0) for uid in member_ids)
            rw_objs = sum(output_by_user.get(uid, {}).get("rw", 0) for uid in member_ids)
            produced = fp_objs + rw_objs
            objects_done = produced + legacy_objs

            if workdays is not None:
                period_objs: int | None = sum(period_outputs.get(uid, 0) for uid in member_ids)
                ann_count = len(member_ids & active_annotator_ids)
                kpi_target = daily_target * workdays * ann_count if daily_target else None
                kpi_pct = _pct(period_objs, kpi_target) if kpi_target else None
            else:
                period_objs = None
                kpi_target = None
                kpi_pct = None

            rows.append({
                "team": {"id": team.id, "name": team.name},
                "members": len(member_ids),
                "jobs": total,
                "done": done,
                "objects_done": objects_done,
                "objects_produced": produced,
                "first_pass_objects": fp_objs,
                "rework_objects": rw_objs,
                "rework_rate": _pct(reworked, total),
                "escalated": escalated,
                "qc2_errors": qc2_errors,
                "period_objects": period_objs,
                "kpi_target": kpi_target,
                "kpi_achievement_pct": kpi_pct,
            })

        # Team có sản lượng thực tế (> 0) luôn xếp trên team có objects_done == 0.
        rows.sort(
            key=lambda r: (
                r["objects_done"] == 0,
                -r["objects_done"],
                r["rework_rate"] if r["rework_rate"] is not None else 101.0,
                r["qc2_errors"],
                r["team"]["id"],
            )
        )
        for rank, row in enumerate(rows, 1):
            row["rank"] = rank
        return Response({
            "formula": "Sản lượng cuboid thực hiện (giảm dần), rồi tỷ lệ rework (tăng dần)",
            "period": period_label,
            "workdays": workdays,
            "rows": rows,
        })


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class MemberPerformanceView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/member-performance/ — hiệu suất từng annotator theo đúng actor (SL04)."""

    required_capabilities = {"*": Cap.VIEW_DASHBOARD}

    def get(self, request: Any, project_id: Any) -> Response:
        legacy_done_q = Q(status__in=DONE, _has_tracked_output=False)
        job_stats = {
            r["annotator"]: r
            for r in Job.objects.filter(project=self.project, annotator__isnull=False)
            .annotate(_has_tracked_output=Exists(DailyOutputRecord.objects.filter(job_id=OuterRef("pk"))))
            .values("annotator")
            .annotate(
                total=Count("id"),
                done=Count("id", filter=Q(status__in=DONE)),
                legacy_objects=Sum("object_count", filter=legacy_done_q),
                reworked=Count("id", filter=_reworked_q()),
            )
        }
        output_stats: dict[int, dict[str, int]] = {}
        for r in (
            DailyOutputRecord.objects.filter(project=self.project, user__isnull=False)
            .values("user_id", "is_rework")
            .annotate(total=Sum("object_count"))
        ):
            bucket = output_stats.setdefault(r["user_id"], {"fp": 0, "rw": 0})
            if r["is_rework"]:
                bucket["rw"] += int(r["total"] or 0)
            else:
                bucket["fp"] += int(r["total"] or 0)

        active_annotator_ids = set(
            RoleAssignment.objects.filter(project=self.project, role=Role.ANNOTATOR, user__is_active=True)
            .values_list("user_id", flat=True)
        )
        user_ids = set(job_stats) | set(output_stats) | active_annotator_ids
        users = {u.id: u for u in User.objects.filter(pk__in=user_ids)}
        _, workdays, period_outputs = _period_output_context(self.project, request, user_ids)
        daily_target = self.project.kpi_annotation_target
        member_target = daily_target * workdays if (workdays is not None and daily_target) else None

        rows = []
        for uid in user_ids:
            if uid not in users:
                continue
            js = job_stats.get(uid, {})
            os_ = output_stats.get(uid, {})
            fp = os_.get("fp", 0)
            rw = os_.get("rw", 0)
            produced = fp + rw
            objects_done = produced + int(js.get("legacy_objects") or 0)
            total_jobs = js.get("total", 0)
            period_objs = period_outputs.get(uid, 0) if workdays is not None else None
            kpi_pct = _pct(period_objs, member_target) if (period_objs is not None and member_target) else None
            rows.append({
                "user": UserBriefSerializer(users[uid]).data,
                "jobs": total_jobs,
                "done": js.get("done", 0),
                "objects_done": objects_done,
                "first_pass_objects": fp,
                "rework_objects": rw,
                "total_objects": produced,
                "rework_rate": _pct(js.get("reworked", 0), total_jobs),
                "period_objects": period_objs,
                "kpi_target": member_target,
                "kpi_achievement_pct": kpi_pct,
            })
        rows.sort(key=lambda r: (-r["objects_done"], r["user"]["username"]))
        return Response(rows)
