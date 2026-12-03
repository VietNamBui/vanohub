from rest_framework import serializers

from accounts.serializers import ProjectScopedPrimaryKeyRelatedField, UserBriefSerializer
from jobs.models import Job

from .models import Audit, AuditSample, ErrorCategory, ReviewError, Severity


class ErrorCategorySerializer(serializers.ModelSerializer):
    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]  # DRF Meta is a config namespace, not a subtype
        model = ErrorCategory
        fields = ["id", "name", "description", "severity", "applies_to", "is_active", "weight", "auto_return"]

    def validate_name(self, name):
        qs = ErrorCategory.objects.filter(project=self.context["project"], name=name)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("Danh mục đã có loại lỗi trùng tên.")
        return name


class ReviewErrorSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source="category.name", read_only=True)
    reported_by = UserBriefSerializer(read_only=True)

    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]  # DRF Meta is a config namespace, not a subtype
        model = ReviewError
        fields = [
            "id",
            "stage",
            "rework_round",
            "category",
            "category_name",
            "severity",
            "location",
            "description",
            "reported_by",
            "created_at",
        ]


class SampleJobSerializer(serializers.ModelSerializer):
    annotator = UserBriefSerializer(read_only=True)
    qc1_reviewer = UserBriefSerializer(read_only=True)
    batch_name = serializers.CharField(source="batch.name", read_only=True)
    dataset_name = serializers.CharField(source="dataset.name", read_only=True)
    cvat_url = serializers.CharField(read_only=True)
    code = serializers.SerializerMethodField()
    is_overdue = serializers.BooleanField(read_only=True)
    issues = serializers.SerializerMethodField()

    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]  # DRF Meta is a config namespace, not a subtype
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
            "rework_round",
            "object_count",
            "frame_count",
            "cvat_start_frame",
            "cvat_job_id",
            "cvat_url",
            "cvat_stage",
            "cvat_state",
            "deadline",
            "is_overdue",
            "assigned_at",
            "issues",
        ]

    def get_code(self, job):
        return f"J-{job.cvat_job_id or job.pk}"

    def get_issues(self, job):
        from jobs.anno_views import job_issues

        return job_issues(job)


class AuditSampleSerializer(serializers.ModelSerializer):
    job = SampleJobSerializer(read_only=True)
    auditor = UserBriefSerializer(read_only=True)
    reviewed_by = UserBriefSerializer(read_only=True)
    errors = ReviewErrorSerializer(many=True, read_only=True)  # type: ignore[assignment]  # pyright: ignore[reportIncompatibleMethodOverride, reportAssignmentType]  # DRF metaclass moves declared fields into _declared_fields, so Serializer.errors stays intact at runtime; "errors" is the JSON API field name
    audit_status = serializers.CharField(source="audit.status", read_only=True)

    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]  # DRF Meta is a config namespace, not a subtype
        model = AuditSample
        fields = [
            "id",
            "audit",
            "audit_status",
            "job",
            "frames",
            "frame_marks",
            "rework_round",
            "auditor",
            "result",
            "reviewed_by",
            "reviewed_at",
            "comment",
            "errors",
        ]


class AuditSerializer(serializers.ModelSerializer):
    """Đợt QC2 của một task (tự tạo / tự chốt)."""

    batch_name = serializers.CharField(source="batch.name", read_only=True)
    dataset_name = serializers.CharField(source="batch.dataset.name", read_only=True)
    sample_count = serializers.IntegerField(read_only=True)
    passed = serializers.IntegerField(read_only=True)
    rejected = serializers.IntegerField(read_only=True)
    pending = serializers.IntegerField(read_only=True)

    scope = serializers.CharField(read_only=True)
    auditor = UserBriefSerializer(read_only=True)
    target = serializers.SerializerMethodField()
    conclusion = serializers.SerializerMethodField()
    deadline = serializers.DateTimeField(source="batch.deadline", read_only=True)

    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]  # DRF Meta is a config namespace, not a subtype
        model = Audit
        fields = [
            "id",
            "batch",
            "batch_name",
            "dataset_name",
            "status",
            "sampling_rate",
            "scope",
            "auditor",
            "target",
            "conclusion",
            "created_at",
            "completed_at",
            "sample_count",
            "passed",
            "rejected",
            "pending",
            "deadline",
        ]

    def get_target(self, audit):
        """Mục tiêu hiển thị: tên task (phạm vi Task) hoặc mã các job (phạm vi Job)."""
        if audit.scope == Audit.Scope.TASK:
            return audit.batch.name
        codes = [f"J-{s.job.cvat_job_id or s.job_id}" for s in audit.samples.all()]
        return ", ".join(codes[:3]) + (f" +{len(codes) - 3}" if len(codes) > 3 else "") if codes else audit.batch.name

    def get_conclusion(self, audit):
        from .qc2 import conclusion

        return conclusion(audit, audit.project.audit_fail_error_rate)


