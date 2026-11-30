import math
from typing import Any

from rest_framework import serializers

from accounts.datetime_utils import PG_INT32_MAX, RFC3339DateTimeField
from accounts.serializers import ModelMetaBase, UserBriefSerializer
from jobs.models import Job, ReworkScope
from projects.models import SamplingMethod, StratifyBy

from .models import Audit, AuditSample, ErrorCategory, ErrorVerdict, JobIssue, ReviewError, Severity


class ErrorCategorySerializer(serializers.ModelSerializer):
    weight = serializers.IntegerField(min_value=1, max_value=32767, required=False, default=1)
    auto_return = serializers.BooleanField(required=False, default=False)

    class Meta(ModelMetaBase):
        model = ErrorCategory
        fields = [
            "id",
            "code",
            "primary_category",
            "name",
            "description",
            "severity",
            "applies_to",
            "is_active",
            "weight",
            "auto_return",
        ]

    def validate_code(self, code: str) -> str:
        cleaned = code.strip()
        if cleaned:
            qs = ErrorCategory.objects.filter(project=self.context["project"], code=cleaned)
            if self.instance:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError("Danh mục đã có loại lỗi trùng mã.")
        return cleaned

    def validate_name(self, name: str) -> str:
        qs = ErrorCategory.objects.filter(project=self.context["project"], name=name)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("Danh mục đã có loại lỗi trùng tên.")
        return name


class ReviewErrorSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source="category.name", read_only=True)
    reported_by = UserBriefSerializer(read_only=True)
    created_at = RFC3339DateTimeField(read_only=True)

    class Meta(ModelMetaBase):
        model = ReviewError
        fields = [
            "id",
            "stage",
            "rework_round",
            "job_issue",
            "cvat_issue_id",
            "category",
            "category_name",
            "severity",
            "verdict",
            "frame_number",
            "cvat_object_id",
            "is_missing_object",
            "location",
            "description",
            "is_voided",
            "reported_by",
            "created_at",
        ]
        read_only_fields = ["job_issue", "cvat_issue_id", "is_voided", "reported_by", "created_at"]


class JobIssueSerializer(serializers.ModelSerializer):
    job_name = serializers.CharField(source="job.name", read_only=True)
    author = UserBriefSerializer(read_only=True)
    ruled_by = UserBriefSerializer(read_only=True)
    cvat_synced_at = RFC3339DateTimeField(read_only=True)
    ruled_at = RFC3339DateTimeField(read_only=True)
    created_at = RFC3339DateTimeField(read_only=True)
    updated_at = RFC3339DateTimeField(read_only=True)

    class Meta(ModelMetaBase):
        model = JobIssue
        fields = [
            "id",
            "job",
            "job_name",
            "cvat_issue_id",
            "first_comment_id",
            "defect_code",
            "primary_category",
            "severity",
            "source",
            "is_clarification",
            "frame_number",
            "frame_start",
            "frame_end",
            "track_id",
            "shape_id",
            "position",
            "message",
            "author",
            "author_cvat_id",
            "author_stage",
            "authority_status",
            "status",
            "cvat_resolved",
            "cvat_last_comment_id",
            "cvat_synced_at",
            "source_missing",
            "tampered",
            "tamper_reason",
            "cvat_reopen_drift",
            "is_disputed",
            "dispute_reason",
            "ruling_label",
            "ruling_attributes",
            "ruling_note",
            "ruled_by",
            "ruled_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class JobIssueImportSerializer(serializers.Serializer):
    job = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX)
    reevaluate_rejected = serializers.BooleanField(required=False, default=False)


class JobIssueNoteSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)


class JobIssueDisputeSerializer(serializers.Serializer):
    reason = serializers.CharField(min_length=3, max_length=2000)


class JobIssueRuleSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=["ruling", "not_an_issue", "resolved"])
    ruling_label = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    ruling_attributes = serializers.DictField(required=False, default=dict)
    ruling_note = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)
    note = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)
    dispute_outcome = serializers.ChoiceField(choices=["rejected"], required=False, allow_null=True, default=None)

    def validate_ruling_attributes(self, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 32:
            raise serializers.ValidationError("ruling_attributes tối đa 32 thuộc tính.")
        clean: dict[str, str | int | float | bool | None] = {}
        for key, item in value.items():
            if not isinstance(key, str) or not key.strip() or len(key) > 64:
                raise serializers.ValidationError("Tên thuộc tính không hợp lệ.")
            if item is not None and not isinstance(item, (str, int, float, bool)):
                raise serializers.ValidationError("Giá trị thuộc tính phải là kiểu nguyên thủy (chuỗi, số, boolean).")
            if isinstance(item, float) and not math.isfinite(item):
                raise serializers.ValidationError("Giá trị số thuộc tính phải hữu hạn.")
            if isinstance(item, str) and len(item) > 255:
                raise serializers.ValidationError("Giá trị thuộc tính quá dài.")
            clean[key.strip()] = item
        return clean


class SampleJobSerializer(serializers.ModelSerializer):
    code = serializers.SerializerMethodField()
    annotator = UserBriefSerializer(read_only=True)
    qc1_reviewer = UserBriefSerializer(read_only=True)
    batch_name = serializers.CharField(source="batch.name", read_only=True)
    dataset_name = serializers.CharField(source="dataset.name", read_only=True)
    deadline = RFC3339DateTimeField(read_only=True)
    assigned_at = RFC3339DateTimeField(read_only=True)
    cvat_url = serializers.CharField(read_only=True)
    is_overdue = serializers.BooleanField(read_only=True)
    due_state = serializers.CharField(read_only=True)
    hours_remaining = serializers.FloatField(read_only=True)
    max_rework_rounds = serializers.IntegerField(source="project.max_rework_rounds", read_only=True)

    class Meta(ModelMetaBase):
        model = Job
        fields = [
            "id",
            "code",
            "name",
            "status",
            "dataset_name",
            "batch_name",
            "annotator",
            "qc1_reviewer",
            "deadline",
            "assigned_at",
            "is_overdue",
            "due_state",
            "hours_remaining",
            "rework_round",
            "max_rework_rounds",
            "object_count",
            "frame_count",
            "cvat_start_frame",
            "cvat_job_id",
            "cvat_stage",
            "cvat_state",
            "cvat_url",
        ]

    def get_code(self, job: Job) -> str:
        return f"J-{job.cvat_job_id or job.pk}"


class AuditSampleSerializer(serializers.ModelSerializer):
    job = SampleJobSerializer(read_only=True)
    job_name = serializers.CharField(source="job.name", read_only=True)
    batch_name = serializers.CharField(source="job.batch.name", read_only=True)
    dataset_name = serializers.CharField(source="job.dataset.name", read_only=True)
    cvat_url = serializers.CharField(source="job.cvat_url", read_only=True)
    auditor = UserBriefSerializer(read_only=True)
    reviewed_by = UserBriefSerializer(read_only=True)
    created_at = RFC3339DateTimeField(read_only=True)
    reviewed_at = RFC3339DateTimeField(read_only=True)
    reviewed_cvat_updated_at = RFC3339DateTimeField(read_only=True)
    annotation_modified_after_review = serializers.SerializerMethodField()
    audit_status = serializers.CharField(source="audit.status", read_only=True)

    class Meta(ModelMetaBase):
        model = AuditSample
        fields = [
            "id",
            "audit",
            "audit_status",
            "job",
            "job_name",
            "batch_name",
            "dataset_name",
            "cvat_url",
            "frames",
            "frame_marks",
            "rework_round",
            "checked_object_count",
            "auditor",
            "result",
            "created_at",
            "reviewed_by",
            "reviewed_at",
            "reviewed_cvat_updated_at",
            "annotation_modified_after_review",
            "comment",
            "errors",
        ]

    def get_annotation_modified_after_review(self, sample: AuditSample) -> bool:
        return bool(
            sample.reviewed_cvat_updated_at is not None
            and sample.job.cvat_updated_at is not None
            and sample.job.cvat_updated_at > sample.reviewed_cvat_updated_at
        )

    def get_fields(self) -> dict[str, Any]:
        fields = super().get_fields()
        fields["errors"] = ReviewErrorSerializer(many=True, read_only=True)
        return fields


class AuditSerializer(serializers.ModelSerializer):
    """Đợt QC2 của một task hoặc nhóm job."""

    batch_name = serializers.CharField(source="batch.name", read_only=True)
    dataset_name = serializers.CharField(source="batch.dataset.name", read_only=True)
    scope = serializers.CharField(read_only=True)
    method = serializers.CharField(read_only=True)
    stratify_by = serializers.CharField(read_only=True)
    auditor = UserBriefSerializer(read_only=True)
    target = serializers.SerializerMethodField()
    conclusion = serializers.SerializerMethodField()
    deadline = RFC3339DateTimeField(source="batch.deadline", read_only=True)
    created_at = RFC3339DateTimeField(read_only=True)
    completed_at = RFC3339DateTimeField(read_only=True)
    sample_count = serializers.IntegerField(read_only=True)
    passed = serializers.IntegerField(read_only=True)
    rejected = serializers.IntegerField(read_only=True)
    pending = serializers.IntegerField(read_only=True)

    class Meta(ModelMetaBase):
        model = Audit
        fields = [
            "id",
            "batch",
            "batch_name",
            "dataset_name",
            "status",
            "sampling_rate",
            "scope",
            "method",
            "stratify_by",
            "auditor",
            "target",
            "conclusion",
            "deadline",
            "created_at",
            "completed_at",
            "sample_count",
            "passed",
            "rejected",
            "pending",
        ]

    def get_target(self, audit: Audit) -> str:
        if audit.scope == Audit.Scope.TASK:
            return audit.batch.name
        codes = [f"J-{s.job.cvat_job_id or s.job_id}" for s in audit.samples.all()]
        if not codes:
            return audit.batch.name
        return ", ".join(codes[:3]) + (f" +{len(codes) - 3}" if len(codes) > 3 else "")

    def get_conclusion(self, audit: Audit) -> dict[str, Any]:
        from .qc2 import conclusion

        return conclusion(audit, audit.project.audit_fail_error_rate)


class AuditDetailSerializer(AuditSerializer):
    samples = serializers.SerializerMethodField()

    class Meta(AuditSerializer.Meta):
        fields = AuditSerializer.Meta.fields + ["samples"]

    def get_samples(self, audit: Audit) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for s in audit.samples.select_related("job", "auditor").prefetch_related("errors__category"):
            reason = s.comment or "; ".join(
                f"{e.category.name}" + (f" tại {e.location}" if e.location else "") for e in s.errors.all()
            )
            rows.append(
                {
                    "id": s.id,
                    "job": s.job_id,
                    "code": f"J-{s.job.cvat_job_id or s.job_id}",
                    "task": s.job.batch_id,
                    "frames": s.frames,
                    "result": s.result,
                    "reason": reason,
                    "auditor": UserBriefSerializer(s.auditor).data if s.auditor else None,
                }
            )
        return rows


class CreateAuditSerializer(serializers.Serializer):
    scope = serializers.ChoiceField(choices=Audit.Scope.choices)
    tasks = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX),
        required=False,
        default=list,
    )
    jobs = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX),
        required=False,
        default=list,
    )
    rate = serializers.IntegerField(min_value=10, max_value=100)
    auditor = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX)
    method = serializers.ChoiceField(choices=SamplingMethod.choices, required=False, allow_blank=True, default="")
    stratify_by = serializers.ChoiceField(choices=StratifyBy.choices, required=False, allow_blank=True, default="")

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if attrs["scope"] == Audit.Scope.TASK and not attrs["tasks"]:
            raise serializers.ValidationError("Chọn ít nhất một task.")
        if attrs["scope"] == Audit.Scope.JOB and not attrs["jobs"]:
            raise serializers.ValidationError("Chọn ít nhất một job.")
        return attrs


