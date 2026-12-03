from typing import TYPE_CHECKING

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone

if TYPE_CHECKING:
    # Chỉ cho type checker: pyright không chạy plugin mypy của django-stubs nên không tự thấy
    # pk ngầm định, cột <fk>_id, related manager ngược và get_<field>_display.
    from django.db.models.fields.related_descriptors import RelatedManager

    from projects.models import ActivityLog
    from quality.models import AuditSample, ReviewError


class JobStatus(models.TextChoices):
    """ĐỀ XUẤT (đã được đồng ý dùng tạm, chưa chốt chính thức).

    L3 (TL xác nhận lên QC2) và L4 (PM accept batch) bỏ qua trong MVP:
    QC1 pass → Chờ QC2; QC2 xong → Đã duyệt.
    """

    PENDING_ANNOTATION = "pending_annotation", "Chờ annotate"
    ANNOTATING = "annotating", "Đang annotate"
    PENDING_QC1 = "pending_qc1", "Chờ QC1"
    QC1_REVIEWING = "qc1_reviewing", "Đang QC1"
    REWORK = "rework", "Rework"
    PENDING_QC2 = "pending_qc2", "Chờ QC2"
    APPROVED = "approved", "Đã duyệt"
    DELIVERED = "delivered", "Đã bàn giao"


class FirstQc1Result(models.TextChoices):
    PASS = "pass", "Đạt lần đầu"
    REJECT = "reject", "Trả về lần đầu"


# Nhóm trạng thái theo stage, dùng cho tab lọc và Data Queue.
STAGE_STATUSES = {
    "annotation": [JobStatus.PENDING_ANNOTATION, JobStatus.ANNOTATING, JobStatus.REWORK],
    "qc1": [JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING],
    "qc2": [JobStatus.PENDING_QC2],
    "done": [JobStatus.APPROVED, JobStatus.DELIVERED],
}
OPEN_STATUSES = STAGE_STATUSES["annotation"] + STAGE_STATUSES["qc1"] + STAGE_STATUSES["qc2"]


