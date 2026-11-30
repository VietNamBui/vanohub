from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from accounts.datetime_utils import app_timezone


class FirstQc1Result(models.TextChoices):
    NONE = "", "Chưa kiểm"
    PASS = "pass", "Đạt lần đầu"
    REJECT = "reject", "Trượt lần đầu"


def user_work_date(user: Any = None, at: Any = None) -> date:
    """Ngày làm việc theo múi giờ nghiệp vụ Việt Nam (settings.APP_TIME_ZONE)."""
    return timezone.localtime(at or timezone.now(), app_timezone()).date()


class JobStatus(models.TextChoices):
    """Trạng thái vòng đời của Job (luồng Hybrid: QC1 Pass → PM xác nhận Task sang QC2 20% frame)."""

    PENDING_ANNOTATION = "pending_annotation", "Chờ annotate"
    ANNOTATING = "annotating", "Đang annotate"
    PENDING_QC1 = "pending_qc1", "Chờ QC1"
    QC1_REVIEWING = "qc1_reviewing", "Đang QC1"
    QC1_PASSED = "qc1_passed", "Đạt QC1"
    REWORK = "rework", "Rework"
    PENDING_QC2 = "pending_qc2", "Chờ QC2"
    APPROVED = "approved", "Đã duyệt"
    DELIVERED = "delivered", "Đã bàn giao"


class ReworkScope(models.TextChoices):
    PARTIAL = "partial", "Sửa một phần"
    FULL = "full", "Sửa toàn job"


# Nhóm trạng thái theo stage, dùng cho tab lọc và Data Queue.
STAGE_STATUSES: dict[str, list[str]] = {
    "annotation": [JobStatus.PENDING_ANNOTATION, JobStatus.ANNOTATING, JobStatus.REWORK],
    "qc1": [JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING, JobStatus.QC1_PASSED],
    "qc2": [JobStatus.PENDING_QC2],
    "done": [JobStatus.APPROVED, JobStatus.DELIVERED],
}
OPEN_STATUSES: list[str] = STAGE_STATUSES["annotation"] + STAGE_STATUSES["qc1"] + STAGE_STATUSES["qc2"]
ACTIVE_ANNOTATOR_STATUSES: list[str] = [JobStatus.PENDING_ANNOTATION, JobStatus.ANNOTATING, JobStatus.REWORK]
SUBMITTED_OR_DONE_STATUSES: list[str] = [
    JobStatus.PENDING_QC1,
    JobStatus.QC1_REVIEWING,
    JobStatus.QC1_PASSED,
    JobStatus.PENDING_QC2,
    JobStatus.APPROVED,
    JobStatus.DELIVERED,
]