_INVALID_CATEGORY_MSG = "Loại lỗi không hợp lệ hoặc không thuộc dự án này."


class _ProjectErrorCategoryField(serializers.PrimaryKeyRelatedField):
    default_error_messages = {
        **serializers.PrimaryKeyRelatedField.default_error_messages,
        "does_not_exist": _INVALID_CATEGORY_MSG,
        "incorrect_type": _INVALID_CATEGORY_MSG,
    }

    def get_queryset(self):
        project = self.context.get("project")
        if project is None:
            return ErrorCategory.objects.none()
        return ErrorCategory.objects.filter(project=project, is_active=True)


class _BaseErrorInputSerializer(serializers.Serializer):
    category = _ProjectErrorCategoryField(queryset=ErrorCategory.objects.none())
    job_issue = serializers.IntegerField(
        min_value=1, max_value=PG_INT32_MAX, required=False, allow_null=True, default=None
    )
    severity = serializers.ChoiceField(choices=Severity.choices, required=False)
    verdict = serializers.ChoiceField(choices=ErrorVerdict.choices, required=False, default=ErrorVerdict.FAIL)
    frame_number = serializers.IntegerField(
        min_value=0, max_value=PG_INT32_MAX, required=False, allow_null=True, default=None
    )
    cvat_object_id = serializers.IntegerField(
        min_value=1, max_value=PG_INT32_MAX, required=False, allow_null=True, default=None
    )
    is_missing_object = serializers.BooleanField(required=False, default=False)
    location = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    description = serializers.CharField(required=False, allow_blank=True, default="")

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if attrs.get("is_missing_object") and attrs.get("job_issue") is None:
            if attrs.get("cvat_object_id") is not None:
                raise serializers.ValidationError(
                    {"cvat_object_id": "Lỗi thiếu đối tượng không được gắn cvat_object_id."}
                )
            if attrs.get("verdict", ErrorVerdict.FAIL) == ErrorVerdict.EDGE:
                raise serializers.ValidationError(
                    {"verdict": "Lỗi thiếu đối tượng phải có kết luận 'fail', không được chọn 'edge'."}
                )
        return attrs