class Job(models.Model):
    project = models.ForeignKey("projects.Project", on_delete=models.CASCADE, related_name="jobs")
    # project = organization; dataset = CVAT project; batch = CVAT task (xem projects/models.py).
    dataset = models.ForeignKey("projects.Dataset", on_delete=models.CASCADE, related_name="jobs")
    batch = models.ForeignKey("projects.Batch", on_delete=models.CASCADE, related_name="jobs")
    name = models.CharField(max_length=200)
    status = models.CharField(max_length=30, choices=JobStatus.choices, default=JobStatus.PENDING_ANNOTATION)

    annotator = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="annotated_jobs"
    )
    qc1_reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="qc1_jobs"
    )
    deadline = models.DateTimeField(null=True, blank=True)
    rework_round = models.PositiveSmallIntegerField(default=0)
    is_escalated = models.BooleanField(default=False)
    is_locked = models.BooleanField(default=False)

    frame_count = models.PositiveIntegerField(default=0)
    object_count = models.PositiveIntegerField(default=0, help_text="Số object/cuboid (đồng bộ từ CVAT)")

    # --- Liên kết CVAT (CVAT là nguồn dữ liệu annotation; trạng thái do Vanohub quản lý) ---
    cvat_job_id = models.PositiveIntegerField(null=True, blank=True, unique=True)
    cvat_task_id = models.PositiveIntegerField(null=True, blank=True)
    # Frame đầu của job trong task (CVAT đánh số frame theo task) — để chỉ đúng frame cần QC2 kiểm.
    cvat_start_frame = models.PositiveIntegerField(default=0)
    cvat_stage = models.CharField(max_length=30, blank=True)
    cvat_state = models.CharField(max_length=30, blank=True)
    # Assignee hiện tại bên CVAT (ID user CVAT) — để biết đã đồng bộ người giữ job sang CVAT chưa.
    cvat_assignee_id = models.PositiveIntegerField(null=True, blank=True)

    # --- Mốc thời gian (cho Ngày giao, thời gian chờ QC2, sản lượng theo ngày) ---
    assigned_at = models.DateTimeField(null=True, blank=True)
    status_changed_at = models.DateTimeField(null=True, blank=True)
    annotation_completed_at = models.DateTimeField(null=True, blank=True)
    # updated_date của job trên CVAT lần đồng bộ trước — CVAT đổi giá trị này mỗi lần lưu annotation,
    # nên khác đi nghĩa là job vừa được lưu → đếm lại object (sản lượng cập nhật trong lúc làm).
    cvat_updated_at = models.DateTimeField(null=True, blank=True)

    # --- Auto QC 2D (tool cvat-auto-qc): chỉ hỗ trợ Anno, KHÔNG vào báo cáo / KPI / rework ---
    # Anno tự bật / tắt cho từng job. Bật: khi Anno chuyển completed trên CVAT, VanoHub chưa giao QC1 mà gửi job
    # qua tool; có lỗi / cảnh báo → trả lại Anno, sạch → mới giao QC1.
    auto_qc_enabled = models.BooleanField(default=False)
    auto_qc_state = models.CharField(
        max_length=10, blank=True, help_text="'' | running | issues | passed | skipped | failed"
    )
    auto_qc_runs = models.PositiveSmallIntegerField(default=0)
    auto_qc_errors = models.PositiveIntegerField(default=0)
    auto_qc_warnings = models.PositiveIntegerField(default=0)
    auto_qc_started_at = models.DateTimeField(null=True, blank=True)
    auto_qc_finished_at = models.DateTimeField(null=True, blank=True)
    auto_qc_message = models.CharField(max_length=255, blank=True)
    qc1_completed_at = models.DateTimeField(null=True, blank=True)
    first_qc1_result = models.CharField(
        max_length=10,
        choices=FirstQc1Result.choices,
        blank=True,
        default="",
        help_text="Kết quả quyết định QC1 đầu tiên (ghi 1 lần bất biến cho FPY CL01)",
    )
    first_qc1_decided_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Thời điểm chốt quyết định QC1 đầu tiên",
    )
    first_qc1_fpy_snapshot = models.JSONField(
        null=True,
        blank=True,
        help_text="Bản chụp bất biến vòng 0 (tracks/shapes active frames & issues QC1) cho CL14 và FPY từng track_id",
    )
    delivered_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    if TYPE_CHECKING:
        id: int
        project_id: int
        dataset_id: int
        batch_id: int
        annotator_id: int | None
        qc1_reviewer_id: int | None
        submissions: RelatedManager[AnnotationSubmission]
        object_logs: RelatedManager[ObjectCountLog]
        cvat_issues: RelatedManager[CvatIssue]
        events: RelatedManager[ActivityLog]
        audit_samples: RelatedManager[AuditSample]
        review_errors: RelatedManager[ReviewError]

        def get_status_display(self) -> str: ...

    class Meta:
        ordering = ["deadline", "id"]
        indexes = [
            models.Index(fields=["project", "status"]),
            models.Index(fields=["project", "first_qc1_result"]),
        ]

    def __str__(self):
        return self.name

    @property
    def is_overdue(self):
        return bool(self.deadline and self.deadline < timezone.now() and self.status in OPEN_STATUSES)

    @property
    def stage(self):
        for stage, statuses in STAGE_STATUSES.items():
            if self.status in statuses:
                return stage
        return "done"

    def cvat_url(self):
        base = getattr(settings, "CVAT_PUBLIC_URL", "")
        if not (base and self.cvat_job_id and self.cvat_task_id):
            return None
        return f"{base.rstrip('/')}/tasks/{self.cvat_task_id}/jobs/{self.cvat_job_id}"


