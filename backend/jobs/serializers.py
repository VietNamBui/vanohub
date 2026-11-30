from collections.abc import Set as AbstractSet
from typing import Any

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from accounts.datetime_utils import PG_INT32_MAX, RFC3339DateTimeField, format_rfc3339_utc
from accounts.models import Role, User
from accounts.permissions import Cap, get_project_capabilities
from accounts.serializers import ModelMetaBase, UserBriefSerializer
from cvat_integration.assignee import current_holder
from cvat_integration.models import CvatAssigneeOutbox
from projects.models import DataStatus
from projects.serializers import ActivityLogSerializer
from quality.models import Audit, AuditSample, JobIssue, ReviewError
from teams.models import TeamMember

from .models import AnnotatorRequest, Job, JobStatus


class JobSerializer(serializers.ModelSerializer):
    code = serializers.SerializerMethodField()
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    stage = serializers.CharField(read_only=True)
    batch_name = serializers.CharField(source="batch.name", read_only=True)
    dataset_name = serializers.CharField(source="dataset.name", read_only=True)
    annotator = UserBriefSerializer(read_only=True)
    qc1_reviewer = UserBriefSerializer(read_only=True)
    deadline = RFC3339DateTimeField(read_only=True)
    assigned_at = RFC3339DateTimeField(read_only=True)
    status_changed_at = RFC3339DateTimeField(read_only=True)
    annotation_completed_at = RFC3339DateTimeField(read_only=True)
    qc1_completed_at = RFC3339DateTimeField(read_only=True)
    delivered_at = RFC3339DateTimeField(read_only=True)
    started_at = RFC3339DateTimeField(read_only=True)
    submitted_at = RFC3339DateTimeField(read_only=True)
    updated_at = RFC3339DateTimeField(read_only=True)
    is_overdue = serializers.BooleanField(read_only=True)
    due_state = serializers.CharField(read_only=True)
    hours_remaining = serializers.FloatField(read_only=True)
    overdue_hours = serializers.FloatField(read_only=True)
    is_on_time = serializers.BooleanField(read_only=True)
    max_rework_rounds = serializers.IntegerField(source="project.max_rework_rounds", read_only=True)
    escalation_policy = serializers.CharField(source="project.escalation_policy", read_only=True)
    issue_gate_enabled = serializers.BooleanField(source="project.issue_gate_enabled", read_only=True)
    rework_scope_label = serializers.CharField(source="get_rework_scope_display", read_only=True)
    progress_percent = serializers.IntegerField(read_only=True)
    open_error_count = serializers.SerializerMethodField()
    cvat_url = serializers.CharField(read_only=True)
    assignment_sync_status = serializers.SerializerMethodField()
    qc2 = serializers.SerializerMethodField()
    participants = serializers.SerializerMethodField()

    class Meta(ModelMetaBase):
        model = Job
        fields = [
            "id",
            "code",
            "name",
            "status",
            "status_label",
            "stage",
            "batch",
            "batch_name",
            "dataset",
            "dataset_name",
            "annotator",
            "qc1_reviewer",
            "qc2",
            "participants",
            "deadline",
            "is_overdue",
            "due_state",
            "hours_remaining",
            "overdue_hours",
            "is_on_time",
            "rework_round",
            "total_rework_rounds",
            "first_qc1_result",
            "max_rework_rounds",
            "escalation_policy",
            "issue_gate_enabled",
            "rework_scope",
            "rework_scope_label",
            "is_escalated",
            "is_locked",
            "frame_count",
            "object_count",
            "cvat_start_frame",
            "last_counted_objects",
            "round_credited_objects",
            "target_object_count",
            "progress_percent",
            "open_error_count",
            "started_at",
            "submitted_at",
            "assigned_at",
            "status_changed_at",
            "annotation_completed_at",
            "qc1_completed_at",
            "delivered_at",
            "cvat_job_id",
            "cvat_task_id",
            "cvat_stage",
            "cvat_state",
            "source_missing",
            "count_sync_pending",
            "cvat_url",
            "assignment_sync_status",
            "updated_at",
        ]
        read_only_fields = fields

    def get_code(self, job: Job) -> str:
        return f"J-{job.cvat_job_id or job.pk}"

    def get_assignment_sync_status(self, job: Job) -> str:
        if job.cvat_job_id is None:
            return "not_cvat"
        holder = current_holder(job)
        if holder is None:
            if job.cvat_assignee_id is None:
                return "synced"
            latest = _latest_outbox_status(job)
            return "push_failed" if latest == CvatAssigneeOutbox.Status.DEAD else "pending_push"
        account = getattr(holder, "cvat_account", None)
        if account is None:
            return "unlinked_cvat"
        if job.cvat_assignee_id == account.cvat_user_id:
            return "synced"
        latest = _latest_outbox_status(job)
        return "push_failed" if latest == CvatAssigneeOutbox.Status.DEAD else "pending_push"

    def get_participants(self, job: Job) -> list[dict[str, Any]]:
        current: dict[tuple[int, str], bool] = {}
        if job.annotator_id:
            current[(job.annotator_id, "Anno")] = True
        if job.qc1_reviewer_id:
            current[(job.qc1_reviewer_id, "QC1")] = True
        sample = _open_sample(job)
        if sample and sample.auditor_id and sample.result == "pending":
            current[(sample.auditor_id, "QC2")] = True

        seen: dict[tuple[int, str], None] = dict.fromkeys(current)
        events = getattr(job, "assign_events", None)
        if events is None:
            events = job.events.filter(action__in=["job.assign", "qc2.assign_auditor"]).order_by("created_at", "id")
        for event in events:
            for data in (event.before or {}, event.after or {}):
                if not isinstance(data, dict):
                    continue
                for field, role_label in (
                    ("annotator", "Anno"),
                    ("qc1_reviewer", "QC1"),
                    ("auditor_id", "QC2"),
                    ("auditor", "QC2"),
                ):
                    val = data.get(field)
                    if isinstance(val, int) and not isinstance(val, bool):
                        seen.setdefault((val, role_label), None)
        samples = getattr(job, "all_samples", None)
        if samples is None:
            samples = job.audit_samples.all()
        for past in samples:
            if past.auditor_id:
                seen.setdefault((past.auditor_id, "QC2"), None)

        ctx = self.context if isinstance(self.context, dict) else None
        cache: dict[int, User] = ctx.setdefault("_participant_users", {}) if ctx is not None else {}
        missing = {uid for uid, _ in seen if uid not in cache}
        if missing:
            cache.update({u.pk: u for u in User.objects.filter(pk__in=missing)})
        order = {"Anno": 0, "QC1": 1, "QC2": 2}
        rows = [
            {"user": UserBriefSerializer(cache[uid]).data, "role": role_label, "current": (uid, role_label) in current}
            for uid, role_label in seen
            if uid in cache
        ]
        return sorted(rows, key=lambda r: (order[r["role"]], not r["current"]))

    def get_qc2(self, job) -> dict[str, Any] | None:
        """QC2 gắn với mẫu audit, không gắn cứng vào job: chỉ job được lấy mẫu trong audit đang mở mới có auditor."""
        sample = _open_sample(job)
        if sample is None:
            return None
        return {
            "sample_id": sample.id,
            "audit_id": sample.audit_id,
            "result": sample.result,
            "auditor": UserBriefSerializer(sample.auditor).data if sample.auditor else None,
        }

    def get_open_error_count(self, job) -> int:
        active_round = max(job.total_rework_rounds, job.rework_round) - 1
        if active_round < 0 or job.status not in (JobStatus.REWORK, JobStatus.ANNOTATING):
            return 0
        annotated = getattr(job, "_active_rework_error_count", None)
        if annotated is not None:
            return annotated
        if hasattr(job, "_prefetched_objects_cache") and "review_errors" in job._prefetched_objects_cache:
            return sum(
                1
                for e in job._prefetched_objects_cache["review_errors"]
                if e.rework_round == active_round and not e.is_voided
            )
        return job.review_errors.filter(rework_round=active_round, is_voided=False).count()