class Job(models.Model):
    if TYPE_CHECKING:
        id: int
        project_id: int
        dataset_id: int
        batch_id: int
        annotator_id: int | None
        qc1_reviewer_id: int | None
        events: Any
        review_errors: Any
        issues: Any
        audit_samples: Any
        annotator_requests: Any
        daily_outputs: Any
        submissions: Any
        object_logs: Any
        _issue_sync_warning: bool
        _object_count_sync_warning: bool

        def get_status_display(self) -> str: ...
        def get_rework_scope_display(self) -> str: ...
        def get_first_qc1_result_display(self) -> str: ...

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
    total_rework_rounds = models.PositiveSmallIntegerField(
        default=0, help_text="Tổng số vòng rework bất biến (không đặt lại khi gỡ escalation)"
    )
    first_qc1_result = models.CharField(
        max_length=10, choices=FirstQc1Result.choices, blank=True, default=""
    )
    rework_scope = models.CharField(max_length=16, choices=ReworkScope.choices, default=ReworkScope.PARTIAL)
    is_escalated = models.BooleanField(default=False)
    is_locked = models.BooleanField(default=False)

    frame_count = models.PositiveIntegerField(default=0)
    object_count = models.PositiveIntegerField(default=0, help_text="Số object/cuboid (đồng bộ từ CVAT)")
    last_counted_objects = models.PositiveIntegerField(
        default=0, help_text="Mốc object_count đã ghi vào sổ sản lượng ngày (tránh cộng đúp)"
    )
    round_credited_objects = models.PositiveIntegerField(
        default=0, help_text="Sản lượng đã ghi nhận trong vòng làm/rework hiện tại"
    )
    target_object_count = models.PositiveIntegerField(
        default=0, help_text="Tổng object-frame mục tiêu của job"
    )

    started_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)

    # --- Liên kết CVAT (CVAT là nguồn dữ liệu annotation; trạng thái do VanoHub quản lý) ---
    cvat_job_id = models.PositiveIntegerField(null=True, blank=True, unique=True)
    cvat_task_id = models.PositiveIntegerField(null=True, blank=True)
    # Frame đầu/cuối và cấu hình lọc frame của job trong task (CVAT đánh số frame theo task) — để chỉ đúng frame cần QC2 kiểm.
    cvat_start_frame = models.PositiveIntegerField(default=0)
    cvat_stop_frame = models.PositiveIntegerField(null=True, blank=True)
    cvat_frame_step = models.PositiveIntegerField(default=1)
    cvat_deleted_frames = models.JSONField(default=list, blank=True)
    cvat_included_frames = models.JSONField(null=True, blank=True)
    cvat_stage = models.CharField(max_length=30, blank=True)
    cvat_state = models.CharField(max_length=30, blank=True)
    source_missing = models.BooleanField(
        default=False, help_text="True nếu CVAT job không còn tồn tại ở lần đồng bộ gần nhất"
    )
    count_sync_pending = models.BooleanField(
        default=False,
        help_text="True nếu đếm cuboid từ CVAT lúc nộp bài bị lỗi và cần đồng bộ bù ở lần sync tiếp theo",
    )
    # Assignee hiện tại bên CVAT (ID user CVAT) — để biết đã đồng bộ người giữ job sang CVAT chưa.
    cvat_assignee_id = models.PositiveIntegerField(null=True, blank=True)
    cvat_assignee_updated_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Mốc assignee_updated_date từ CVAT để đồng bộ an toàn không ghi đè chéo.",
    )

    # --- Mốc thời gian phục vụ Dashboard / Lịch sử / Sản lượng ---
    assigned_at = models.DateTimeField(null=True, blank=True)
    status_changed_at = models.DateTimeField(null=True, blank=True)
    annotation_completed_at = models.DateTimeField(null=True, blank=True)
    cvat_updated_at = models.DateTimeField(null=True, blank=True)
    qc1_completed_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["deadline", "id"]
        indexes = [
            models.Index(fields=["project", "status"]),
            models.Index(fields=["project", "annotator", "status"]),
            models.Index(fields=["project", "qc1_reviewer", "status"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(cvat_job_id__isnull=True) | models.Q(cvat_job_id__gte=1),
                name="job_cvat_job_id_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(cvat_task_id__isnull=True) | models.Q(cvat_task_id__gte=1),
                name="job_cvat_task_id_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(cvat_frame_step__gte=1),
                name="job_cvat_frame_step_positive",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(annotator__isnull=True)
                    | models.Q(qc1_reviewer__isnull=True)
                    | ~models.Q(annotator=models.F("qc1_reviewer"))
                ),
                name="job_four_eyes_annotator_neq_qc1",
            ),
        ]

    def clean(self):
        super().clean()
        if self.dataset_id and self.project_id and self.dataset.project_id != self.project_id:
            raise ValidationError({"dataset": "Project không thuộc cùng organization với Job."})
        if self.batch_id and self.project_id and self.batch.project_id != self.project_id:
            raise ValidationError({"batch": "Task không thuộc cùng organization với Job."})
        if self.batch_id and self.dataset_id and self.batch.dataset_id != self.dataset_id:
            raise ValidationError({"batch": "Task không thuộc cùng project với Job."})

    def __str__(self):
        return self.name

    @property
    def is_overdue(self):
        return bool(self.deadline and self.deadline < timezone.now() and self.status in OPEN_STATUSES)

    @property
    def due_state(self):
        if not self.deadline or self.status not in OPEN_STATUSES:
            return "none"
        now = timezone.now()
        if self.deadline < now:
            return "overdue"
        if self.deadline <= now + timedelta(hours=24):
            return "soon"
        return "normal"

    @property
    def hours_remaining(self):
        if not self.deadline or self.status not in OPEN_STATUSES:
            return None
        delta = (self.deadline - timezone.now()).total_seconds() / 3600
        return round(delta, 1)

    @property
    def overdue_hours(self):
        """Chưa xong thì max(0, hiện tại - hạn); đã xong thì max(0, hoàn tất - hạn)."""
        if not self.deadline:
            return 0.0
        ref = timezone.now() if self.status in OPEN_STATUSES else (self.submitted_at or self.updated_at or timezone.now())
        delta = (ref - self.deadline).total_seconds() / 3600
        return round(max(0.0, delta), 1)

    @property
    def is_on_time(self):
        """Hoàn tất/nộp <= deadline."""
        if not self.deadline or self.status not in SUBMITTED_OR_DONE_STATUSES:
            return None
        ref = self.submitted_at or self.updated_at
        return bool(ref is not None and ref <= self.deadline)

    @property
    def progress_percent(self):
        if self.status in SUBMITTED_OR_DONE_STATUSES:
            return 100
        if self.target_object_count > 0:
            return min(100, round(self.object_count * 100 / self.target_object_count))
        return 0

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
        url = f"{base.rstrip('/')}/tasks/{self.cvat_task_id}/jobs/{self.cvat_job_id}"
        slug = self.project.cvat_org_slug if self.project_id else ""
        return f"{url}?org={slug}" if slug else url


