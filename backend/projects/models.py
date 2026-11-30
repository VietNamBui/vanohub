from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class SamplingMethod(models.TextChoices):
    RANDOM = "random", "Random sampling"
    STRATIFIED = "stratified", "Stratified sampling"


class StratifyBy(models.TextChoices):
    ANNOTATOR = "annotator", "Theo annotator"
    QC1_REVIEWER = "qc1_reviewer", "Theo người QC1"
    DATASET = "dataset", "Theo project"


class EscalationPolicy(models.TextChoices):
    BLOCK = "block", "Khoá job chờ PM xử lý"
    WARN_ONLY = "warn_only", "Chỉ cảnh báo (vẫn cho sửa)"


class Project(models.Model):
    """ĐƠN VỊ QUẢN LÝ CAO NHẤT — ứng với MỘT CVAT ORGANIZATION (hiển thị là "Organization").

    Ánh xạ (chốt 2026-11-25), tên model giữ nguyên để không phải đổi toàn bộ code:
        Project (model)  ↔ CVAT Organization   — vai trò, team, cấu hình QC theo đơn vị này
        Dataset (model)  ↔ CVAT Project        — bộ nhãn đặt ở đây
        Batch (model)    ↔ CVAT Task           — deadline, team phụ trách, xác nhận QC2 & bàn giao theo task
        Job              ↔ CVAT Job
    PM = thành viên Owner / Maintainer của CVAT organization (đã liên kết VanoHub).
    Project CVAT ngoài organization (Personal workspace) không đưa lên VanoHub.
    """

    if TYPE_CHECKING:
        id: int
        datasets: Any
        batches: Any
        jobs: Any
        teams: Any
        error_categories: Any
        job_issues: Any
        role_assignments: Any

    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    deadline = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # --- Liên kết CVAT organization --- (null = tạo tay / dữ liệu demo, không gắn CVAT)
    cvat_org_id = models.PositiveIntegerField(null=True, blank=True, unique=True)
    cvat_org_slug = models.CharField(max_length=60, blank=True)
    cvat_synced_at = models.DateTimeField(null=True, blank=True)
    data_type = models.CharField(max_length=60, blank=True, default="", help_text="Loại dữ liệu, vd. Cuboid 3D")

    # --- Cấu hình Rework & Sampling ---
    max_rework_rounds = models.PositiveSmallIntegerField(
        default=3, help_text="Vượt số vòng này thì job bị Escalated."
    )
    escalation_policy = models.CharField(
        max_length=20,
        choices=EscalationPolicy.choices,
        default=EscalationPolicy.BLOCK,
        help_text="Khoá cứng chờ PM gỡ hoặc chỉ cảnh báo vẫn cho sửa (PM cấu hình).",
    )
    annotator_wip_limit = models.PositiveSmallIntegerField(
        default=2,
        validators=[MinValueValidator(1), MaxValueValidator(50)],
        help_text="Số job tối đa mỗi annotator giữ cùng lúc.",
    )
    qc1_wip_limit = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(49)],
        help_text="Số job tối đa mỗi QC1 giữ cùng lúc (trống = 1/2 Annotator, luôn thấp hơn Annotator khi ≥ 2).",
    )
    auto_assign_on_sync = models.BooleanField(
        default=False,
        help_text="Tự động phân bổ thông minh cho job chưa có người giữ sau đồng bộ CVAT.",
    )
    auto_assign_on_submit = models.BooleanField(
        default=False,
        help_text="Tự động phân bổ người QC1 ngay khi Annotator nộp bài.",
    )
    sampling_method = models.CharField(
        max_length=20, choices=SamplingMethod.choices, default=SamplingMethod.RANDOM
    )
    # QC2 (chốt 2026-11-25): MỌI job vào QC2 được kiểm ngẫu nhiên sampling_rate % số frame của job.
    # sampling_method / stratify_by không còn dùng (giữ cột để không mất lịch sử cấu hình cũ).
    sampling_rate = models.PositiveSmallIntegerField(
        default=20,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
        help_text="% số frame của mỗi job được QC2 kiểm.",
    )
    stratify_by = models.CharField(max_length=20, choices=StratifyBy.choices, default=StratifyBy.ANNOTATOR)
    issue_gate_enabled = models.BooleanField(
        default=False,
        help_text="Bật cổng chặn Submit/QC1/QC2/Delivery theo JobIssue mở từ CVAT.",
    )

    # --- Ngưỡng chất lượng ---
    quality_cl_threshold = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    defect_rate_threshold = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    kpi_annotation_target = models.PositiveIntegerField(null=True, blank=True, help_text="Object / ngày")
    kpi_qc1_target = models.PositiveIntegerField(null=True, blank=True, help_text="Job / ngày")
    kpi_qc2_target = models.PositiveIntegerField(null=True, blank=True, help_text="Job / ngày")
    overload_job_threshold = models.PositiveSmallIntegerField(default=5)
    auto_lock_after_hours = models.PositiveSmallIntegerField(default=24)

    # --- KPI chất lượng & ngưỡng tự động (Cấu hình › KPI & Ngưỡng) ---
    kpi_fpy_target = models.PositiveSmallIntegerField(default=90, help_text="% job qua QC1 ngay lần đầu (tối thiểu)")
    kpi_qc1_return_max = models.PositiveSmallIntegerField(default=8, help_text="% job QC1 trả về (tối đa)")
    kpi_qc2_pass_min = models.PositiveSmallIntegerField(default=95, help_text="% job đạt audit QC2 (tối thiểu)")
    kpi_qc1_miss_max = models.PositiveSmallIntegerField(
        default=3, help_text="% lỗi QC2 bắt được mà QC1 cho qua (tối đa)"
    )
    audit_fail_error_rate = models.PositiveSmallIntegerField(
        default=5, help_text="Audit Không đạt khi tỉ lệ lỗi > %"
    )
    rework_warn_per_week = models.PositiveSmallIntegerField(
        default=3, help_text="Cảnh báo khi bị trả về > N lần/tuần"
    )
    notification_prefs = models.JSONField(default=dict, blank=True)
    emailed_alert_keys = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(max_rework_rounds__gte=1),
                name="project_max_rework_rounds_gte_1",
            ),
            models.CheckConstraint(
                condition=models.Q(annotator_wip_limit__gte=1, annotator_wip_limit__lte=50),
                name="project_wip_limit_1_to_50",
            ),
            models.CheckConstraint(
                condition=models.Q(sampling_rate__gte=1, sampling_rate__lte=100),
                name="project_sampling_rate_1_to_100",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(quality_cl_threshold__isnull=True)
                    | models.Q(quality_cl_threshold__gte=0, quality_cl_threshold__lte=100)
                ),
                name="project_quality_cl_threshold_0_to_100",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(defect_rate_threshold__isnull=True)
                    | models.Q(defect_rate_threshold__gte=0, defect_rate_threshold__lte=100)
                ),
                name="project_defect_rate_threshold_0_to_100",
            ),
            models.CheckConstraint(
                condition=models.Q(overload_job_threshold__gte=1),
                name="project_overload_job_threshold_gte_1",
            ),
            models.CheckConstraint(
                condition=models.Q(auto_lock_after_hours__gte=1),
                name="project_auto_lock_after_hours_gte_1",
            ),
            models.CheckConstraint(
                condition=models.Q(kpi_fpy_target__lte=100)
                & models.Q(kpi_qc1_return_max__lte=100)
                & models.Q(kpi_qc2_pass_min__lte=100)
                & models.Q(kpi_qc1_miss_max__lte=100)
                & models.Q(audit_fail_error_rate__lte=100),
                name="project_kpi_pct_bounds_0_to_100",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(qc1_wip_limit__isnull=True)
                    | (
                        models.Q(qc1_wip_limit__gte=1)
                        & (
                            models.Q(annotator_wip_limit__gte=2, qc1_wip_limit__lt=models.F("annotator_wip_limit"))
                            | models.Q(annotator_wip_limit=1, qc1_wip_limit=1)
                        )
                    )
                ),
                name="project_qc1_wip_limit_lt_annotator",
            ),
        ]

    @property
    def effective_qc1_wip_limit(self) -> int:
        ann_wip = max(1, int(self.annotator_wip_limit or 1))
        limit = max(1, int(self.qc1_wip_limit)) if self.qc1_wip_limit is not None else max(1, ann_wip // 2)
        if ann_wip >= 2 and limit >= ann_wip:
            return ann_wip - 1
        return limit

    def __str__(self):
        return self.name


class DataStatus(models.TextChoices):
    ACTIVE = "active", "Đang xử lý"
    LOCKED = "locked", "Đã khoá"
    DELIVERED = "delivered", "Đã bàn giao"


class Dataset(models.Model):
    """Ứng với MỘT CVAT PROJECT trong organization (hiển thị là "Project"). Tạo bằng đồng bộ từ CVAT."""

    if TYPE_CHECKING:
        id: int
        project_id: int
        batches: Any
        jobs: Any
        task_count: int
        job_count: int
        done_count: int
        delivered_count: int
        delivered_batch_count: int

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="datasets")
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=DataStatus.choices, default=DataStatus.ACTIVE)
    deadline = models.DateTimeField(null=True, blank=True)
    sampling_rate_override = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(10), MaxValueValidator(100)],
        help_text="% frame QC2 riêng cho project này; trống = theo organization.",
    )
    cvat_project_id = models.PositiveIntegerField(null=True, blank=True, unique=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # Không ràng buộc trùng tên: tên lấy từ CVAT, CVAT cho phép trùng.
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(cvat_project_id__isnull=True) | models.Q(cvat_project_id__gte=1),
                name="dataset_cvat_project_id_positive",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(sampling_rate_override__isnull=True)
                    | models.Q(sampling_rate_override__gte=10, sampling_rate_override__lte=100)
                ),
                name="dataset_sampling_rate_override_10_to_100",
            ),
        ]

    def __str__(self):
        return self.name


