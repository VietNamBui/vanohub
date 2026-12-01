from typing import TYPE_CHECKING

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

if TYPE_CHECKING:
    # Chỉ cho type checker: pyright không chạy plugin mypy của django-stubs nên không tự thấy
    # pk ngầm định, cột <fk>_id và related manager ngược.
    from django.db.models.fields.related_descriptors import RelatedManager

    from accounts.models import RoleAssignment
    from jobs.models import Job
    from quality.models import Audit


class SamplingMethod(models.TextChoices):
    RANDOM = "random", "Random sampling"
    STRATIFIED = "stratified", "Stratified sampling"


class StratifyBy(models.TextChoices):
    ANNOTATOR = "annotator", "Theo annotator"
    QC1_REVIEWER = "qc1_reviewer", "Theo người QC1"
    DATASET = "dataset", "Theo dataset"


class Project(models.Model):
    """ĐƠN VỊ QUẢN LÝ CAO NHẤT — ứng với MỘT CVAT ORGANIZATION (hiển thị là "Organization").

    Ánh xạ (chốt 2026-11-25), tên model giữ nguyên để không phải đổi toàn bộ code:
        Project (model)  ↔ CVAT Organization   — vai trò, team, cấu hình QC theo đơn vị này
        Dataset (model)  ↔ CVAT Project        — bộ nhãn đặt ở đây
        Batch (model)    ↔ CVAT Task           — deadline, team phụ trách, bàn giao theo task
        Job              ↔ CVAT Job
    PM = thành viên Owner / Maintainer của CVAT organization (đã liên kết VanoHub).
    Project CVAT ngoài organization (Personal workspace) không đưa lên VanoHub.

    Các trường cấu hình (rework, sampling, ngưỡng) đặt thẳng trên Project vì mỗi dự án
    có đúng một bộ cấu hình — đơn giản hơn tách bảng riêng. Giá trị mặc định là ĐỀ XUẤT.
    """

    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # --- Liên kết CVAT organization --- (null = tạo tay / dữ liệu demo, không gắn CVAT)
    cvat_org_id = models.PositiveIntegerField(null=True, blank=True, unique=True)
    cvat_org_slug = models.CharField(max_length=60, blank=True)
    cvat_synced_at = models.DateTimeField(null=True, blank=True)
    data_type = models.CharField(max_length=60, blank=True, help_text="Loại dữ liệu, vd. Cuboid 3D")

    # --- Cấu hình Rework & Sampling (PM-10) ---
    max_rework_rounds = models.PositiveSmallIntegerField(default=3, help_text="Vượt số vòng này thì job bị Escalated.")
    sampling_method = models.CharField(max_length=20, choices=SamplingMethod.choices, default=SamplingMethod.RANDOM)
    # QC2 (chốt 2026-11-25): MỌI job qua QC1 đều được audit, kiểm ngẫu nhiên sampling_rate % số frame của job.
    # sampling_method / stratify_by không còn dùng (giữ cột để không mất lịch sử cấu hình cũ).
    sampling_rate = models.PositiveSmallIntegerField(
        default=20,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
        help_text="% số frame của mỗi job được QC2 kiểm.",
    )
    stratify_by = models.CharField(max_length=20, choices=StratifyBy.choices, default=StratifyBy.ANNOTATOR)

    # --- Ngưỡng chất lượng (PM-11). Công thức KPI chưa chốt → chỉ lưu ngưỡng. ---
    quality_cl_threshold = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    defect_rate_threshold = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    # KPI sản lượng mỗi người mỗi ngày (mặc định theo thiết kế: 400 object, 8 job QC1, 5 job QC2).
    kpi_annotation_target = models.PositiveIntegerField(default=400, help_text="Object / ngày")
    kpi_qc1_target = models.PositiveIntegerField(default=8, help_text="Job / ngày")
    kpi_qc2_target = models.PositiveIntegerField(default=5, help_text="Job / ngày")
    # ĐỀ XUẤT: "Quá tải" = đang giữ từ N job trở lên; job quá hạn quá N giờ thì tự khoá (nếu task bật).
    overload_job_threshold = models.PositiveSmallIntegerField(default=5)
    auto_lock_after_hours = models.PositiveSmallIntegerField(default=24)

    # --- KPI chất lượng & ngưỡng tự động (Cấu hình › KPI & Ngưỡng; giá trị mặc định theo thiết kế) ---
    kpi_fpy_target = models.PositiveSmallIntegerField(default=90, help_text="% job qua QC1 ngay lần đầu (tối thiểu)")
    kpi_qc1_return_max = models.PositiveSmallIntegerField(default=8, help_text="% job QC1 trả về (tối đa)")
    kpi_qc2_pass_min = models.PositiveSmallIntegerField(default=95, help_text="% job đạt audit QC2 (tối thiểu)")
    kpi_qc1_miss_max = models.PositiveSmallIntegerField(
        default=3, help_text="% lỗi QC2 bắt được mà QC1 cho qua (tối đa)"
    )
    audit_fail_error_rate = models.PositiveSmallIntegerField(default=5, help_text="Audit Không đạt khi tỉ lệ lỗi > %")
    rework_warn_per_week = models.PositiveSmallIntegerField(default=3, help_text="Cảnh báo khi bị trả về > N lần/tuần")
    # Bật / tắt từng loại thông báo cho PM: {"<sự kiện>": {"app": bool, "email": bool}} (Cấu hình › Chung).
    notification_prefs = models.JSONField(default=dict, blank=True)
    # Khoá các thông báo đã gửi email (lệnh send_alert_emails) — không gửi lặp.
    emailed_alert_keys = models.JSONField(default=list, blank=True)

    if TYPE_CHECKING:
        id: int
        created_by_id: int | None
        role_assignments: RelatedManager[RoleAssignment]
        datasets: RelatedManager[Dataset]
        batches: RelatedManager[Batch]
        jobs: RelatedManager[Job]
        audits: RelatedManager[Audit]

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name