class AnnotatorRequest(models.Model):
    """Yêu cầu của Annotator: phản hồi lỗi QC hoặc báo dữ liệu bị chặn."""

    class RequestType(models.TextChoices):
        ERROR_DISPUTE = "error_dispute", "Phản hồi lỗi"
        DATA_ISSUE = "data_issue", "Dữ liệu bị chặn"

    class Status(models.TextChoices):
        PENDING_PM = "pending_pm", "Đang chờ PM"
        RESOLVED = "resolved", "Đã giải quyết"
        REJECTED = "rejected", "Từ chối"

    project = models.ForeignKey("projects.Project", on_delete=models.CASCADE, related_name="annotator_requests")
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="annotator_requests")
    review_error = models.ForeignKey(
        "quality.ReviewError", on_delete=models.SET_NULL, null=True, blank=True, related_name="disputes"
    )
    job_issue = models.ForeignKey(
        "quality.JobIssue", on_delete=models.SET_NULL, null=True, blank=True, related_name="disputes"
    )
    request_type = models.CharField(max_length=20, choices=RequestType.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING_PM)
    title = models.CharField(max_length=255)
    reason = models.TextField()
    progress_note = models.TextField(blank=True, default="")
    resolution_note = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="annotator_requests"
    )
    handler = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="handled_requests"
    )
    handler_role = models.CharField(max_length=16, blank=True, default="PM")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["project", "created_by", "status"])]

    if TYPE_CHECKING:
        id: int
        project_id: int
        job_id: int
        review_error_id: int | None
        job_issue_id: int | None
        created_by_id: int
        handler_id: int | None

        def get_request_type_display(self) -> str: ...
        def get_status_display(self) -> str: ...

    def clean(self) -> None:
        super().clean()
        if self.job_id and self.project_id and self.job.project_id != self.project_id:
            raise ValidationError({"job": "Job không thuộc cùng organization với yêu cầu."})
        if self.job_issue_id and self.job_id and self.job_issue is not None and self.job_issue.job_id != self.job_id:
            raise ValidationError({"job_issue": "JobIssue không thuộc cùng Job với yêu cầu."})
        if self.review_error_id and self.job_id and self.review_error is not None and self.review_error.job_id != self.job_id:
            raise ValidationError({"review_error": "ReviewError không thuộc cùng Job với yêu cầu."})

    def __str__(self):
        return f"{self.get_request_type_display()} · {self.job.name}"