class Batch(models.Model):
    """Ứng với MỘT CVAT TASK (hiển thị là "Task"). Tạo bằng đồng bộ từ CVAT.

    Deadline, team phụ trách, xác nhận chuyển QC2 và bàn giao tính theo task.
    `project` = organization (giữ để lọc / phân quyền nhanh), `dataset` = CVAT project chứa task.
    """

    if TYPE_CHECKING:
        id: int
        project_id: int
        dataset_id: int
        team_id: int | None
        qc2_confirmed_by_id: int | None
        jobs: Any
        audits: Any
        deliveries: Any
        job_count: int
        done_count: int
        approved_count: int
        qc1_passed_count: int
        blocking_qc2_count: int
        pending_qc2_count: int
        escalated_count: int
        overdue_count: int
        in_progress_count: int
        pending_qc2_samples: int
        locked_jobs: int

    class Priority(models.TextChoices):
        LOW = "low", "Thấp"
        NORMAL = "normal", "Thường"
        HIGH = "high", "Cao"

    class SyncStatus(models.TextChoices):
        IDLE = "", "Chưa đồng bộ"
        OK = "ok", "Thành công"
        ERROR = "error", "Lỗi"

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="batches")
    dataset = models.ForeignKey(Dataset, on_delete=models.CASCADE, related_name="batches")
    cvat_task_id = models.PositiveIntegerField(null=True, blank=True, unique=True)
    source_missing = models.BooleanField(
        default=False, help_text="True nếu CVAT task không còn tồn tại ở lần đồng bộ gần nhất"
    )
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_sync_status = models.CharField(
        max_length=16, choices=SyncStatus.choices, blank=True, default=SyncStatus.IDLE
    )
    last_sync_error = models.TextField(blank=True, default="")
    name = models.CharField(max_length=200)
    status = models.CharField(max_length=20, choices=DataStatus.choices, default=DataStatus.ACTIVE)
    deadline = models.DateTimeField(null=True, blank=True)
    team = models.ForeignKey("teams.Team", on_delete=models.SET_NULL, null=True, blank=True, related_name="batches")
    assigned_at = models.DateTimeField(null=True, blank=True, help_text="Ngày giao task cho team")
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.NORMAL)
    auto_lock_overdue = models.BooleanField(default=False, help_text="Tự khoá job quá hạn để giao lại")
    qc2_confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    qc2_confirmed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # Không ràng buộc trùng tên: tên lấy từ CVAT task.
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(cvat_task_id__isnull=True) | models.Q(cvat_task_id__gte=1),
                name="batch_cvat_task_id_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(priority__in=["low", "normal", "high"]),
                name="batch_valid_priority",
            ),
        ]

    def clean(self):
        super().clean()
        if self.dataset_id and self.project_id and self.dataset.project_id != self.project_id:
            raise ValidationError({"dataset": "Project không thuộc cùng organization với Task."})

    def __str__(self):
        return self.name


