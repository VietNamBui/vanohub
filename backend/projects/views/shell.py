"""API thanh trên cùng của Organization: thông báo vận hành (/alerts/) và tìm kiếm toàn cục (/search/)."""

from __future__ import annotations

import re
from typing import Any

from django.db.models import Q
from django.utils import timezone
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
from .communications import build_dynamic_deadline_items

_AUDIT_URL_RE = re.compile(r"/(quality|qc2)/audits/(\d+)")


def _parse_audit_url(action_url: str) -> tuple[str, int] | None:
    match = _AUDIT_URL_RE.search(action_url or "")
    if not match:
        return None
    return match.group(1), int(match.group(2))


def _notification_alert_link(
    notif: UserNotification,
    *,
    can_view_jobs: bool,
    can_annotate: bool,
    can_qc1: bool,
    can_audit: bool,
    sample_by_job: dict[int, tuple[int, int]],
) -> dict[str, Any]:
    url = notif.action_url or ""
    task_id = notif.job.batch_id if notif.job is not None else notif.batch_id

    if url.endswith("/delivery"):
        return {"type": "deliver", "id": notif.batch_id}
    parsed_audit = _parse_audit_url(url)
    if parsed_audit is not None:
        prefix, audit_id = parsed_audit
        if prefix == "qc2" or not can_view_jobs:
            return {"type": "qc2_audit", "id": audit_id}
        return {"type": "audit", "id": audit_id}
    if ("/annotator/jobs/" in url or "/anno/jobs" in url) and can_annotate:
        return {"type": "my_job", "id": notif.job_id}
    if "/qc1/" in url and can_qc1:
        return {"type": "qc1_job", "id": notif.job_id}
    if "/qc2/" in url and can_audit:
        if notif.job_id and notif.job_id in sample_by_job:
            audit_id, sample_id = sample_by_job[notif.job_id]
            return {"type": "qc2_audit", "id": audit_id, "sample": sample_id}
        return {"type": "qc2_audits"}
    if "/batches" in url and can_view_jobs:
        return {"type": "task", "id": task_id} if task_id else {"type": "tasks"}
    if can_view_jobs:
        if notif.job_id:
            return {"type": "job", "id": notif.job_id, "task": task_id}
        if task_id:
            return {"type": "task", "id": task_id}
        return {"type": "dashboard"}
    if can_annotate and notif.job_id:
        return {"type": "my_job", "id": notif.job_id}
    if can_qc1 and notif.job_id:
        return {"type": "qc1_job", "id": notif.job_id}
    if can_audit:
        if notif.job_id and notif.job_id in sample_by_job:
            audit_id, sample_id = sample_by_job[notif.job_id]
            return {"type": "qc2_audit", "id": audit_id, "sample": sample_id}
        return {"type": "qc2_audits"}
    return {"type": "dashboard"}


def _deadline_alert_link(
    due: dict[str, Any],
    *,
    sample_by_job: dict[int, tuple[int, int]],
) -> dict[str, Any]:
    role_key = due.get("role_key")
    job_id = due.get("job_id")
    batch_id = due.get("batch_id")
    if role_key == "annotator":
        return {"type": "my_job", "id": job_id}
    if role_key == "qc1":
        return {"type": "qc1_job", "id": job_id}
    if role_key == "qc2":
        if job_id and job_id in sample_by_job:
            audit_id, sample_id = sample_by_job[job_id]
            return {"type": "qc2_audit", "id": audit_id, "sample": sample_id}
        return {"type": "qc2_audits"}
    return {"type": "job", "id": job_id, "task": batch_id}