def _latest_outbox_status(job: Job) -> str | None:
    prefetched = getattr(job, "_cvat_outbox_entries", None)
    if prefetched is not None:
        return prefetched[0].status if prefetched else None
    return (
        CvatAssigneeOutbox.objects.filter(job=job)
        .order_by("-id")
        .values_list("status", flat=True)
        .first()
    )


def _open_sample(job):
    """Mẫu QC2 hiện hành của job trong đợt audit đang mở (ưu tiên mẫu PENDING mới nhất theo id)."""
    samples = getattr(job, "open_samples", None)
    if samples is None:  # chưa prefetch (vd. trang chi tiết) → truy vấn trực tiếp
        samples = list(
            job.audit_samples.filter(audit__status="in_progress").select_related("auditor").order_by("id")
        )
    if not samples:
        return None
    pending = [s for s in samples if s.result == "pending"]
    return pending[-1] if pending else samples[-1]


class ReviewErrorBriefSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    stage = serializers.CharField()
    rework_round = serializers.IntegerField()
    job_issue = serializers.IntegerField(source="job_issue_id", allow_null=True, read_only=True)
    cvat_issue_id = serializers.IntegerField(allow_null=True, read_only=True)
    category = serializers.CharField(source="category.name")
    severity = serializers.CharField()
    verdict = serializers.CharField()
    frame_number = serializers.IntegerField(allow_null=True)
    cvat_object_id = serializers.IntegerField(allow_null=True)
    is_missing_object = serializers.BooleanField()
    location = serializers.CharField()
    description = serializers.CharField()
    is_voided = serializers.BooleanField()
    reported_by = UserBriefSerializer()
    created_at = RFC3339DateTimeField()