class Delivery(models.Model):
    """Một lần bàn giao một Task (Batch) cho khách hàng."""

    if TYPE_CHECKING:
        id: int
        project_id: int
        batch_id: int
        delivered_by_id: int | None
        reopened_by_id: int | None

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="deliveries")
    batch = models.ForeignKey(Batch, on_delete=models.RESTRICT, related_name="deliveries")
    recipient = models.CharField(max_length=200, blank=True, default="", help_text="Người nhận / khách hàng")
    output_path = models.CharField(max_length=500, blank=True, default="", help_text="Đường dẫn đầu ra / link bàn giao")
    note = models.TextField(blank=True)
    client_feedback = models.TextField(blank=True)
    delivered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    delivered_at = models.DateTimeField(auto_now_add=True)
    reopened_at = models.DateTimeField(null=True, blank=True)
    reopened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    reopen_reason = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-delivered_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["batch"],
                condition=models.Q(reopened_at__isnull=True),
                name="unique_active_delivery_per_batch",
            ),
        ]

    def clean(self):
        super().clean()
        if self.batch_id and self.project_id and self.batch.project_id != self.project_id:
            raise ValidationError({"batch": "Task không thuộc cùng organization với bản ghi bàn giao."})

    def __str__(self):
        return f"Delivery #{self.pk} · {self.batch}"