class ErrorInputSerializer(_BaseErrorInputSerializer):
    def validate_category(self, category: ErrorCategory) -> ErrorCategory:
        if category.project_id != self.context["project"].id:
            raise serializers.ValidationError("Loại lỗi không thuộc dự án này.")
        if category.applies_to == ErrorCategory.AppliesTo.QC1:
            raise serializers.ValidationError("Loại lỗi này chỉ dùng cho QC1.")
        return category


class _RejectErrorsMixin(serializers.Serializer):
    comment = serializers.CharField(required=False, allow_blank=True, default="")
    rework_scope = serializers.ChoiceField(choices=ReworkScope.choices, required=False, default=ReworkScope.PARTIAL)

    def validate_errors(self, errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if len(errors) > 200:
            raise serializers.ValidationError("Tối đa 200 lỗi cho mỗi lượt từ chối.")
        return errors


class RejectSerializer(_RejectErrorsMixin):
    to = serializers.ChoiceField(choices=["anno", "qc1"], required=False, default="anno")

    def validate_to(self, value: str) -> str:
        if value != "anno":
            raise serializers.ValidationError(
                "QC1 không có quyền sửa nhãn; mọi lượt trả sửa từ QC2 phải gửi về Annotator ('anno')."
            )
        return value

    def get_fields(self) -> dict[str, Any]:
        fields = super().get_fields()
        fields["errors"] = ErrorInputSerializer(many=True, allow_empty=False)
        return fields


class FrameMarkSerializer(serializers.Serializer):
    frame = serializers.IntegerField(min_value=0, max_value=PG_INT32_MAX)
    state = serializers.ChoiceField(choices=["ok", "error", "none"])
    category = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX, required=False, allow_null=True)
    note = serializers.CharField(required=False, allow_blank=True, default="", max_length=500)


class Qc1ReturnSerializer(serializers.Serializer):
    category = _ProjectErrorCategoryField(queryset=ErrorCategory.objects.none())
    location = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    description = serializers.CharField(max_length=1000)

    def validate_category(self, category: ErrorCategory) -> ErrorCategory:
        if category.project_id != self.context["project"].id:
            raise serializers.ValidationError("Danh mục lỗi không thuộc organization này.")
        if category.applies_to == ErrorCategory.AppliesTo.QC2:
            raise serializers.ValidationError("Danh mục lỗi này chỉ dùng cho QC2.")
        return category


class AssignAuditorSerializer(serializers.Serializer):
    auditor = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX)
    note = serializers.CharField(allow_blank=True, required=False, default="", max_length=2000)


class PassSerializer(serializers.Serializer):
    comment = serializers.CharField(required=False, allow_blank=True, default="")


class Qc1StartSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True, default="")


class Qc1ErrorInputSerializer(_BaseErrorInputSerializer):
    def validate_category(self, category: ErrorCategory) -> ErrorCategory:
        if category.project_id != self.context["project"].id:
            raise serializers.ValidationError("Loại lỗi không thuộc dự án này.")
        if category.applies_to == ErrorCategory.AppliesTo.QC2:
            raise serializers.ValidationError("Loại lỗi này chỉ dùng cho QC2.")
        return category


class Qc1RejectSerializer(_RejectErrorsMixin):
    def get_fields(self) -> dict[str, Any]:
        fields = super().get_fields()
        fields["errors"] = Qc1ErrorInputSerializer(many=True, allow_empty=False)
        return fields
