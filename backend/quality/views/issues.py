from typing import Any

from django.db.models import Q
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response

from accounts.datetime_utils import parse_int_param
from accounts.pagination import StandardPagination
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.validation import validated_dict
from cvat_integration.client import CvatError, sanitize_cvat_gateway_error
from jobs.models import (
    ACTIVE_ANNOTATOR_STATUSES,
    Job,
)
from jobs.services import ensure_editable

from ..issues import (
    address_job_issue,
    dispute_job_issue,
    import_job_issues,
    pm_rule_job_issue,
    reopen_job_issue,
    resolve_job_issue,
)
from ..models import AuditSample, JobIssue
from ..qc1 import (
    _qc1_visible_jobs,
)
from ..serializers import (
    JobIssueDisputeSerializer,
    JobIssueImportSerializer,
    JobIssueNoteSerializer,
    JobIssueRuleSerializer,
    JobIssueSerializer,
)


def _parse_bool_param(raw: str | None) -> bool | None:
    if raw is None or raw == "":
        return None
    low = raw.strip().lower()
    if low in ("1", "true"):
        return True
    if low in ("0", "false"):
        return False
    return None


class JobIssueViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Quản lý và đồng bộ CVAT JobIssue theo 4 vai trò (PQ01 + luật bốn mắt)."""

    serializer_class = JobIssueSerializer
    pagination_class = StandardPagination
    lookup_value_regex = r"\d+"
    required_capabilities = {
        "list": [Cap.VIEW_JOBS, Cap.PERFORM_QC1, Cap.PERFORM_AUDIT, Cap.ANNOTATE_JOBS],
        "retrieve": [Cap.VIEW_JOBS, Cap.PERFORM_QC1, Cap.PERFORM_AUDIT, Cap.ANNOTATE_JOBS],
        "import_": [Cap.VIEW_JOBS, Cap.PERFORM_QC1, Cap.PERFORM_AUDIT, Cap.ANNOTATE_JOBS],
        "address": Cap.ANNOTATE_JOBS,
        "dispute": Cap.ANNOTATE_JOBS,
        "resolve": [Cap.PERFORM_QC1, Cap.PERFORM_AUDIT, Cap.MANAGE_JOBS],
        "reopen": [Cap.PERFORM_QC1, Cap.PERFORM_AUDIT, Cap.MANAGE_JOBS],
        "rule": Cap.MANAGE_JOBS,
        "*": Cap.VIEW_JOBS,
    }

    def _base_queryset(self) -> Any:
        return JobIssue.objects.filter(project=self.project).select_related(
            "job", "job__batch", "job__dataset", "author", "ruled_by"
        )

    def _user_can_access_job(self, job: Job) -> bool:
        user = self.request.user
        if self.has_cap(Cap.VIEW_JOBS):
            return True
        if self.has_cap(Cap.ANNOTATE_JOBS) and job.annotator_id == user.id:
            return True
        if self.has_cap(Cap.PERFORM_AUDIT) and AuditSample.objects.filter(job=job, auditor=user).exists():
            return True
        return bool(self.has_cap(Cap.PERFORM_QC1) and _qc1_visible_jobs(self.project, user).filter(pk=job.pk).exists())

    def get_queryset(self) -> Any:
        queryset = self._base_queryset()
        user = self.request.user
        if not self.has_cap(Cap.VIEW_JOBS):
            scope_q = Q(pk__isnull=True)
            if self.has_cap(Cap.ANNOTATE_JOBS):
                scope_q |= Q(job__annotator=user)
            if self.has_cap(Cap.PERFORM_AUDIT):
                scope_q |= Q(job__audit_samples__auditor=user) | Q(author=user)
            if self.has_cap(Cap.PERFORM_QC1):
                scope_q |= Q(job_id__in=_qc1_visible_jobs(self.project, user).values("pk"))
            queryset = queryset.filter(scope_q).distinct()

        p = self.request.query_params
        if p.get("job"):
            queryset = queryset.filter(job_id=parse_int_param(p["job"], "job"))
        if p.get("status"):
            statuses = [s.strip() for s in p["status"].split(",") if s.strip()]
            if statuses:
                queryset = queryset.filter(status__in=statuses)
        if p.get("severity"):
            severities = [s.strip() for s in p["severity"].split(",") if s.strip()]
            if severities:
                queryset = queryset.filter(severity__in=severities)
        if p.get("primary_category"):
            primaries = [c.strip() for c in p["primary_category"].split(",") if c.strip()]
            if primaries:
                queryset = queryset.filter(primary_category__in=primaries)
        if p.get("authority_status"):
            queryset = queryset.filter(authority_status=p["authority_status"])
        for field in ("is_clarification", "is_disputed", "tampered", "source_missing"):
            parsed = _parse_bool_param(p.get(field))
            if parsed is not None:
                queryset = queryset.filter(**{field: parsed})
        return queryset.order_by("-created_at", "-id")

    def get_object(self) -> Any:
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        try:
            parse_int_param(self.kwargs.get(lookup_url_kwarg), "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy issue trong organization.") from exc
        return super().get_object()

    def _parse_issue_pk(self, pk: Any) -> int:
        try:
            return parse_int_param(pk, "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy issue trong organization.") from exc

    def _serialized_issue(self, issue_pk: int) -> dict[str, Any]:
        fresh = self._base_queryset().get(pk=issue_pk)
        return dict(JobIssueSerializer(fresh, context=self.get_serializer_context()).data)

    @action(detail=False, methods=["post"], url_path="import")
    def import_(self, request: Any, project_id: Any) -> Response:
        data = validated_dict(JobIssueImportSerializer(data=request.data))
        reevaluate_rejected = bool(data.get("reevaluate_rejected", False))
        if reevaluate_rejected and not self.has_cap(Cap.MANAGE_JOBS):
            raise PermissionDenied("Chỉ Project Manager mới được thẩm định lại thẩm quyền issue.")
        job = (
            Job.objects.select_related("batch", "dataset", "project")
            .filter(pk=data["job"], project=self.project)
            .first()
        )
        if job is None:
            raise NotFound("Không tìm thấy job trong organization.")
        if not self._user_can_access_job(job):
            raise PermissionDenied("Bạn không có quyền nhập issue cho job này.")
        if (
            not self.has_cap(Cap.VIEW_JOBS)
            and not self.has_cap(Cap.PERFORM_QC1)
            and not self.has_cap(Cap.PERFORM_AUDIT)
            and job.status not in ACTIVE_ANNOTATOR_STATUSES
        ):
            raise ValidationError("Chỉ có thể đồng bộ issue khi job đang ở giai đoạn Annotator.")
        ensure_editable(job)
        if job.cvat_job_id is None:
            raise ValidationError("Job này chưa liên kết với CVAT.")
        try:
            result = import_job_issues(
                job.pk,
                project=self.project,
                timeout=10.0,
                max_duration_seconds=30.0,
                reevaluate_rejected=reevaluate_rejected,
                reevaluate_actor=request.user if reevaluate_rejected else None,
            )
        except CvatError as exc:
            return Response({"detail": sanitize_cvat_gateway_error(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(
            {
                "job": result["job"],
                "created": result["created"],
                "updated": result["updated"],
                "reauthorized": result.get("reauthorized", 0),
                "total": result["total"],
                "issues": JobIssueSerializer(result["issues"], many=True, context=self.get_serializer_context()).data,
            }
        )

    def _require_visible_issue(self, pk: Any) -> int:
        issue_pk = self._parse_issue_pk(pk)
        if not self.get_queryset().filter(pk=issue_pk).exists():
            raise NotFound("Không tìm thấy issue trong organization.")
        return issue_pk

    @action(detail=True, methods=["post"])
    def address(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        issue_pk = self._require_visible_issue(pk)
        data = validated_dict(JobIssueNoteSerializer(data=request.data))
        issue = address_job_issue(self.project, issue_pk, actor=request.user, note=data["note"])
        return Response(self._serialized_issue(issue.pk))

    @action(detail=True, methods=["post"])
    def dispute(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        issue_pk = self._require_visible_issue(pk)
        data = validated_dict(JobIssueDisputeSerializer(data=request.data))
        issue, req = dispute_job_issue(self.project, issue_pk, actor=request.user, reason=data["reason"])
        return Response({"issue": self._serialized_issue(issue.pk), "request_id": req.pk})

    @action(detail=True, methods=["post"])
    def resolve(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        issue_pk = self._require_visible_issue(pk)
        data = validated_dict(JobIssueNoteSerializer(data=request.data))
        issue = resolve_job_issue(
            self.project,
            issue_pk,
            actor=request.user,
            note=data["note"],
            can_manage_jobs=self.has_cap(Cap.MANAGE_JOBS),
            can_audit=self.has_cap(Cap.PERFORM_AUDIT),
        )
        return Response(self._serialized_issue(issue.pk))

    @action(detail=True, methods=["post"])
    def reopen(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        issue_pk = self._require_visible_issue(pk)
        data = validated_dict(JobIssueNoteSerializer(data=request.data))
        issue = reopen_job_issue(
            self.project,
            issue_pk,
            actor=request.user,
            note=data["note"],
            can_manage_jobs=self.has_cap(Cap.MANAGE_JOBS),
            can_audit=self.has_cap(Cap.PERFORM_AUDIT),
        )
        return Response(self._serialized_issue(issue.pk))

    @action(detail=True, methods=["post"])
    def rule(self, request: Any, project_id: Any, pk: Any = None) -> Response:
        issue_pk = self._parse_issue_pk(pk)
        data = validated_dict(JobIssueRuleSerializer(data=request.data))
        issue = pm_rule_job_issue(
            self.project,
            issue_pk,
            actor=request.user,
            decision=data["decision"],
            ruling_label=data["ruling_label"],
            ruling_attributes=data["ruling_attributes"],
            ruling_note=data["ruling_note"] or data["note"],
            dispute_outcome=data["dispute_outcome"],
        )
        return Response(self._serialized_issue(issue.pk))
