from typing import Any, cast

from rest_framework import serializers

from accounts.models import Role, User
from accounts.serializers import UserBriefSerializer
from projects.serializers import ActivityLogSerializer

from .models import Job


class JobSerializer(serializers.ModelSerializer):
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    stage = serializers.CharField(read_only=True)
    batch_name = serializers.CharField(source="batch.name", read_only=True)
    dataset_name = serializers.CharField(source="dataset.name", read_only=True)
    annotator = UserBriefSerializer(read_only=True)
    qc1_reviewer = UserBriefSerializer(read_only=True)
    is_overdue = serializers.BooleanField(read_only=True)
    max_rework_rounds = serializers.IntegerField(source="project.max_rework_rounds", read_only=True)
    cvat_url = serializers.CharField(read_only=True)
    qc2 = serializers.SerializerMethodField()
    code = serializers.SerializerMethodField()
    participants = serializers.SerializerMethodField()

    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]  # DRF Meta is a config namespace, not a subtype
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
            "deadline",
            "is_overdue",
            "rework_round",
            "max_rework_rounds",
            "is_escalated",
            "is_locked",
            "frame_count",
            "object_count",
            "cvat_start_frame",
            "cvat_job_id",
            "cvat_task_id",
            "cvat_stage",
            "cvat_state",
            "cvat_url",
            "updated_at",
            "assigned_at",
            "status_changed_at",
            "annotation_completed_at",
            "qc1_completed_at",
            "delivered_at",
            "first_qc1_result",
            "first_qc1_decided_at",
            "participants",
        ]
        read_only_fields = fields

    def get_participants(self, job):
        """Mọi người đã / đang tham gia job (cột "Nhân sự tham gia"), theo thứ tự Anno → QC1 → QC2.

        [{"user", "role": "Anno"|"QC1"|"QC2", "current": bool}] — current = false là người đã bị gỡ / đổi
        (lấy từ nhật ký giao việc và các lượt QC2 trước đây).
        """
        current = {}
        if job.annotator_id:
            current[(job.annotator_id, "Anno")] = True
        if job.qc1_reviewer_id:
            current[(job.qc1_reviewer_id, "QC1")] = True
        sample = _open_sample(job)
        if sample and sample.auditor_id and sample.result == "pending":
            current[(sample.auditor_id, "QC2")] = True

        seen = dict.fromkeys(current)
        events = getattr(job, "assign_events", None)
        if events is None:
            events = job.events.filter(action__in=["job.assign", "job.assign_qc2", "qc2.assign_auditor"]).order_by(
                "created_at", "id"
            )
        for event in events:
            for data in (event.before or {}, event.after or {}):
                for field, role in (
                    ("annotator", "Anno"),
                    ("qc1_reviewer", "QC1"),
                    ("auditor", "QC2"),
                    ("auditor_id", "QC2"),
                ):
                    if isinstance(data.get(field), int):
                        seen.setdefault((data[field], role), None)
        samples = getattr(job, "all_samples", None)
        if samples is None:
            samples = job.audit_samples.all()
        for past in samples:
            if past.auditor_id:
                seen.setdefault((past.auditor_id, "QC2"), None)

        # context là dict lúc chạy (stub DRF khai báo Mapping) → cache dùng chung giữa các dòng của list.
        cache = cast("dict[str, Any]", self.context).setdefault("_participant_users", {})
        missing = {uid for uid, _ in seen if uid not in cache}
        if missing:
            cache.update({u.pk: u for u in User.objects.filter(pk__in=missing)})
        order = {"Anno": 0, "QC1": 1, "QC2": 2}
        rows = [
            {"user": UserBriefSerializer(cache[uid]).data, "role": role, "current": (uid, role) in current}
            for uid, role in seen
            if uid in cache
        ]
        return sorted(rows, key=lambda r: (order[r["role"]], not r["current"]))

    def get_code(self, job):
        """Mã hiển thị "J-<id CVAT job>" — khớp với số job PM thấy trên CVAT."""
        return f"J-{job.cvat_job_id or job.pk}"

    def get_qc2(self, job):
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


