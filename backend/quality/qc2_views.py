"""Dashboard QC2 (thiết kế uxui_v2.pdf). Công thức ĐỀ XUẤT, chưa chốt:
- Job audit theo ngày = số lượt QC2 mình chấm xong (Đạt / Trả về) mỗi ngày, so với chỉ tiêu QC2 / ngày.
- Audit hiện tại = đợt đang mở gần nhất có lượt giao cho mình: frame đã xem / tổng frame mẫu
  (lượt đã kết luận coi như xem hết; lượt đang chờ tính theo frame đã đánh dấu).
- Lỗi nghiêm trọng = lỗi mức Critical mình ghi trong 7 ngày.
"""

from datetime import timedelta
from typing import TYPE_CHECKING, cast

from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import Cap, ProjectScopedViewMixin
from jobs.serializers import JobSerializer

from .models import Audit, AuditSample, ReviewError, ReviewStage

if TYPE_CHECKING:
    from django.db.models import QuerySet

    class _AuditWithProgress(Audit):
        """Audit kèm các alias `.annotate()` của dashboard QC2 (chỉ dùng để khai báo kiểu)."""

        mine_total: int
        mine_done: int


def frame_progress(samples):
    """{"total", "viewed", "ok", "error"} theo frame của các lượt QC2."""
    total = viewed = error = 0
    for s in samples:
        marks = s.frame_marks or {}
        total += len(s.frames)
        if s.result == AuditSample.Result.PENDING:
            viewed += sum(1 for f in s.frames if str(f) in marks)
            error += sum(1 for f in s.frames if (marks.get(str(f)) or {}).get("state") == "error")
        else:
            viewed += len(s.frames)
            error += sum(1 for m in marks.values() if m.get("state") == "error") or (
                1 if s.result == AuditSample.Result.REJECT else 0
            )
    return {"total": total, "viewed": viewed, "error": error, "ok": viewed - error}


class Qc2DashboardView(ProjectScopedViewMixin, APIView):
    required_capabilities = {"*": Cap.PERFORM_AUDIT}

    def get(self, request, project_id):
        project, user = self.project, request.user
        today = timezone.localtime().date()
        first_day = today - timedelta(days=13)
        target = project.kpi_qc2_target or 0
        mine = AuditSample.objects.filter(audit__project=project, auditor=user)
        reviewed = list(mine.filter(reviewed_at__date__gte=first_day).values_list("reviewed_at", flat=True))
        daily = [
            {
                "date": (first_day + timedelta(days=i)).isoformat(),
                "value": sum(1 for at in reviewed if timezone.localtime(at).date() == first_day + timedelta(days=i)),
            }
            for i in range(14)
        ]
        done_today = daily[-1]["value"]

        open_audits = cast(
            "QuerySet[_AuditWithProgress]",
            (
                Audit.objects.filter(project=project, status=Audit.Status.IN_PROGRESS, samples__auditor=user)
                .distinct()
                .select_related("batch")
                .order_by("-created_at")
                .annotate(
                    mine_total=Count("samples", filter=Q(samples__auditor=user)),
                    mine_done=Count(
                        "samples", filter=Q(samples__auditor=user) & ~Q(samples__result=AuditSample.Result.PENDING)
                    ),
                )
            ),
        )
        current = None
        if open_audits:
            audit = open_audits[0]
            samples = list(audit.samples.filter(auditor=user))
            current = {
                "id": audit.pk,
                "task": audit.batch.name,
                "rate": audit.sampling_rate,
                "deadline": audit.batch.deadline,
                **frame_progress(samples),
            }

        errors = ReviewError.objects.filter(
            job__project=project,
            stage=ReviewStage.QC2,
            reported_by=user,
            created_at__gte=timezone.now() - timedelta(days=7),
        )
        pending = list(
            mine.filter(result=AuditSample.Result.PENDING, audit__status=Audit.Status.IN_PROGRESS)
            .select_related("job__batch", "job__dataset", "job__annotator", "job__qc1_reviewer", "job__project")
            .order_by("job__deadline", "id")
        )
        jobs = JobSerializer([s.job for s in pending[:5]], many=True, context={"request": request}).data
        for row, s in zip(jobs, pending[:5], strict=True):
            row["sample_id"], row["audit_id"] = s.pk, s.audit_id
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
                "current": current,
                "pending_frames": (current["total"] - current["viewed"]) if current else 0,
                "serious": {
                    "count": errors.filter(severity="critical").count(),
                    "recent": list(errors.order_by("-created_at").values_list("severity", flat=True)[:6]),
                    "total": errors.count(),
                },
                "open_audits": {
                    "total": len(open_audits),
                    "doing": sum(1 for a in open_audits if a.mine_done),
                    "waiting": sum(1 for a in open_audits if not a.mine_done),
                    "items": [
                        {"id": a.pk, "task": a.batch.name, "done": a.mine_done, "total": a.mine_total}
                        for a in open_audits[:3]
                    ],
                },
                "jobs": jobs,
            }
        )
