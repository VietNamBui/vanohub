"""API thanh trên cùng của Organization: thông báo vận hành (/alerts/) và tìm kiếm toàn cục (/search/)."""

from __future__ import annotations

from typing import Any

from django.db.models import Q
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.datetime_utils import PG_INT32_MAX
from accounts.permissions import Cap, ProjectScopedViewMixin
from jobs.models import Job
from quality.models import AuditSample

from ..models import Batch, Dataset, UserNotification
from ..services import build_project_alerts, member_rows


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class ProjectAlertsView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/alerts/ — danh sách cảnh báo trên chuông thông báo."""

    required_capabilities = {"*": Cap.VIEW_PROJECT}

    def get(self, request: Any, project_id: Any) -> Response:
        if self.has_cap(Cap.VIEW_DASHBOARD):
            return Response(build_project_alerts(self.project, for_pm=True))
        # Anno / QC1 / QC2: thông báo gắn trực tiếp với công việc cá nhân
        user = request.user
        items: list[dict[str, Any]] = []
        for notif in (
            UserNotification.objects.filter(project=self.project, recipient=user)
            .select_related("job", "batch")
            .order_by("-is_pinned_pending", "-created_at")[:40]
        ):
            link: dict[str, Any] = {"type": "job", "id": notif.job_id} if notif.job_id else {"type": "task", "id": notif.batch_id}
            items.append(
                {
                    "key": f"notif:{notif.pk}",
                    "kind": notif.category,
                    "title": notif.title,
                    "subtitle": notif.body,
                    "at": notif.created_at,
                    "link": link,
                }
            )
        return Response(items)


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class ProjectSearchView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/search/?q= — tìm project, task, job (mã J-123 hoặc số), nhân sự."""

    required_capabilities = {"*": Cap.VIEW_PROJECT}

    def get(self, request: Any, project_id: Any) -> Response:
        term = (request.query_params.get("q") or "").strip()
        empty: dict[str, list[Any]] = {"projects": [], "tasks": [], "jobs": [], "members": []}
        full = self.has_cap(Cap.VIEW_JOBS)
        personal = [
            cap
            for cap in (Cap.ANNOTATE_JOBS, Cap.PERFORM_QC1, Cap.PERFORM_AUDIT)
            if self.has_cap(cap)
        ]
        if not term or not (full or personal):
            return Response(empty)

        project = self.project
        digits = term.upper().removeprefix("J-").strip()
        job_q = Q(name__icontains=term) | Q(batch__name__icontains=term)
        if digits.isdigit():
            num = int(digits)
            if num <= PG_INT32_MAX:
                job_q |= Q(cvat_job_id=num) | Q(pk=num)
        jobs = Job.objects.filter(project=project).filter(job_q).select_related("batch").order_by("cvat_job_id", "id")

        if not full:
            found: list[tuple[Job, str]] = []
            user = request.user
            if Cap.ANNOTATE_JOBS in personal:
                found.extend((j, f"anno/jobs?job={j.pk}") for j in jobs.filter(annotator=user)[:8])
            if Cap.PERFORM_QC1 in personal:
                found.extend((j, f"qc1/queue?job={j.pk}") for j in jobs.filter(qc1_reviewer=user)[:8])
            if Cap.PERFORM_AUDIT in personal:
                samples = (
                    AuditSample.objects.filter(auditor=user, job__in=jobs)
                    .select_related("job__batch")
                    .order_by("-id")[:8]
                )
                found.extend((s.job, f"qc2/audits/{s.audit_id}?sample={s.pk}") for s in samples)
            seen: set[int] = set()
            rows: list[dict[str, Any]] = []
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

        top_jobs = list(jobs[:6])
        lowered = term.lower()
        members = [
            {"id": row["user"]["id"], "full_name": row["user"]["full_name"], "username": row["user"]["username"]}
            for row in member_rows(project, include_password_flag=False)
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
                    {
                        "id": j.id,
                        "code": f"J-{j.cvat_job_id or j.pk}",
                        "task": j.batch_id,
                        "task_name": j.batch.name,
                    }
                    for j in top_jobs
                ],
                "members": members,
            }
        )