class AuditDetailSerializer(AuditSerializer):
    samples = serializers.SerializerMethodField()

    class Meta(AuditSerializer.Meta):
        fields = AuditSerializer.Meta.fields + ["samples"]

    def get_samples(self, audit):
        rows = []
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
    """ "Tạo audit": phạm vi Task (chọn nhiều task) hoặc Job (chọn các job đang Chờ QC2)."""

    scope = serializers.ChoiceField(choices=Audit.Scope.choices)
    tasks = serializers.ListField(child=serializers.IntegerField(), required=False, default=list)
    jobs = serializers.ListField(child=serializers.IntegerField(), required=False, default=list)
    rate = serializers.IntegerField(min_value=10, max_value=100)
    auditor = serializers.IntegerField()

    def validate(self, attrs):
        if attrs["scope"] == Audit.Scope.TASK and not attrs["tasks"]:
            raise serializers.ValidationError("Chọn ít nhất một task.")
        if attrs["scope"] == Audit.Scope.JOB and not attrs["jobs"]:
            raise serializers.ValidationError("Chọn ít nhất một job.")
        return attrs


class ErrorInputSerializer(serializers.Serializer):
    category = ProjectScopedPrimaryKeyRelatedField(
        ErrorCategory.objects.filter(is_active=True),
        does_not_exist="Loại lỗi không thuộc dự án này.",
    )
    severity = serializers.ChoiceField(choices=Severity.choices, required=False)
    location = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    description = serializers.CharField(required=False, allow_blank=True, default="")

    def validate_category(self, category):
        if category.project_id != self.context["project"].id:
            raise serializers.ValidationError("Loại lỗi không thuộc dự án này.")
        if category.applies_to == ErrorCategory.AppliesTo.QC1:
            raise serializers.ValidationError("Loại lỗi này chỉ dùng cho QC1.")
        return category


class RejectSerializer(serializers.Serializer):
    errors = ErrorInputSerializer(many=True, allow_empty=False)  # type: ignore[assignment]  # pyright: ignore[reportIncompatibleMethodOverride, reportAssignmentType]  # DRF metaclass moves declared fields into _declared_fields, so Serializer.errors stays intact at runtime; "errors" is the JSON API field name
    comment = serializers.CharField(required=False, allow_blank=True, default="")
    # Quy tắc bất biến: PM/QC1/QC2 không sửa nhãn hộ Annotator; mọi lỗi phát hiện đều trả thẳng về Annotator ("anno").
    to = serializers.ChoiceField(
        choices=["anno"],
        required=False,
        default="anno",
        error_messages={
            "invalid_choice": "Mọi lệnh trả về đều phải gửi thẳng cho Annotator sửa (to='anno'); không trả về QC1."
        },
    )


class FrameMarkSerializer(serializers.Serializer):
    """QC2 đánh dấu một frame mẫu: ok = đã xem không lỗi, error = có lỗi (kèm danh mục + ghi chú), none = bỏ."""

    frame = serializers.IntegerField()
    state = serializers.ChoiceField(choices=["ok", "error", "none"])
    category = serializers.IntegerField(required=False, allow_null=True)
    note = serializers.CharField(required=False, allow_blank=True, default="", max_length=500)


class PassSerializer(serializers.Serializer):
    comment = serializers.CharField(required=False, allow_blank=True, default="")