class ActivityAction(models.TextChoices):
    """Danh mục hành động chuẩn được phép ghi vào ActivityLog (đồng bộ 1:1 với frontend)."""

    PROJECT_CREATE = "project.create", "Tạo organization"
    PROJECT_UPDATE = "project.update", "Cập nhật organization"
    PROJECT_SETTINGS = "project.settings", "Đổi cấu hình organization"
    PROJECT_ASSIGN_PM = "project.assign_pm", "Gán PM từ CVAT"

    MEMBER_CREATE = "member.create", "Tạo tài khoản thành viên"
    MEMBER_ADD_ROLE = "member.add_role", "Gán thêm vai trò"
    MEMBER_REMOVE_ROLE = "member.remove_role", "Gỡ vai trò"
    MEMBER_VIEW_PASSWORD = "member.view_password", "Xem mật khẩu tạm"
    MEMBER_RESET_PASSWORD = "member.reset_password", "Cấp lại mật khẩu tạm"
    MEMBER_OFFBOARD = "member.offboard", "Gỡ thành viên khỏi organization"

    TEAM_CREATE = "team.create", "Tạo team"
    TEAM_UPDATE = "team.update", "Sửa team"
    TEAM_DELETE = "team.delete", "Xoá team"
    TEAM_ADD_MEMBER = "team.add_member", "Thêm thành viên vào team"
    TEAM_REMOVE_MEMBER = "team.remove_member", "Gỡ thành viên khỏi team"
    TEAM_SET_CAPACITY = "team.set_capacity", "Đổi định mức team"
    TEAM_TRANSFER = "team.transfer", "Điều chuyển team"

    DATASET_UPDATE = "dataset.update", "Cập nhật project"
    DATASET_LOCK = "dataset.lock", "Khoá project"
    DATASET_UNLOCK = "dataset.unlock", "Mở khoá project"

    BATCH_ASSIGN_TEAM = "batch.assign_team", "Phân team phụ trách task"
    BATCH_DEADLINE = "batch.deadline", "Đổi deadline task"
    BATCH_LOCK = "batch.lock", "Khoá task"
    BATCH_UNLOCK = "batch.unlock", "Mở khoá task"
    BATCH_CONFIRM_QC2 = "batch.confirm_qc2", "Xác nhận chuyển QC2"
    BATCH_DELIVER = "batch.deliver", "Bàn giao task"

    DELIVERY_UPDATE = "delivery.update", "Cập nhật bàn giao"
    DELIVERY_REOPEN = "delivery.reopen", "Mở lại bàn giao"

    JOB_IMPORT = "job.import", "Nhập job từ CVAT"
    JOB_STATUS = "job.status", "Đổi trạng thái job"
    JOB_ASSIGN = "job.assign", "Giao / giao lại job"
    JOB_DEADLINE = "job.deadline", "Đổi deadline job"
    JOB_LOCK = "job.lock", "Khoá job"
    JOB_UNLOCK = "job.unlock", "Mở khoá job"
    JOB_RESOLVE_ESCALATION = "job.resolve_escalation", "Xử lý escalation"
    JOB_MOVE_BATCH = "job.move_batch", "Chuyển task cho job"

    QC1_START = "qc1.start", "Bắt đầu kiểm tra QC1"
    QC1_PASS = "qc1.pass", "QC1 Pass"
    QC1_REJECT = "qc1.reject", "QC1 Reject"

    QC2_PASS = "qc2.pass", "QC2 Pass"
    QC2_REJECT = "qc2.reject", "QC2 Reject"
    QC2_ASSIGN_AUDITOR = "qc2.assign_auditor", "Phân auditor QC2"

    ERROR_CATEGORY_CREATE = "error_category.create", "Thêm danh mục lỗi"
    ERROR_CATEGORY_UPDATE = "error_category.update", "Sửa danh mục lỗi"

    ISSUE_ADDRESS = "issue.address", "Đánh dấu đã sửa issue CVAT"
    ISSUE_DISPUTE = "issue.dispute", "Phản hồi issue CVAT"
    ISSUE_RESOLVE = "issue.resolve", "Xác nhận đã xử lý issue CVAT"
    ISSUE_REOPEN = "issue.reopen", "Mở lại issue CVAT"
    ISSUE_RULING = "issue.ruling", "Phán quyết PM cho issue CVAT"
    ISSUE_REAUTHORIZE = "issue.reauthorize", "PM thẩm định lại thẩm quyền issue CVAT"

    GUIDELINE_PUBLISH = "guideline.publish", "Xuất bản guideline"
    ANNOUNCEMENT_SEND = "announcement.send", "Gửi thông báo"

    ANNOTATOR_DISPUTE = "annotator.dispute", "Phản hồi lỗi QC"
    ANNOTATOR_DATA_ISSUE = "annotator.data_issue", "Báo vấn đề dữ liệu"
    ANNOTATOR_REQUEST_RESOLVE = "annotator.request_resolve", "Xử lý yêu cầu Annotator"

    CVAT_LINK = "cvat.link", "Liên kết tài khoản CVAT"
    CVAT_UNLINK = "cvat.unlink", "Huỷ liên kết CVAT"
    CVAT_ASSIGNEE_PUSH = "cvat.assignee_push", "Đẩy người giữ job sang CVAT"
    CVAT_ORG_INVITE = "cvat.org_invite", "Mời vào CVAT organization"
    CVAT_OUTBOX_RETRY = "cvat.outbox_retry", "Thử lại hàng đợi assignee CVAT"