class AnnotationSubmission(models.Model):
    """Mỗi lần Anno nộp job (chuyển annotation → completed) một bản ghi — lần đầu và từng lần nộp lại sau rework.

    Dùng cho lịch sử nộp / số vòng; sản lượng KPI tính từ ObjectCountLog (cập nhật cả trong lúc làm).
    """

    class Source(models.TextChoices):
        CVAT = "cvat", "Đồng bộ từ CVAT"
        VANOHUB = "vanohub", "Nộp trên VanoHub"
        BACKFILL = "backfill", "Bổ sung từ dữ liệu cũ"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="submissions")
    annotator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="annotation_submissions",
    )
    round = models.PositiveSmallIntegerField(default=0, help_text="0 = nộp lần đầu; n = nộp lại sau lần trả về thứ n")
    submitted_at = models.DateTimeField(help_text="Giờ nộp thật (theo CVAT)")
    detected_at = models.DateTimeField(auto_now_add=True, help_text="Lúc VanoHub ghi nhận")
    object_count = models.PositiveIntegerField(default=0, help_text="Số object của job lúc nộp")
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.CVAT)

    if TYPE_CHECKING:
        id: int
        job_id: int
        annotator_id: int | None

    class Meta:
        ordering = ["job", "round"]
        constraints = [models.UniqueConstraint(fields=["job", "round"], name="unique_submission_per_round")]
        indexes = [models.Index(fields=["round", "submitted_at"])]

    def __str__(self):
        return f"{self.job} · lần {self.round + 1}"


class ObjectCountLog(models.Model):
    """Số object của job tại một thời điểm — ghi mỗi khi số object đổi: lúc Anno lưu trên CVAT (đang làm),
    lúc nộp, và mốc "baseline" khi QC trả job về (để phần QC sửa không tính cho Anno).

    Sản lượng KPI (CHỐT 2026-11-29): mỗi object chỉ tính một lần, vào ngày nó xuất hiện — mỗi bản ghi được
    tính phần CHÊNH so với bản ghi trước của cùng job (vẽ thêm 5 → +5, xoá 3 → −3), cho `annotator` của
    bản ghi đó. Bản ghi baseline (annotator = None) không tính cho ai.
    Cộng mọi bản ghi của một job = đúng số object hiện có trong job.
    """

    class Kind(models.TextChoices):
        WORK = "work", "Đang làm (Anno lưu trên CVAT)"
        SUBMIT = "submit", "Nộp"
        BASELINE = "baseline", "Mốc khi QC trả về"
        BACKFILL = "backfill", "Bổ sung từ dữ liệu cũ"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="object_logs")
    annotator = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="object_logs"
    )
    counted_at = models.DateTimeField(help_text="Thời điểm có số object này (giờ lưu trên CVAT)")
    object_count = models.PositiveIntegerField()
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.WORK)

    if TYPE_CHECKING:
        id: int
        job_id: int
        annotator_id: int | None

    class Meta:
        ordering = ["job", "counted_at", "id"]
        indexes = [models.Index(fields=["counted_at"]), models.Index(fields=["job", "counted_at"])]

    def __str__(self):
        return f"{self.job} · {self.object_count} object @ {self.counted_at:%d/%m %H:%M}"