class DataStatus(models.TextChoices):
    ACTIVE = "active", "Đang xử lý"
    LOCKED = "locked", "Đã khoá"
    DELIVERED = "delivered", "Đã bàn giao"


class Dataset(models.Model):
    """Ứng với MỘT CVAT PROJECT trong organization (hiển thị là "Project"). Tạo bằng đồng bộ từ CVAT."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="datasets")
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=DataStatus.choices, default=DataStatus.ACTIVE)
    cvat_project_id = models.PositiveIntegerField(null=True, blank=True, unique=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    deadline = models.DateTimeField(null=True, blank=True, help_text="Hạn bàn giao; hạn task không được muộn hơn")
    # % frame QC2 riêng cho project này (Cấu hình › Audit › Ghi đè theo Project). Trống = theo organization.
    sampling_rate_override = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(10), MaxValueValidator(100)]
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    if TYPE_CHECKING:
        id: int
        project_id: int
        created_by_id: int | None
        batches: RelatedManager[Batch]
        jobs: RelatedManager[Job]

    class Meta:
        # Không ràng buộc trùng tên: tên lấy từ CVAT, CVAT cho phép trùng.
        ordering = ["-created_at"]

    def __str__(self):
        return self.name


class Batch(models.Model):
    """Ứng với MỘT CVAT TASK (hiển thị là "Task"). Tạo bằng đồng bộ từ CVAT.

    Deadline, team phụ trách (mỗi team một task) và bàn giao tính theo task.
    `project` = organization (giữ để lọc / phân quyền nhanh), `dataset` = CVAT project chứa task.
    """

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="batches")
    dataset = models.ForeignKey(Dataset, on_delete=models.CASCADE, related_name="batches")
    cvat_task_id = models.PositiveIntegerField(null=True, blank=True, unique=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    name = models.CharField(max_length=200)
    status = models.CharField(max_length=20, choices=DataStatus.choices, default=DataStatus.ACTIVE)
    deadline = models.DateTimeField(null=True, blank=True)
    # Team phụ trách batch. Chỉ ghi nhận (chưa tự giao job cho thành viên team).
    team = models.ForeignKey("teams.Team", on_delete=models.SET_NULL, null=True, blank=True, related_name="batches")
    assigned_at = models.DateTimeField(null=True, blank=True, help_text="Ngày giao task cho team")
    priority = models.CharField(
        max_length=10, default="normal", choices=[("low", "Thấp"), ("normal", "Thường"), ("high", "Cao")]
    )
    auto_lock_overdue = models.BooleanField(default=False, help_text="Tự khoá job quá hạn để giao lại")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    if TYPE_CHECKING:
        id: int
        project_id: int
        dataset_id: int
        team_id: int | None
        created_by_id: int | None
        jobs: RelatedManager[Job]
        audits: RelatedManager[Audit]

    class Meta:
        # Không ràng buộc trùng tên: tên lấy từ CVAT task.
        ordering = ["-created_at"]

    def __str__(self):
        return self.name


class Delivery(models.Model):
    """Một lần bàn giao một Batch cho khách hàng."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="deliveries")
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="deliveries")
    note = models.TextField(blank=True)
    client_feedback = models.TextField(blank=True)
    delivered_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    delivered_at = models.DateTimeField(auto_now_add=True)

    if TYPE_CHECKING:
        id: int
        project_id: int
        batch_id: int
        delivered_by_id: int | None

    class Meta:
        ordering = ["-delivered_at"]


class ActivityLog(models.Model):
    """Nhật ký mọi thao tác quan trọng trong dự án (PM-20). Cũng là "dòng thời gian" của Job."""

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

    if TYPE_CHECKING:
        id: int
        project_id: int
        actor_id: int | None
        job_id: int | None

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["project", "-created_at"])]

    @classmethod
    def record(cls, *, project, actor, action, target, before=None, after=None, note="", job=None):
        return cls.objects.create(
            project=project,
            actor=actor if actor and actor.is_authenticated else None,
            action=action,
            target_type=target.__class__.__name__.lower(),
            target_id=target.pk,
            target_label=str(target)[:255],
            job=job,
            before=before,
            after=after,
            note=note,
        )


class Announcement(models.Model):
    """Thông báo PM gửi trong dự án (PM-12). Gửi theo vai trò và/hoặc team."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="announcements")
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    target_roles = models.JSONField(default=list, blank=True, help_text="Rỗng = mọi vai trò")
    target_team = models.ForeignKey("teams.Team", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    if TYPE_CHECKING:
        id: int
        project_id: int
        sender_id: int | None
        target_team_id: int | None

    class Meta:
        ordering = ["-created_at"]


class Guideline(models.Model):
    """Hướng dẫn gán nhãn có phiên bản (PM-18). Mỗi lần lưu tạo một phiên bản mới."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="guidelines")
    version = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    content = models.TextField(help_text="Markdown")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    if TYPE_CHECKING:
        id: int
        project_id: int
        created_by_id: int | None

    class Meta:
        ordering = ["-version"]
        constraints = [models.UniqueConstraint(fields=["project", "version"], name="unique_guideline_version")]