def _persisted_alert_item(
    notif: UserNotification,
    *,
    can_view_jobs: bool,
    can_annotate: bool,
    can_qc1: bool,
    can_audit: bool,
    sample_by_job: dict[int, tuple[int, int]],
) -> dict[str, Any]:
    return {
        "key": f"notif:{notif.pk}",
        "notification_id": notif.pk,
        "kind": notif.category,
        "title": notif.title,
        "subtitle": notif.body,
        "at": notif.created_at,
        "pinned": notif.is_pinned_pending,
        "is_read": notif.is_read,
        "link": _notification_alert_link(
            notif,
            can_view_jobs=can_view_jobs,
            can_annotate=can_annotate,
            can_qc1=can_qc1,
            can_audit=can_audit,
            sample_by_job=sample_by_job,
        ),
    }


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class ProjectAlertsView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/alerts/ — danh sách thông báo & cảnh báo hợp nhất (hỗ trợ ?include_ops=0)."""

    required_capabilities = {"*": Cap.VIEW_PROJECT}

    def get(self, request: Any, project_id: Any) -> Response:
        user = request.user
        now = timezone.now()
        include_ops = request.query_params.get("include_ops") not in ("0", "false", "False")
        is_pm = self.has_cap(Cap.VIEW_DASHBOARD)
        can_view_jobs = self.has_cap(Cap.VIEW_JOBS)
        can_annotate = self.has_cap(Cap.ANNOTATE_JOBS)
        can_qc1 = self.has_cap(Cap.PERFORM_QC1)
        can_audit = self.has_cap(Cap.PERFORM_AUDIT)

        base_persisted_qs = UserNotification.objects.filter(project=self.project, recipient=user)
        persisted_with_rel = base_persisted_qs.select_related("job", "batch")
        pinned_persisted = list(persisted_with_rel.filter(is_pinned_pending=True).order_by("-created_at", "-id")[:200])
        other_persisted = list(persisted_with_rel.filter(is_pinned_pending=False).order_by("-created_at", "-id")[:40])
        persisted = [*pinned_persisted, *other_persisted]

        due_items: list[dict[str, Any]] = []
        if not (is_pm and include_ops):
            if len(pinned_persisted) == 200:
                notified_deadline_job_ids = set(
                    base_persisted_qs.filter(
                        category=UserNotification.Category.DEADLINE,
                        is_pinned_pending=True,
                        job_id__isnull=False,
                    ).values_list("job_id", flat=True)
                )
            else:
                notified_deadline_job_ids = {
                    n.job_id
                    for n in pinned_persisted
                    if n.category == UserNotification.Category.DEADLINE and n.job_id
                }
            due_items = build_dynamic_deadline_items(
                self.project,
                user,
                has_cap=self.has_cap,
                now=now,
                exclude_job_ids=notified_deadline_job_ids,
            )

        sample_by_job: dict[int, tuple[int, int]] = {}
        if can_audit:
            job_ids = {n.job_id for n in persisted if n.job_id is not None}
            job_ids.update(int(due["job_id"]) for due in due_items if due.get("job_id") is not None)
            if job_ids:
                for jid, aid, sid in (
                    AuditSample.objects.filter(
                        audit__project=self.project,
                        auditor=user,
                        job_id__in=job_ids,
                    )
                    .order_by("id")
                    .values_list("job_id", "audit_id", "id")
                ):
                    sample_by_job[jid] = (aid, sid)

        if is_pm and include_ops:
            items = build_project_alerts(self.project, for_pm=True)
            ready_batch_ids = {
                a["link"]["id"]
                for a in items
                if a.get("kind") == "ready" and isinstance(a.get("link"), dict) and a["link"].get("id")
            }
            audit_alert_ids = {
                a["link"]["id"]
                for a in items
                if a.get("kind") in ("audit", "audit_fail") and isinstance(a.get("link"), dict) and a["link"].get("id")
            }
            for notif in persisted:
                url = notif.action_url or ""
                if url.endswith("/delivery") and notif.batch_id in ready_batch_ids:
                    continue
                parsed_audit = _parse_audit_url(url)
                if parsed_audit is not None and parsed_audit[1] in audit_alert_ids:
                    continue
                items.append(
                    _persisted_alert_item(
                        notif,
                        can_view_jobs=can_view_jobs,
                        can_annotate=can_annotate,
                        can_qc1=can_qc1,
                        can_audit=can_audit,
                        sample_by_job=sample_by_job,
                    )
                )
        else:
            items = []
            for due in due_items:
                items.append(
                    {
                        "key": due["id"],
                        "kind": "overdue" if due["overdue"] else "due_soon",
                        "title": due["title"],
                        "subtitle": due["body"],
                        "at": due["at"],
                        "pinned": True,
                        "is_read": False,
                        "link": _deadline_alert_link(due, sample_by_job=sample_by_job),
                    }
                )
            for notif in persisted:
                items.append(
                    _persisted_alert_item(
                        notif,
                        can_view_jobs=can_view_jobs,
                        can_annotate=can_annotate,
                        can_qc1=can_qc1,
                        can_audit=can_audit,
                        sample_by_job=sample_by_job,
                    )
                )

        items.sort(key=lambda item: (bool(item.get("pinned")), item["at"]), reverse=True)
        pinned_unread = [item for item in items if item.get("pinned") and not item.get("is_read")]
        rest = [item for item in items if not (item.get("pinned") and not item.get("is_read"))]
        return Response([*pinned_unread, *rest[: max(0, 50 - len(pinned_unread))]])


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