class JobWithErrorsSerializer(JobSerializer):
    """Mở rộng JobSerializer với danh sách lỗi QC (chèn ở to_representation để không đè thuộc tính Serializer.errors)."""

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if hasattr(instance, "_prefetched_objects_cache") and "review_errors" in instance._prefetched_objects_cache:
            review_errors = instance._prefetched_objects_cache["review_errors"]
        else:
            review_errors = instance.review_errors.select_related("category", "reported_by")
        data["errors"] = ReviewErrorBriefSerializer(review_errors, many=True).data
        return data


class JobDetailSerializer(JobSerializer):
    timeline = serializers.SerializerMethodField()
    history = serializers.SerializerMethodField()
    steps = serializers.SerializerMethodField()
    rework_durations = serializers.SerializerMethodField()

    class Meta(JobSerializer.Meta):
        fields = JobSerializer.Meta.fields + ["timeline", "history", "steps", "rework_durations"]
        read_only_fields = fields

    def get_history(self, job: Job) -> list[dict[str, Any]]:
        from .history import job_history

        return job_history(job)

    def get_steps(self, job: Job) -> list[dict[str, Any]]:
        from .history import job_steps

        return job_steps(job)

    def _timeline_events(self, job: Job) -> list[Any]:
        cached = getattr(job, "_cached_timeline_events", None)
        if cached is None:
            cached = list(job.events.select_related("actor").order_by("created_at", "id"))
            job._cached_timeline_events = cached  # type: ignore[attr-defined]  # Per-instance cache avoids duplicate timeline query between timeline and rework_durations
        return cached

    @extend_schema_field(ActivityLogSerializer(many=True))
    def get_timeline(self, job):
        return ActivityLogSerializer(self._timeline_events(job), many=True).data

    def get_rework_durations(self, job) -> list[dict[str, Any]]:
        """RW05: thời gian từng vòng rework (từ lúc bị trả sửa đến lần nộp lại kế tiếp)."""
        events = self._timeline_events(job)
        durations: list[dict[str, Any]] = []
        open_rework_at = None
        round_no = 0
        for ev in events:
            after = ev.after if isinstance(ev.after, dict) else {}
            status_val = after.get("status")
            is_rework = ev.action in ("qc1.reject", "qc2.reject") or (
                ev.action == "job.status" and status_val == JobStatus.REWORK
            )
            is_submit = ev.action == "job.status" and status_val == JobStatus.PENDING_QC1
            if is_rework and open_rework_at is None:
                open_rework_at = ev.created_at
                round_no += 1
            elif is_submit and open_rework_at is not None:
                hours = round(max(0.0, (ev.created_at - open_rework_at).total_seconds() / 3600.0), 2)
                durations.append({
                    "round": round_no,
                    "started_at": format_rfc3339_utc(open_rework_at),
                    "submitted_at": format_rfc3339_utc(ev.created_at),
                    "hours": hours,
                })
                open_rework_at = None
        if open_rework_at is not None:
            durations.append({
                "round": round_no,
                "started_at": format_rfc3339_utc(open_rework_at),
                "submitted_at": None,
                "hours": None,
            })
        return durations

    def to_representation(self, instance):
        data = super().to_representation(instance)
        review_errors = instance.review_errors.select_related("category", "reported_by")
        data["errors"] = ReviewErrorBriefSerializer(review_errors, many=True).data
        return data