VALID_ACTIVITY_ACTIONS: frozenset[str] = frozenset(ActivityAction.values)


class ActivityLog(models.Model):
    """Nhật ký mọi thao tác quan trọng trong organization. Cũng là "dòng thời gian" của Job."""

    if TYPE_CHECKING:
        id: int
        project_id: int
        actor_id: int | None
        job_id: int | None

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="activity_logs")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    action = models.CharField(max_length=60)  # vd. "job.assign", "batch.lock"
    target_type = models.CharField(max_length=40)
    target_id = models.PositiveIntegerField(null=True)
    target_label = models.CharField(max_length=255, blank=True)
    job = models.ForeignKey("jobs.Job", on_delete=models.CASCADE, null=True, blank=True, related_name="events")
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["project", "-created_at"]),
            models.Index(fields=["project", "action", "created_at"]),
            models.Index(fields=["job", "action"]),
        ]

    def __str__(self):
        return f"{self.action} · {self.target_label}"

    @classmethod
    def record(cls, *, project, actor, action, target, before=None, after=None, note="", job=None):
        action_value = str(action)
        if action_value not in VALID_ACTIVITY_ACTIONS:
            raise ValueError(f"Unregistered ActivityLog action: {action!r}")
        return cls.objects.create(
            project=project,
            actor=actor if actor and actor.is_authenticated else None,
            action=action_value,
            target_type=target.__class__.__name__.lower(),
            target_id=target.pk,
            target_label=str(target)[:255],
            job=job,
            before=before,
            after=after,
            note=note,
        )