def _open_sample(job):
    """Mẫu QC2 của job trong đợt audit đang mở (None nếu job không được lấy mẫu)."""
    samples = getattr(job, "open_samples", None)
    if samples is None:  # chưa prefetch (vd. trang chi tiết) → truy vấn trực tiếp
        samples = list(job.audit_samples.filter(audit__status="in_progress").select_related("auditor"))
    return samples[0] if samples else None


class ReviewErrorBriefSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    stage = serializers.CharField()
    rework_round = serializers.IntegerField()
    category = serializers.CharField(source="category.name")
    severity = serializers.CharField()
    location = serializers.CharField()
    description = serializers.CharField()
    reported_by = UserBriefSerializer()
    created_at = serializers.DateTimeField()


class JobDetailSerializer(JobSerializer):
    timeline = serializers.SerializerMethodField()
    history = serializers.SerializerMethodField()
    steps = serializers.SerializerMethodField()
    # Trường API "errors" (giữ hợp đồng JSON); SerializerMetaclass chuyển Field vào _declared_fields nên
    # property Serializer.errors không bị che lúc chạy.
    errors = serializers.SerializerMethodField()  # type: ignore[assignment]  # pyright: ignore[reportIncompatibleMethodOverride, reportAssignmentType]
    fpy = serializers.SerializerMethodField()
    issues = serializers.SerializerMethodField()

    class Meta(JobSerializer.Meta):
        fields = JobSerializer.Meta.fields + ["timeline", "history", "steps", "errors", "fpy", "issues"]
        read_only_fields = fields

    def get_timeline(self, job):
        return ActivityLogSerializer(job.events.select_related("actor").order_by("created_at", "id"), many=True).data

    def get_history(self, job):
        """Nhật ký đã diễn giải thành câu (mục "Lịch sử thay đổi"), mới nhất trước."""
        from .history import job_history

        return job_history(job)

    def get_steps(self, job):
        """Mục "Lịch sử": các bước công việc đã qua (kể cả các vòng trả về / làm lại), bước đang làm, bước chưa tới."""
        from .history import job_steps

        return job_steps(job)

    def get_issues(self, job):
        """Issue QC ghi trên CVAT vào job (frame, nội dung, người ghi, đã sửa chưa) — như màn Anno."""
        from .anno_views import job_issues  # import trễ: anno_views import serializers

        return job_issues(job)

    def get_errors(self, job):
        errors = job.review_errors.select_related("category", "reported_by")
        return ReviewErrorBriefSerializer(errors, many=True).data

    def get_fpy(self, job):
        """FPY vòng 0 cấp Job (CL14) và chi tiết từng `track_id` (30-frame)."""
        from analytics.fpy import evaluate_job_fpy

        return evaluate_job_fpy(job)


def _member_with_role(project, user_id, role, label):
    if user_id is None:
        return None
    user = User.objects.filter(pk=user_id).first()
    if not user or role not in user.get_project_roles(project):
        raise serializers.ValidationError(f"{label} phải là người có vai trò {Role(role).label} trong dự án.")
    return user


class AssignSerializer(serializers.Serializer):
    """Giao lại job. Gửi field nào thì đổi field đó; gửi null để bỏ người phụ trách."""

    annotator = serializers.IntegerField(allow_null=True, required=False)
    qc1_reviewer = serializers.IntegerField(allow_null=True, required=False)
    note = serializers.CharField(allow_blank=True, required=False, default="")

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
    auditor = serializers.IntegerField()

    def validate_auditor(self, value):
        project = self.context["project"]
        user = User.objects.filter(pk=value).first()
        if not user or Role.QC2 not in user.get_project_roles(project):
            raise serializers.ValidationError("Người nhận phải có vị trí QC2 trong organization.")
        return user


class DeadlineSerializer(serializers.Serializer):
    deadline = serializers.DateTimeField(allow_null=True)
    note = serializers.CharField(allow_blank=True, required=False, default="")


class BulkSerializer(serializers.Serializer):
    ids = serializers.ListField(child=serializers.IntegerField(), min_length=1, max_length=500)