def _member_with_role(project, user_id, role, label):
    if user_id is None:
        return None
    user = User.objects.filter(pk=user_id).first()
    if not user or role not in user.get_project_roles(project):
        raise serializers.ValidationError(f"{label} phải là người có vai trò {Role(role).label} trong organization.")
    return user


class AssignSerializer(serializers.Serializer):
    """Giao lại job. Gửi field nào thì đổi field đó; gửi null để bỏ người phụ trách."""

    annotator = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX, allow_null=True, required=False)
    qc1_reviewer = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX, allow_null=True, required=False)
    note = serializers.CharField(allow_blank=True, required=False, default="", max_length=2000)

    def validate(self, attrs):
        project = self.context["project"]
        if "annotator" in attrs:
            attrs["annotator"] = _member_with_role(project, attrs["annotator"], Role.ANNOTATOR, "Annotator")
        if "qc1_reviewer" in attrs:
            attrs["qc1_reviewer"] = _member_with_role(project, attrs["qc1_reviewer"], Role.QC1, "Người QC1")
        if "annotator" not in attrs and "qc1_reviewer" not in attrs:
            raise serializers.ValidationError("Chọn annotator hoặc người QC1.")
        return attrs


class AssignQc2Serializer(serializers.Serializer):
    auditor = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX)
    note = serializers.CharField(allow_blank=True, required=False, default="", max_length=2000)

    def validate_auditor(self, value: int) -> User:
        project = self.context["project"]
        user = User.objects.filter(pk=value, is_active=True).first()
        if not user or Role.QC2 not in user.get_project_roles(project):
            raise serializers.ValidationError("Người nhận phải có vị trí QC2 trong organization.")
        return user


class DeadlineSerializer(serializers.Serializer):
    deadline = RFC3339DateTimeField(allow_null=True)
    note = serializers.CharField(allow_blank=True, required=False, default="", max_length=2000)


class BulkDeadlineSerializer(DeadlineSerializer):
    ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX),
        min_length=1,
        max_length=500,
    )


class JobNoteSerializer(serializers.Serializer):
    note = serializers.CharField(allow_blank=True, required=False, default="", max_length=2000)


class ResolveEscalationSerializer(serializers.Serializer):
    annotator = serializers.IntegerField(required=False, allow_null=True, min_value=1, max_value=PG_INT32_MAX)
    note = serializers.CharField(allow_blank=True, required=False, default="", max_length=2000)