class Announcement(models.Model):
    """Thông báo PM gửi trong organization. Gửi theo vai trò và/hoặc team."""

    if TYPE_CHECKING:
        id: int
        project_id: int
        sender_id: int | None
        target_team_id: int | None

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="announcements")
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    target_roles = models.JSONField(default=list, blank=True, help_text="Rỗng = mọi vai trò")
    target_team = models.ForeignKey("teams.Team", on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Announcement #{self.pk} · {self.project}"


class AnnouncementRead(models.Model):
    """Đánh dấu đã đọc thông báo chung (Announcement) theo từng người dùng."""

    if TYPE_CHECKING:
        id: int
        announcement_id: int
        user_id: int

    announcement = models.ForeignKey(Announcement, on_delete=models.CASCADE, related_name="reads")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="announcement_reads")
    read_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["announcement", "user"], name="unique_announcement_read"),
        ]

    def __str__(self):
        return f"{self.user} read Announcement #{self.announcement_id}"


class Guideline(models.Model):
    """Hướng dẫn gán nhãn có phiên bản. Mỗi lần lưu tạo một phiên bản mới."""

    if TYPE_CHECKING:
        id: int
        project_id: int
        created_by_id: int | None

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="guidelines")
    version = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    content = models.TextField(help_text="Markdown")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(fields=["project", "version"], name="unique_guideline_version"),
            models.CheckConstraint(condition=models.Q(version__gte=1), name="guideline_version_gte_1"),
        ]

    def __str__(self):
        return f"v{self.version} · {self.title}"


class UserNotification(models.Model):
    """Thông báo cá nhân theo sự kiện hệ thống: giao việc, trả sửa, cần duyệt, escalated, hạn, phản hồi."""

    if TYPE_CHECKING:
        id: int
        recipient_id: int
        project_id: int
        batch_id: int | None
        job_id: int | None

    class Category(models.TextChoices):
        ASSIGNED = "assigned", "Được giao việc"
        REWORK = "rework", "Trả sửa (Rework)"
        REVIEW_NEEDED = "review_needed", "Cần duyệt"
        ESCALATED = "escalated", "Escalated (vượt giới hạn)"
        DEADLINE = "deadline", "Sắp / quá hạn"
        DISPUTE = "dispute", "Phản hồi lỗi / Yêu cầu"
        QC_PASS = "qc_pass", "Đạt QC1"
        ANNOUNCEMENT = "announcement", "Thông báo"

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications"
    )
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="notifications")
    batch = models.ForeignKey("projects.Batch", on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    job = models.ForeignKey("jobs.Job", on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.ANNOUNCEMENT)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    action_url = models.CharField(max_length=255, blank=True, default="")
    is_read = models.BooleanField(default=False)
    is_pinned_pending = models.BooleanField(default=False, help_text="Treo tới khi xử lý xong")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["recipient", "project", "is_read"]),
            models.Index(fields=["recipient", "project", "is_pinned_pending", "-created_at"]),
        ]

    def __str__(self):
        return f"{self.recipient} · {self.title}"