class CvatIssue(models.Model):
    """Issue (ghi chú lỗi) trên CVAT job — đồng bộ về để đếm "Số lỗi sai" của Anno.

    ĐỀ XUẤT (chưa chốt): một issue do người có vai trò QC1 viết trên job = một lỗi của Anno đang giữ job lúc
    VanoHub thấy issue đó (lưu lại, đổi người giữ job sau này không chuyển lỗi sang người khác).
    Issue bị xoá trên CVAT thì cũng xoá ở đây.
    """

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="cvat_issues")
    cvat_issue_id = models.PositiveIntegerField(unique=True)
    frame = models.PositiveIntegerField(default=0)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cvat_issues_written",
        help_text="Người viết issue (đã liên kết CVAT)",
    )
    owner_cvat_id = models.PositiveIntegerField(null=True, blank=True)
    annotator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cvat_issues_received",
        help_text="Anno giữ job khi issue được ghi",
    )
    message = models.TextField(blank=True, help_text="Comment đầu tiên của issue")
    defect_code = models.CharField(
        max_length=32,
        blank=True,
        default="",
        help_text="Mã lỗi tách từ comment đầu (vd. EXI-MISS, CLS-WRG; rỗng nếu viết tay)",
    )
    primary_category = models.CharField(
        max_length=4,
        blank=True,
        default="",
        help_text="Nhóm lỗi chuẩn E1–E6 (hoặc rỗng nếu issue viết tay không theo mẫu)",
    )
    severity = models.CharField(
        max_length=10,
        default="minor",
        help_text="Mức độ lỗi (minor | major | critical; mặc định minor cho issue viết tay)",
    )
    frame_start = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Frame bắt đầu tách từ thẻ [FRAMES:a-b]",
    )
    frame_end = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Frame kết thúc tách từ thẻ [FRAMES:a-b]",
    )
    track_id = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Server ID của Track 3D giải mã từ trường position (loại trừ với shape_id)",
    )
    shape_id = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Server ID của Shape 3D giải mã từ trường position (loại trừ với track_id)",
    )
    resolved = models.BooleanField(default=False)
    cvat_resolved = models.BooleanField(default=False, help_text="Trạng thái resolved gốc trên CVAT (chỉ đọc)")
    first_comment_id = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="ID bình luận mở đầu khóa bất biến ở lần đồng bộ đầu tiên",
    )
    tampered = models.BooleanField(
        default=False,
        help_text="True khi bình luận mở đầu hoặc vị trí đối tượng 3D trên CVAT bị sửa/xóa trái với mốc gốc",
    )
    source_missing = models.BooleanField(
        default=False,
        help_text="True khi issue QC bị xóa khỏi CVAT trong lúc job đang ở bước Annotator",
    )
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cvat_issues_resolved",
        help_text="Người đánh dấu đã sửa / mở lại trên VanoHub (khi có, VanoHub giữ quyền trạng thái resolved)",
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    is_auto_qc = models.BooleanField(default=False, help_text="Do tool Auto QC (tài khoản bot) ghi — chỉ Anno thấy")
    created_at = models.DateTimeField()

    if TYPE_CHECKING:
        id: int
        job_id: int
        owner_id: int | None
        annotator_id: int | None
        resolved_by_id: int | None

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["annotator", "created_at"])]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(frame_start__isnull=True, frame_end__isnull=True)
                    | Q(
                        frame_start__isnull=False,
                        frame_end__isnull=False,
                        frame_start__lte=models.F("frame_end"),
                    )
                ),
                name="cvat_issue_frame_span_valid",
            ),
            models.CheckConstraint(
                condition=~(Q(track_id__isnull=False) & Q(shape_id__isnull=False)),
                name="cvat_issue_3d_target_exclusive",
            ),
            models.CheckConstraint(
                condition=Q(primary_category__in=["", "E1", "E2", "E3", "E4", "E5", "E6"]),
                name="cvat_issue_primary_category_valid",
            ),
            models.CheckConstraint(
                condition=Q(severity__in=["minor", "major", "critical"]),
                name="cvat_issue_severity_valid",
            ),
            models.CheckConstraint(
                condition=Q(first_comment_id__isnull=True) | Q(first_comment_id__gt=0),
                name="cvat_issue_first_comment_id_positive",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        if (self.frame_start is None) != (self.frame_end is None):
            raise ValidationError("frame_start và frame_end phải cùng có giá trị hoặc cùng để trống.")
        if self.frame_start is not None and self.frame_end is not None and self.frame_start > self.frame_end:
            raise ValidationError("frame_start không được lớn hơn frame_end.")
        if self.track_id is not None and self.shape_id is not None:
            raise ValidationError("Chỉ được gắn track_id hoặc shape_id, không gắn đồng thời cả hai.")
        if self.primary_category not in ("", "E1", "E2", "E3", "E4", "E5", "E6"):
            raise ValidationError("primary_category phải thuộc E1..E6 hoặc chuỗi rỗng.")
        if self.severity not in ("minor", "major", "critical"):
            raise ValidationError("severity phải thuộc minor, major hoặc critical.")
        if self.first_comment_id is not None and self.first_comment_id <= 0:
            raise ValidationError("first_comment_id phải là số nguyên dương.")

    def __str__(self):
        return f"Issue #{self.cvat_issue_id} · {self.job}"