class BulkSerializer(serializers.Serializer):
    ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX),
        min_length=1,
        max_length=500,
    )


class AutoAssignSerializer(serializers.Serializer):
    stage = serializers.ChoiceField(choices=["annotation", "qc1"], default="annotation")
    job_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX),
        min_length=1,
        max_length=500,
        required=False,
        allow_null=True,
    )
    batch = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX, required=False, allow_null=True)
    dataset = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX, required=False, allow_null=True)
    candidate_user_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX),
        min_length=1,
        max_length=500,
        required=False,
        allow_null=True,
    )
    respect_wip_limit = serializers.BooleanField(required=False, default=True)
    require_cvat_linked = serializers.BooleanField(required=False, default=False)
    dry_run = serializers.BooleanField(required=False, default=False)
    note = serializers.CharField(allow_blank=True, required=False, default="", max_length=2000)

    def validate(self, attrs):
        from projects.models import Batch, Dataset

        project = self.context["project"]
        if (batch_id := attrs.get("batch")) is not None and not Batch.objects.filter(
            pk=batch_id, project=project
        ).exists():
            raise serializers.ValidationError({"batch": "Task không thuộc organization này."})
        if (dataset_id := attrs.get("dataset")) is not None and not Dataset.objects.filter(
            pk=dataset_id, project=project
        ).exists():
            raise serializers.ValidationError({"dataset": "Project không thuộc organization này."})
        return attrs


class BulkMoveBatchSerializer(serializers.Serializer):
    ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX),
        min_length=1,
        max_length=500,
    )
    batch = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX)
    note = serializers.CharField(allow_blank=True, required=False, default="", max_length=2000)

    def validate_batch(self, batch_id):
        from projects.models import Batch, DataStatus

        project = self.context["project"]
        batch = Batch.objects.select_related("dataset").filter(pk=batch_id, project=project).first()
        if not batch:
            raise serializers.ValidationError("Task đích không thuộc organization này.")
        if batch.status != DataStatus.ACTIVE or batch.dataset.status != DataStatus.ACTIVE:
            raise serializers.ValidationError("Task hoặc Project đích đã khoá hoặc đã bàn giao.")
        return batch


class AnnotatorStartSerializer(serializers.Serializer):
    note = serializers.CharField(allow_blank=True, required=False, default="", max_length=2000)


class AnnotatorSubmitSerializer(serializers.Serializer):
    note = serializers.CharField(allow_blank=True, required=False, default="", max_length=2000)
    object_count = serializers.IntegerField(min_value=0, max_value=PG_INT32_MAX, required=False, allow_null=True)