class DailyOutputRecord(models.Model):
    """Sổ sản lượng theo ngày của Annotator.

    Ghi nhận số cuboid 3D / object 2D làm được theo đúng ngày thực hiện — tính cả khi chưa QC
    (qua đồng bộ CVAT) và giữ nguyên sau khi QC (không cộng đúp, không trừ ngược ngày cũ,
    không tính cơ chế cover hộ).
    """

    class Source(models.TextChoices):
        SUBMIT = "submit", "Nộp bài"
        CVAT_SYNC = "cvat_sync", "Đồng bộ CVAT"

    if TYPE_CHECKING:
        id: int
        project_id: int
        job_id: int
        user_id: int | None

    project = models.ForeignKey("projects.Project", on_delete=models.CASCADE, related_name="daily_outputs")
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="daily_outputs")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="daily_outputs"
    )
    work_date = models.DateField(help_text="Ngày làm việc theo múi giờ nghiệp vụ Việt Nam")
    is_rework = models.BooleanField(default=False)
    rework_round = models.PositiveSmallIntegerField(default=0)
    object_count = models.PositiveIntegerField(help_text="Số cuboid/object-frame làm thêm trong lần ghi nhận")
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.SUBMIT)
    recorded_at = models.DateTimeField(null=True, blank=True, help_text="Thời điểm phát sinh sản lượng")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-work_date", "-created_at", "-id"]
        indexes = [
            models.Index(fields=["project", "user", "work_date"]),
            models.Index(fields=["project", "work_date"]),
            models.Index(fields=["project", "recorded_at"]),
            models.Index(fields=["project", "user", "recorded_at"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(object_count__gte=1),
                name="daily_output_object_count_gte_1",
            ),
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        if self.recorded_at is None:
            self.recorded_at = _resolve_recorded_at(self.work_date)
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.job_id and self.project_id and self.job.project_id != self.project_id:
            raise ValidationError({"job": "Job không thuộc cùng organization với DailyOutputRecord."})

    def __str__(self):
        kind = "rework" if self.is_rework else "first_pass"
        return f"{self.work_date} · {self.user_id} · +{self.object_count} ({kind})"


def _resolve_recorded_at(work_date: date | None, at: Any = None) -> datetime:
    tz = app_timezone()
    if isinstance(at, datetime):
        return timezone.make_aware(at, tz) if timezone.is_naive(at) else at
    if isinstance(at, date):
        return timezone.make_aware(datetime.combine(at, time(0, 0, 1)), tz)
    now = timezone.now()
    today = timezone.localtime(now, tz).date()
    if work_date is None or work_date == today:
        return now
    return timezone.make_aware(datetime.combine(work_date, time(0, 0, 1)), tz)


def record_daily_output(
    *,
    job: Job,
    user: Any,
    object_count: int,
    is_rework: bool,
    rework_round: int,
    source: str,
    at: Any = None,
) -> DailyOutputRecord | None:
    if user is None or object_count <= 0:
        return None
    work_date = user_work_date(user, at=at)
    return DailyOutputRecord.objects.create(
        project_id=job.project_id,
        job=job,
        user=user,
        work_date=work_date,
        is_rework=is_rework,
        rework_round=rework_round,
        object_count=object_count,
        source=source,
        recorded_at=_resolve_recorded_at(work_date, at=at),
    )


class AnnotationSubmission(models.Model):
    """Mỗi lần Anno nộp job (lần đầu và từng lần nộp lại sau rework)."""

    class Source(models.TextChoices):
        CVAT = "cvat", "Đồng bộ từ CVAT"
        VANOHUB = "vanohub", "Nộp trên VanoHub"
        BACKFILL = "backfill", "Bổ sung từ dữ liệu cũ"

    if TYPE_CHECKING:
        id: int
        job_id: int
        annotator_id: int | None

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="submissions")
    annotator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="annotation_submissions",
    )
    round = models.PositiveSmallIntegerField(default=0, help_text="0 = nộp lần đầu; n = nộp lại sau lần trả về thứ n")
    submitted_at = models.DateTimeField(help_text="Giờ nộp thật")
    detected_at = models.DateTimeField(auto_now_add=True, help_text="Lúc VanoHub ghi nhận")
    object_count = models.PositiveIntegerField(default=0, help_text="Số object của job lúc nộp")
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.CVAT)

    class Meta:
        ordering = ["job", "round"]
        constraints = [
            models.UniqueConstraint(fields=["job", "round"], name="unique_submission_per_round"),
        ]
        indexes = [
            models.Index(fields=["round", "submitted_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.job} · lần {self.round + 1}"


class ObjectCountLog(models.Model):
    """Số object của job theo thời điểm lưu trên CVAT / nộp / mốc baseline khi QC trả về."""

    class Kind(models.TextChoices):
        WORK = "work", "Đang làm (Anno lưu trên CVAT)"
        SUBMIT = "submit", "Nộp"
        BASELINE = "baseline", "Mốc không tính sản lượng (QC trả về / khởi tạo)"
        BACKFILL = "backfill", "Bổ sung từ dữ liệu cũ"

    if TYPE_CHECKING:
        id: int
        job_id: int
        annotator_id: int | None

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="object_logs")
    annotator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="object_logs",
    )
    counted_at = models.DateTimeField(help_text="Thời điểm có số object này")
    object_count = models.PositiveIntegerField()
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.WORK)

    class Meta:
        ordering = ["job", "counted_at", "id"]
        indexes = [
            models.Index(fields=["counted_at"]),
            models.Index(fields=["job", "counted_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.job} · {self.object_count} object @ {self.counted_at:%d/%m %H:%M}"