class AnnotatorRequestSerializer(serializers.ModelSerializer):
    job_name = serializers.CharField(source="job.name", read_only=True)
    batch_name = serializers.CharField(source="job.batch.name", read_only=True)
    request_type_label = serializers.CharField(source="get_request_type_display", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    error_category = serializers.CharField(source="review_error.category.name", read_only=True, default=None)
    error_location = serializers.CharField(source="review_error.location", read_only=True, default="")
    job_issue_cvat_id = serializers.IntegerField(
        source="job_issue.cvat_issue_id", read_only=True, default=None, allow_null=True
    )
    job_issue_status = serializers.CharField(source="job_issue.status", read_only=True, default="")
    created_by = UserBriefSerializer(read_only=True)
    handler = UserBriefSerializer(read_only=True)
    created_at = RFC3339DateTimeField(read_only=True)
    updated_at = RFC3339DateTimeField(read_only=True)
    resolved_at = RFC3339DateTimeField(read_only=True)

    class Meta(ModelMetaBase):
        model = AnnotatorRequest
        fields = [
            "id",
            "job",
            "job_name",
            "batch_name",
            "review_error",
            "job_issue",
            "job_issue_cvat_id",
            "job_issue_status",
            "error_category",
            "error_location",
            "request_type",
            "request_type_label",
            "status",
            "status_label",
            "title",
            "reason",
            "progress_note",
            "resolution_note",
            "created_by",
            "handler",
            "handler_role",
            "created_at",
            "updated_at",
            "resolved_at",
        ]
        read_only_fields = fields


def check_can_submit_job_request(project: Any, job: Job, user: User, *, req_type: str, caps: AbstractSet[str]) -> None:
    """Kiểm tra quyền gửi yêu cầu trên job:
    - error_dispute: chỉ Annotator đang được giao job.
    - data_issue: Annotator, QC1 phụ trách (hoặc pool QC1 hợp lệ), hoặc QC2 đang giữ mẫu audit trên job.
    """
    if req_type == AnnotatorRequest.RequestType.ERROR_DISPUTE:
        if Cap.ANNOTATE_JOBS not in caps:
            raise PermissionDenied("Chỉ Annotator mới được gửi phản hồi lỗi.")
        if job.annotator_id != user.id:
            raise serializers.ValidationError({"job": "Bạn chỉ có thể gửi yêu cầu trên job được giao cho mình."})
        return

    if Cap.ANNOTATE_JOBS in caps and job.annotator_id == user.id:
        return
    if Cap.PERFORM_QC1 in caps:
        if job.qc1_reviewer_id == user.id:
            return
        if job.qc1_reviewer_id is None and job.status in (JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING):
            in_team = (
                job.batch.team_id is None
                or TeamMember.objects.filter(team_id=job.batch.team_id, user=user).exists()
            )
            if in_team:
                from quality.qc2 import get_stage_history

                ann_ids, _, qc2_ids = get_stage_history(job)
                if user.id not in (ann_ids | qc2_ids):
                    return
    if (
        Cap.PERFORM_AUDIT in caps
        and AuditSample.objects.filter(
            job=job,
            auditor=user,
            result=AuditSample.Result.PENDING,
            audit__status=Audit.Status.IN_PROGRESS,
        ).exists()
    ):
        return
    raise serializers.ValidationError({"job": "Bạn chỉ có thể báo dữ liệu bị chặn trên job mình đang phụ trách."})


class AnnotatorRequestCreateSerializer(serializers.Serializer):
    job = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX)
    review_error = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX, required=False, allow_null=True)
    job_issue = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX, required=False, allow_null=True)
    request_type = serializers.ChoiceField(choices=AnnotatorRequest.RequestType.choices)
    title = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    reason = serializers.CharField(min_length=3, max_length=2000)

    def validate(self, attrs):
        project = self.context["project"]
        user = self.context["request"].user
        job = Job.objects.select_related("batch", "dataset").filter(pk=attrs["job"], project=project).first()
        if not job:
            raise serializers.ValidationError({"job": "Không tìm thấy job trong organization."})
        req_type = attrs["request_type"]
        caps = get_project_capabilities(user, project)
        check_can_submit_job_request(project, job, user, req_type=req_type, caps=caps)
        if job.status in (JobStatus.APPROVED, JobStatus.DELIVERED):
            raise serializers.ValidationError({"job": "Không thể gửi yêu cầu trên job đã duyệt hoặc đã bàn giao."})
        attrs["job_obj"] = job

        error_id = attrs.get("review_error")
        review_error = None
        if error_id is not None:
            if req_type != AnnotatorRequest.RequestType.ERROR_DISPUTE:
                raise serializers.ValidationError(
                    {"review_error": "Chỉ gắn review_error với yêu cầu phản hồi lỗi (error_dispute)."}
                )
            review_error = ReviewError.objects.select_related("category", "job_issue").filter(pk=error_id, job=job).first()
            if not review_error:
                raise serializers.ValidationError({"review_error": "Lỗi không thuộc job này."})
            if review_error.is_voided:
                raise serializers.ValidationError({"review_error": "Lỗi này đã được gỡ bỏ, không thể phản hồi lại."})
        attrs["review_error_obj"] = review_error

        issue_id = attrs.get("job_issue")
        job_issue = None
        if issue_id is not None:
            if req_type != AnnotatorRequest.RequestType.ERROR_DISPUTE:
                raise serializers.ValidationError({"job_issue": "Chỉ gắn job_issue với yêu cầu phản hồi lỗi (error_dispute)."})
            job_issue = JobIssue.objects.filter(pk=issue_id, job=job, project=project).first()
            if not job_issue:
                raise serializers.ValidationError({"job_issue": "Issue không thuộc job này."})
            if (
                job_issue.authority_status != JobIssue.AuthorityStatus.VALID
                or job_issue.status not in (JobIssue.Status.OPEN, JobIssue.Status.REOPENED, JobIssue.Status.ADDRESSED)
            ):
                raise serializers.ValidationError({"job_issue": "Issue này không hợp lệ hoặc không ở trạng thái có thể phản hồi."})
            if job.is_locked or job.batch.status != DataStatus.ACTIVE or job.dataset.status != DataStatus.ACTIVE:
                raise serializers.ValidationError({"job": "Job, Task hoặc Project đang bị khoá."})
            if review_error is not None and review_error.job_issue_id and review_error.job_issue_id != job_issue.pk:
                raise serializers.ValidationError({"job_issue": "JobIssue không khớp với ReviewError đã chọn."})
        elif req_type == AnnotatorRequest.RequestType.ERROR_DISPUTE and review_error is not None and review_error.job_issue_id is not None:
            job_issue = review_error.job_issue
        attrs["job_issue_obj"] = job_issue

        if req_type == AnnotatorRequest.RequestType.ERROR_DISPUTE:
            dup_qs = AnnotatorRequest.objects.filter(
                project=project,
                job=job,
                request_type=req_type,
                status=AnnotatorRequest.Status.PENDING_PM,
            )
            if review_error is not None and job_issue is not None:
                from django.db.models import Q

                dup_qs = dup_qs.filter(Q(review_error=review_error) | Q(job_issue=job_issue))
            elif review_error is not None:
                dup_qs = dup_qs.filter(review_error=review_error)
            elif job_issue is not None:
                dup_qs = dup_qs.filter(job_issue=job_issue)
            else:
                dup_qs = dup_qs.filter(review_error__isnull=True, job_issue__isnull=True)
            if dup_qs.exists():
                raise serializers.ValidationError("Đã có yêu cầu phản hồi lỗi đang chờ PM xử lý cho mục này.")
        elif (
            req_type == AnnotatorRequest.RequestType.DATA_ISSUE
            and AnnotatorRequest.objects.filter(
                project=project,
                job=job,
                request_type=req_type,
                status=AnnotatorRequest.Status.PENDING_PM,
            ).exists()
        ):
            raise serializers.ValidationError("Đã có báo cáo dữ liệu bị chặn đang chờ PM xử lý cho job này.")

        if not attrs.get("title"):
            if review_error:
                loc = f" {review_error.location}" if review_error.location else ""
                attrs["title"] = f"Không đồng ý lỗi '{review_error.category.name}'{loc}"[:255]
            elif job_issue:
                attrs["title"] = f"Phản hồi issue #{job_issue.cvat_issue_id} · {job.name}"[:255]
            elif req_type == AnnotatorRequest.RequestType.ERROR_DISPUTE:
                attrs["title"] = f"Phản hồi lỗi QC1 · {job.name}"
            else:
                attrs["title"] = attrs["reason"].strip().splitlines()[0][:255]
        return attrs


class AnnotatorRequestResolveSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=[
            AnnotatorRequest.Status.RESOLVED,
            AnnotatorRequest.Status.REJECTED,
        ]
    )
    progress_note = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)
    resolution_note = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)
