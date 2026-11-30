from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal
from typing import Any, cast

from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers

from accounts.datetime_utils import PG_INT32_MAX, RFC3339DateTimeField, app_timezone
from accounts.models import Role, RoleAssignment, User, expand_roles
from accounts.permissions import expand_capability_aliases, get_project_capabilities
from accounts.serializers import ModelMetaBase, UserBriefSerializer
from jobs.models import ReworkScope
from teams.models import Team

from .models import (
    ActivityLog,
    Announcement,
    Batch,
    Dataset,
    DataStatus,
    Delivery,
    EscalationPolicy,
    Guideline,
    Project,
    UserNotification,
)

GRANTABLE_ROLE_CHOICES = [
    (Role.QC2, Role.QC2.label),
    (Role.QC1, Role.QC1.label),
    (Role.ANNOTATOR, Role.ANNOTATOR.label),
]


class ProjectScopedSerializer(serializers.ModelSerializer):
    """Serializer biết organization hiện tại (view truyền vào context["project"])."""

    @property
    def project(self):
        return self.context["project"]


def _my_roles(project):
    # `my_assignments` được nạp sẵn bằng Prefetch trong ProjectViewSet._base_queryset.
    return sorted(expand_roles(a.role for a in project.my_assignments))


def _compute_due_state(deadline: Any, *, is_done: bool) -> tuple[bool, str]:
    if not deadline:
        return False, "none"
    if is_done:
        return False, "done"
    now = timezone.now()
    if deadline < now:
        return True, "overdue"
    if deadline <= now + timedelta(hours=24):
        return False, "soon"
    return False, "normal"


class ProjectListSerializer(serializers.ModelSerializer):
    my_roles = serializers.SerializerMethodField()
    project_managers = serializers.SerializerMethodField()
    member_count = serializers.SerializerMethodField()
    deadline = RFC3339DateTimeField(read_only=True)
    is_overdue = serializers.SerializerMethodField()
    due_state = serializers.SerializerMethodField()
    cvat_synced_at = RFC3339DateTimeField(read_only=True)
    created_at = RFC3339DateTimeField(read_only=True)
    job_count = serializers.IntegerField(read_only=True, default=0)
    done_count = serializers.IntegerField(read_only=True, default=0)
    overdue_count = serializers.IntegerField(read_only=True, default=0)
    escalated_count = serializers.IntegerField(read_only=True, default=0)
    progress_percent = serializers.SerializerMethodField()

    class Meta(ModelMetaBase):
        model = Project
        fields = [
            "id",
            "name",
            "description",
            "data_type",
            "deadline",
            "is_overdue",
            "due_state",
            "cvat_org_id",
            "cvat_org_slug",
            "cvat_synced_at",
            "created_at",
            "my_roles",
            "member_count",
            "project_managers",
            "job_count",
            "done_count",
            "overdue_count",
            "escalated_count",
            "progress_percent",
        ]

    def get_member_count(self, project: Project) -> int:
        prefetched = getattr(project, "_prefetched_objects_cache", {})
        if "role_assignments" in prefetched:
            return len({a.user_id for a in project.role_assignments.all()})
        return project.role_assignments.values("user_id").distinct().count()

    def _is_done(self, project: Project) -> bool:
        total = getattr(project, "job_count", 0) or 0
        done = getattr(project, "done_count", 0) or 0
        return total > 0 and done >= total

    def get_is_overdue(self, project: Project) -> bool:
        overdue, _ = _compute_due_state(project.deadline, is_done=self._is_done(project))
        return overdue

    def get_due_state(self, project: Project) -> str:
        _, state = _compute_due_state(project.deadline, is_done=self._is_done(project))
        return state

    def get_my_roles(self, project) -> list[str]:
        roles = [a.role for a in project.my_assignments]
        request = self.context.get("request")
        if request and getattr(request.user, "is_superuser", False):
            roles.append(Role.PROJECT_MANAGER)
        return sorted(expand_roles(roles))

    def get_project_managers(self, project) -> list[dict[str, Any]]:
        pms = getattr(project, "pm_assignments", None)
        if pms is None:
            pms = project.role_assignments.filter(role=Role.PROJECT_MANAGER).select_related("user")
        return [UserBriefSerializer(a.user).data for a in pms]

    def get_progress_percent(self, project) -> float:
        total = getattr(project, "job_count", 0) or 0
        done = getattr(project, "done_count", 0) or 0
        return round(done * 100 / total, 1) if total else 0.0


class ProjectDetailSerializer(ProjectListSerializer):
    updated_at = RFC3339DateTimeField(read_only=True)
    member_counts = serializers.SerializerMethodField()
    member_total = serializers.SerializerMethodField()
    my_capabilities = serializers.SerializerMethodField()
    effective_qc1_wip_limit = serializers.IntegerField(read_only=True)

    class Meta(ProjectListSerializer.Meta):
        fields = ProjectListSerializer.Meta.fields + [
            "updated_at",
            "member_counts",
            "member_total",
            "my_capabilities",
            "max_rework_rounds",
            "escalation_policy",
            "annotator_wip_limit",
            "qc1_wip_limit",
            "effective_qc1_wip_limit",
            "auto_assign_on_sync",
            "auto_assign_on_submit",
            "issue_gate_enabled",
        ]

    def _roles_by_user(self, project):
        roles = defaultdict(set)
        for assignment in project.role_assignments.all():  # đã prefetch
            roles[assignment.user_id].add(assignment.role)
        return roles

    def get_member_counts(self, project) -> dict[str, int]:
        """Số người theo từng vai trò có hiệu lực. PM được tính cả vào QC2."""
        counts: Counter[str] = Counter()
        for roles in self._roles_by_user(project).values():
            counts.update(expand_roles(roles))
        return dict(counts)

    def get_member_total(self, project) -> int:
        return len(self._roles_by_user(project))

    def get_my_capabilities(self, project) -> list[str]:
        """Frontend dùng để ẩn/hiện menu. Backend vẫn tự kiểm tra lại ở từng API."""
        return sorted(expand_capability_aliases(get_project_capabilities(self.context["request"].user, project)))


class ProjectWriteSerializer(serializers.ModelSerializer):
    """Project Manager tạo / sửa organization và gán danh sách PM phụ trách."""

    deadline = RFC3339DateTimeField(allow_null=True, required=False)
    max_rework_rounds = serializers.IntegerField(min_value=1, max_value=32767, required=False)
    annotator_wip_limit = serializers.IntegerField(min_value=1, max_value=50, required=False)
    pm_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX),
        required=False,
        allow_empty=False,
        write_only=True,
        error_messages={"empty": "Mỗi organization phải có ít nhất một Project Manager."},
    )

    class Meta(ModelMetaBase):
        model = Project
        fields = [
            "id",
            "name",
            "description",
            "deadline",
            "max_rework_rounds",
            "escalation_policy",
            "annotator_wip_limit",
            "pm_ids",
        ]

    def validate_escalation_policy(self, value):
        if value not in EscalationPolicy.values:
            raise serializers.ValidationError("Chế độ escalation không hợp lệ.")
        return value

    def validate_pm_ids(self, ids):
        unique_ids = list(dict.fromkeys(ids))
        if not unique_ids:
            raise serializers.ValidationError("Mỗi organization phải có ít nhất một Project Manager.")
        request = self.context.get("request")
        actor = getattr(request, "user", None)
        is_su = bool(actor and getattr(actor, "is_superuser", False))
        if is_su:
            allowed = set(
                User.objects.filter(pk__in=unique_ids, is_active=True).values_list("id", flat=True)
            )
        elif self.instance is not None:
            protected_pm_ids = set(
                RoleAssignment.objects.filter(
                    project=self.instance,
                    role=Role.PROJECT_MANAGER,
                )
                .filter(Q(user__is_staff=True) | Q(user__is_superuser=True))
                .values_list("user_id", flat=True)
            )
            if not protected_pm_ids.issubset(unique_ids):
                raise serializers.ValidationError("Không thể gỡ Project Manager là tài khoản quản trị hệ thống.")
            allowed = set(
                RoleAssignment.objects.filter(
                    project=self.instance,
                    user_id__in=unique_ids,
                    user__is_active=True,
                )
                .filter(Q(user__is_staff=False, user__is_superuser=False) | Q(role=Role.PROJECT_MANAGER))
                .values_list("user_id", flat=True)
            )
        else:
            actor_pk = getattr(actor, "pk", None)
            allowed = {actor_pk} if (actor_pk and getattr(actor, "is_active", False)) else set()
        if any(uid not in allowed for uid in unique_ids):
            raise serializers.ValidationError("Danh sách PM chứa tài khoản không hợp lệ hoặc chưa thuộc organization này.")
        return unique_ids


NOTIFICATION_EVENTS: list[tuple[str, str]] = [
    ("overdue", "Job quá hạn"),
    ("due_soon", "Job sắp quá hạn (24h)"),
    ("rework", "QC1 trả về lần 3"),
    ("audit", "Audit xong"),
    ("audit_fail", "Audit Không đạt"),
    ("overload", "Nhân sự quá tải"),
    ("ready", "Task sẵn sàng Deliver"),
    ("cvat_unlinked", "Thành viên chưa liên kết CVAT"),
    ("new_task", "Task mới chưa phân công"),
]
DEFAULT_EMAIL_EVENTS = {"overdue", "rework", "audit_fail"}


def notification_prefs(project: Project) -> dict[str, dict[str, Any]]:
    saved = project.notification_prefs if isinstance(project.notification_prefs, dict) else {}
    return {
        key: {
            "label": label,
            "app": bool((saved.get(key) or {}).get("app", True)) if isinstance(saved.get(key), dict) else True,
            "email": bool((saved.get(key) or {}).get("email", key in DEFAULT_EMAIL_EVENTS))
            if isinstance(saved.get(key), dict)
            else (key in DEFAULT_EMAIL_EVENTS),
        }
        for key, label in NOTIFICATION_EVENTS
    }


class ProjectSettingsSerializer(serializers.ModelSerializer):
    cvat_synced_at = RFC3339DateTimeField(read_only=True)
    notifications = serializers.SerializerMethodField()
    max_rework_rounds = serializers.IntegerField(min_value=1, max_value=32767, required=False)
    annotator_wip_limit = serializers.IntegerField(min_value=1, max_value=50, required=False)
    qc1_wip_limit = serializers.IntegerField(min_value=1, max_value=49, allow_null=True, required=False)
    effective_qc1_wip_limit = serializers.IntegerField(read_only=True)
    sampling_rate = serializers.IntegerField(min_value=1, max_value=100, required=False)
    overload_job_threshold = serializers.IntegerField(min_value=1, max_value=1000, required=False)
    auto_lock_after_hours = serializers.IntegerField(min_value=1, max_value=8760, required=False)
    kpi_fpy_target = serializers.IntegerField(min_value=0, max_value=100, required=False)
    kpi_qc1_return_max = serializers.IntegerField(min_value=0, max_value=100, required=False)
    kpi_qc2_pass_min = serializers.IntegerField(min_value=0, max_value=100, required=False)
    kpi_qc1_miss_max = serializers.IntegerField(min_value=0, max_value=100, required=False)
    audit_fail_error_rate = serializers.IntegerField(min_value=0, max_value=100, required=False)
    rework_warn_per_week = serializers.IntegerField(min_value=1, max_value=1000, required=False)
    quality_cl_threshold = serializers.DecimalField(
        max_digits=5,
        decimal_places=2,
        min_value=Decimal("0"),
        max_value=Decimal("100"),
        allow_null=True,
        required=False,
    )
    defect_rate_threshold = serializers.DecimalField(
        max_digits=5,
        decimal_places=2,
        min_value=Decimal("0"),
        max_value=Decimal("100"),
        allow_null=True,
        required=False,
    )
    kpi_annotation_target = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX, allow_null=True, required=False)
    kpi_qc1_target = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX, allow_null=True, required=False)
    kpi_qc2_target = serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX, allow_null=True, required=False)

    class Meta(ModelMetaBase):
        model = Project
        fields = [
            "name",
            "data_type",
            "description",
            "cvat_org_id",
            "cvat_org_slug",
            "cvat_synced_at",
            "max_rework_rounds",
            "escalation_policy",
            "annotator_wip_limit",
            "qc1_wip_limit",
            "effective_qc1_wip_limit",
            "auto_assign_on_sync",
            "auto_assign_on_submit",
            "sampling_method",
            "sampling_rate",
            "stratify_by",
            "issue_gate_enabled",
            "quality_cl_threshold",
            "defect_rate_threshold",
            "kpi_annotation_target",
            "kpi_qc1_target",
            "kpi_qc2_target",
            "kpi_fpy_target",
            "kpi_qc1_return_max",
            "kpi_qc2_pass_min",
            "kpi_qc1_miss_max",
            "auto_lock_after_hours",
            "audit_fail_error_rate",
            "rework_warn_per_week",
            "overload_job_threshold",
            "notifications",
        ]
        read_only_fields = ["cvat_org_id", "cvat_org_slug", "cvat_synced_at", "effective_qc1_wip_limit"]

    def get_notifications(self, project: Project) -> dict[str, dict[str, Any]]:
        return notification_prefs(project)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        ann_wip = attrs.get(
            "annotator_wip_limit",
            self.instance.annotator_wip_limit if self.instance is not None else 2,
        )
        qc1_wip = attrs.get(
            "qc1_wip_limit",
            self.instance.qc1_wip_limit if self.instance is not None else None,
        )
        if qc1_wip is not None:
            if ann_wip >= 2 and qc1_wip >= ann_wip:
                raise serializers.ValidationError(
                    {"qc1_wip_limit": "Giới hạn WIP của QC1 phải nhỏ hơn WIP của Annotator."}
                )
            if ann_wip == 1 and qc1_wip != 1:
                raise serializers.ValidationError(
                    {"qc1_wip_limit": "Khi WIP của Annotator bằng 1, WIP của QC1 chỉ có thể để trống hoặc bằng 1."}
                )
        raw = self.initial_data.get("notifications") if isinstance(getattr(self, "initial_data", None), dict) else None
        if isinstance(raw, dict):
            valid = {key for key, _ in NOTIFICATION_EVENTS}
            existing = (
                dict(self.instance.notification_prefs)
                if (self.instance is not None and isinstance(self.instance.notification_prefs, dict))
                else {}
            )
            for key, v in raw.items():
                if key in valid and isinstance(v, dict):
                    existing[key] = {
                        "app": bool(v.get("app", True)),
                        "email": bool(v.get("email", key in DEFAULT_EMAIL_EVENTS)),
                    }
            attrs["notification_prefs"] = existing
        return attrs

    def validate_max_rework_rounds(self, value):
        if value < 1:
            raise serializers.ValidationError("Số vòng rework tối đa phải ≥ 1.")
        return value

    def validate_escalation_policy(self, value):
        if value not in EscalationPolicy.values:
            raise serializers.ValidationError("Chế độ escalation không hợp lệ.")
        return value

    def validate_annotator_wip_limit(self, value):
        if value < 1 or value > 50:
            raise serializers.ValidationError("Giới hạn số job giữ cùng lúc phải nằm trong khoảng 1..50.")
        return value


class MemberSerializer(serializers.Serializer):
    """Một người trong organization + vai trò + team. Dữ liệu dựng sẵn trong view."""

    user = UserBriefSerializer()
    roles = serializers.ListField(child=serializers.CharField())
    team = serializers.DictField(allow_null=True)
    active_jobs = serializers.IntegerField()


_INVALID_TEAM_MSG = "Team không hợp lệ hoặc không thuộc organization này."
_INVALID_BATCH_MSG = "Task không hợp lệ hoặc không thuộc organization này."


class CreateMemberSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=150)
    username = serializers.RegexField(
        r"^[A-Za-z0-9_.-]{3,150}$",
        required=False,
        allow_blank=True,
        error_messages={"invalid": "Chỉ gồm chữ không dấu, số và . _ - (ít nhất 3 ký tự)."},
    )
    email = serializers.EmailField(max_length=254, required=False, allow_blank=True)
    roles = serializers.ListField(
        child=serializers.ChoiceField(choices=GRANTABLE_ROLE_CHOICES),
        allow_empty=False,
        error_messages={"empty": "Chọn ít nhất một vai trò."},
    )
    team = serializers.PrimaryKeyRelatedField(
        queryset=Team.objects.none(),
        required=False,
        allow_null=True,
        error_messages={"does_not_exist": _INVALID_TEAM_MSG, "incorrect_type": _INVALID_TEAM_MSG},
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        project = self.context.get("project")
        if project is not None:
            team_field = cast(serializers.PrimaryKeyRelatedField, self.fields["team"])
            team_field.queryset = Team.objects.filter(project=project)

    def validate_full_name(self, value):
        value = " ".join(value.split())
        if not value:
            raise serializers.ValidationError("Nhập họ tên.")
        return value

    def validate_username(self, value):
        if value and User.objects.filter(username__iexact=value).exists():
            raise serializers.ValidationError("Tên tài khoản đã tồn tại.")
        return value

    def validate_roles(self, value):
        return sorted(set(value))

    def validate_team(self, team):
        if team and team.project_id != self.context["project"].id:
            raise serializers.ValidationError(_INVALID_TEAM_MSG)
        return team


class AddExistingMemberSerializer(serializers.Serializer):
    user = serializers.PrimaryKeyRelatedField(queryset=User.objects.filter(is_active=True))
    roles = serializers.ListField(
        child=serializers.ChoiceField(choices=GRANTABLE_ROLE_CHOICES),
        allow_empty=False,
        error_messages={"empty": "Chọn ít nhất một vị trí."},
    )
    team = serializers.PrimaryKeyRelatedField(
        queryset=Team.objects.none(),
        required=False,
        allow_null=True,
        error_messages={"does_not_exist": _INVALID_TEAM_MSG, "incorrect_type": _INVALID_TEAM_MSG},
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        project = self.context.get("project")
        if project is not None:
            team_field = cast(serializers.PrimaryKeyRelatedField, self.fields["team"])
            team_field.queryset = Team.objects.filter(project=project)

    def validate_user(self, user: User) -> User:
        if RoleAssignment.objects.filter(project=self.context["project"], user=user).exists():
            raise serializers.ValidationError("Người này đã ở trong organization.")
        return user

    def validate_roles(self, value: list[str]) -> list[str]:
        return sorted(set(value))

    def validate_team(self, team: Team | None) -> Team | None:
        if team and team.project_id != self.context["project"].id:
            raise serializers.ValidationError(_INVALID_TEAM_MSG)
        return team


class DatasetSerializer(ProjectScopedSerializer):
    """"Project" trên giao diện = một CVAT project. Tên đồng bộ từ CVAT; VanoHub chỉnh mô tả, deadline, khoá/mở."""

    deadline = RFC3339DateTimeField(allow_null=True, required=False)
    sampling_rate_override = serializers.IntegerField(min_value=10, max_value=100, allow_null=True, required=False)
    is_overdue = serializers.SerializerMethodField()
    due_state = serializers.SerializerMethodField()
    last_synced_at = RFC3339DateTimeField(read_only=True)
    created_at = RFC3339DateTimeField(read_only=True)
    task_count = serializers.IntegerField(read_only=True, default=0)
    job_count = serializers.IntegerField(read_only=True, default=0)
    done_count = serializers.IntegerField(read_only=True, default=0)
    delivered_count = serializers.IntegerField(read_only=True, default=0)
    delivered_batch_count = serializers.IntegerField(read_only=True, default=0)
    progress = serializers.SerializerMethodField()
    is_delivered = serializers.SerializerMethodField()
    ready_batch_count = serializers.SerializerMethodField()
    ready_for_delivery = serializers.SerializerMethodField()
    delivery_status = serializers.SerializerMethodField()

    class Meta(ModelMetaBase):
        model = Dataset
        fields = [
            "id",
            "name",
            "description",
            "status",
            "deadline",
            "sampling_rate_override",
            "is_overdue",
            "due_state",
            "cvat_project_id",
            "last_synced_at",
            "created_at",
            "task_count",
            "job_count",
            "done_count",
            "delivered_count",
            "delivered_batch_count",
            "progress",
            "is_delivered",
            "ready_batch_count",
            "ready_for_delivery",
            "delivery_status",
        ]
        read_only_fields = ["name", "status", "cvat_project_id", "last_synced_at"]

    def get_progress(self, dataset: Dataset) -> int:
        job_count = getattr(dataset, "job_count", 0) or 0
        done_count = getattr(dataset, "done_count", 0) or 0
        return round(done_count * 100 / job_count) if job_count else 0

    def get_is_delivered(self, dataset: Dataset) -> bool:
        job_count = getattr(dataset, "job_count", 0) or 0
        delivered_count = getattr(dataset, "delivered_count", 0) or 0
        return dataset.status == DataStatus.DELIVERED or (job_count > 0 and delivered_count == job_count)

    def _is_done(self, dataset: Dataset) -> bool:
        total = getattr(dataset, "job_count", 0) or 0
        done = getattr(dataset, "done_count", 0) or 0
        return dataset.status == DataStatus.DELIVERED or (total > 0 and done >= total)

    def get_is_overdue(self, dataset: Dataset) -> bool:
        overdue, _ = _compute_due_state(dataset.deadline, is_done=self._is_done(dataset))
        return overdue

    def get_due_state(self, dataset: Dataset) -> str:
        _, state = _compute_due_state(dataset.deadline, is_done=self._is_done(dataset))
        return state

    def get_ready_batch_count(self, dataset: Dataset) -> int:
        if dataset.status != DataStatus.ACTIVE:
            return 0
        counts = self.context.get("ready_batch_counts")
        if isinstance(counts, dict):
            return int(counts.get(dataset.pk, 0))
        return 0

    def get_ready_for_delivery(self, dataset: Dataset) -> bool:
        if dataset.status != DataStatus.ACTIVE:
            return False
        task_count = getattr(dataset, "task_count", 0) or 0
        delivered = getattr(dataset, "delivered_batch_count", 0) or 0
        ready = self.get_ready_batch_count(dataset)
        return task_count > 0 and ready > 0 and (delivered + ready) == task_count

    def get_delivery_status(self, dataset: Dataset) -> str:
        task_count = getattr(dataset, "task_count", 0) or 0
        if task_count == 0:
            return "empty"
        delivered = getattr(dataset, "delivered_batch_count", 0) or 0
        if delivered >= task_count:
            return "delivered"
        if self.get_ready_for_delivery(dataset):
            return "ready"
        return "in_progress"


class BatchSerializer(ProjectScopedSerializer):
    """"Task" trên giao diện = một CVAT task. Tên đồng bộ từ CVAT; PM đặt deadline và team phụ trách."""

    dataset_name = serializers.CharField(source="dataset.name", read_only=True)
    dataset_deadline = RFC3339DateTimeField(source="dataset.deadline", read_only=True)
    deadline = RFC3339DateTimeField(allow_null=True, required=False)
    deadline_note = serializers.CharField(
        write_only=True, required=False, allow_blank=True, default="", max_length=2000
    )
    assigned_at = RFC3339DateTimeField(allow_null=True, required=False)
    last_synced_at = RFC3339DateTimeField(read_only=True)
    qc2_confirmed_at = RFC3339DateTimeField(read_only=True)
    created_at = RFC3339DateTimeField(read_only=True)
    job_count = serializers.IntegerField(read_only=True, default=0)
    done_count = serializers.IntegerField(read_only=True, default=0)
    qc1_passed_count = serializers.IntegerField(read_only=True, default=0)
    blocking_qc2_count = serializers.IntegerField(read_only=True, default=0)
    pending_qc2_count = serializers.IntegerField(read_only=True, default=0)
    escalated_count = serializers.IntegerField(read_only=True, default=0)
    overdue_count = serializers.IntegerField(read_only=True, default=0)
    in_progress_count = serializers.IntegerField(read_only=True, default=0)
    pending_qc2_samples = serializers.IntegerField(read_only=True, default=0)
    locked_jobs = serializers.IntegerField(read_only=True, default=0)
    ready_for_qc2_confirm = serializers.SerializerMethodField()
    team_name = serializers.CharField(source="team.name", read_only=True, default=None)
    qc2_confirmed_by = UserBriefSerializer(read_only=True)

    class Meta(ModelMetaBase):
        model = Batch
        fields = [
            "id",
            "name",
            "dataset",
            "dataset_name",
            "dataset_deadline",
            "status",
            "deadline",
            "deadline_note",
            "team",
            "team_name",
            "assigned_at",
            "priority",
            "auto_lock_overdue",
            "cvat_task_id",
            "source_missing",
            "last_synced_at",
            "last_sync_status",
            "last_sync_error",
            "qc2_confirmed_by",
            "qc2_confirmed_at",
            "created_at",
            "job_count",
            "done_count",
            "qc1_passed_count",
            "blocking_qc2_count",
            "pending_qc2_count",
            "escalated_count",
            "overdue_count",
            "in_progress_count",
            "pending_qc2_samples",
            "locked_jobs",
            "ready_for_qc2_confirm",
        ]
        read_only_fields = [
            "name",
            "dataset",
            "cvat_task_id",
            "status",
            "source_missing",
            "last_synced_at",
            "last_sync_status",
            "last_sync_error",
            "qc2_confirmed_by",
            "qc2_confirmed_at",
        ]

    def get_ready_for_qc2_confirm(self, batch) -> bool:
        if batch.status != DataStatus.ACTIVE or batch.dataset.status != DataStatus.ACTIVE:
            return False
        qc1_passed = getattr(batch, "qc1_passed_count", 0) or 0
        blocking = getattr(batch, "blocking_qc2_count", 0) or 0
        locked = getattr(batch, "locked_jobs", 0) or 0
        if not (qc1_passed > 0 and blocking == 0 and locked == 0):
            return False
        project = self.context.get("project")
        if project is not None and getattr(project, "issue_gate_enabled", False):
            blocked_batch_ids = self.context.get("blocked_batch_ids")
            if blocked_batch_ids is None:
                from quality.issues import acceptance_blocking_batch_ids

                blocked_batch_ids = acceptance_blocking_batch_ids(project)
            if batch.id in blocked_batch_ids:
                return False
        return True

    def get_fields(self):
        fields = super().get_fields()
        project = self.context.get("project")
        if "team" in fields and isinstance(fields["team"], serializers.PrimaryKeyRelatedField):
            team_field = cast(serializers.PrimaryKeyRelatedField, fields["team"])
            team_field.queryset = Team.objects.filter(project=project) if project is not None else Team.objects.none()
            team_field.error_messages = {
                **team_field.error_messages,
                "does_not_exist": _INVALID_TEAM_MSG,
                "incorrect_type": _INVALID_TEAM_MSG,
            }
        return fields

    def validate_team(self, team):
        if team and team.project_id != self.project.id:
            raise serializers.ValidationError(_INVALID_TEAM_MSG)
        return team

    def validate_deadline(self, deadline):
        limit = self.instance.dataset.deadline if self.instance is not None else None
        if deadline and limit and deadline > limit:
            raise serializers.ValidationError("Hạn task không được muộn hơn hạn bàn giao của project.")
        return deadline

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        team = attrs.get("team", self.instance.team if self.instance is not None else None)
        assigned = attrs.get("assigned_at", self.instance.assigned_at if self.instance is not None else None)
        deadline = attrs.get("deadline", self.instance.deadline if self.instance is not None else None)
        if "assigned_at" in attrs and attrs["assigned_at"] is not None and not team:
            raise serializers.ValidationError({"assigned_at": "Chọn team phụ trách trước khi đặt ngày giao."})
        if assigned is not None and deadline is not None:
            tz = app_timezone()
            if timezone.localtime(assigned, tz).date() > timezone.localtime(deadline, tz).date():
                raise serializers.ValidationError({"assigned_at": "Ngày giao không được sau hạn task."})
        return attrs


class DeliverySerializer(ProjectScopedSerializer):
    batch_name = serializers.CharField(source="batch.name", read_only=True)
    dataset_name = serializers.CharField(source="batch.dataset.name", read_only=True)
    deadline = RFC3339DateTimeField(source="batch.deadline", read_only=True)
    is_on_time = serializers.SerializerMethodField()
    delivered_by = UserBriefSerializer(read_only=True)
    delivered_at = RFC3339DateTimeField(read_only=True)
    reopened_at = RFC3339DateTimeField(read_only=True)
    reopened_by = UserBriefSerializer(read_only=True)
    reopen_reason = serializers.CharField(read_only=True)
    is_reopened = serializers.SerializerMethodField()
    job_count = serializers.SerializerMethodField()
    cl12_override_reason = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=500,
        write_only=True,
    )

    def get_job_count(self, delivery: Delivery) -> int:
        annotated = getattr(delivery, "job_count", None)
        if isinstance(annotated, int):
            return annotated
        return delivery.batch.jobs.count()

    def get_is_reopened(self, delivery: Delivery) -> bool:
        return delivery.reopened_at is not None

    class Meta(ModelMetaBase):
        model = Delivery
        fields = [
            "id",
            "batch",
            "batch_name",
            "dataset_name",
            "deadline",
            "is_on_time",
            "recipient",
            "output_path",
            "note",
            "client_feedback",
            "delivered_by",
            "delivered_at",
            "reopened_at",
            "reopened_by",
            "reopen_reason",
            "is_reopened",
            "job_count",
            "cl12_override_reason",
        ]

    def get_fields(self):
        fields = super().get_fields()
        if "batch" in fields:
            if self.instance is not None:
                fields["batch"].read_only = True
            elif isinstance(fields["batch"], serializers.PrimaryKeyRelatedField):
                project = self.context.get("project")
                batch_field = cast(serializers.PrimaryKeyRelatedField, fields["batch"])
                batch_field.queryset = (
                    Batch.objects.filter(project=project) if project is not None else Batch.objects.none()
                )
                batch_field.error_messages = {
                    **batch_field.error_messages,
                    "does_not_exist": _INVALID_BATCH_MSG,
                    "incorrect_type": _INVALID_BATCH_MSG,
                }
        return fields

    def get_is_on_time(self, delivery) -> bool | None:
        deadline = delivery.batch.deadline if delivery.batch_id else None
        if deadline is None or delivery.delivered_at is None:
            return None
        return delivery.delivered_at <= deadline

    def validate_batch(self, batch):
        if batch.project_id != self.project.id:
            raise serializers.ValidationError(_INVALID_BATCH_MSG)
        return batch

    def validate_cl12_override_reason(self, value: str) -> str:
        clean = (value or "").strip()
        if clean and len(clean) < 5:
            raise serializers.ValidationError("Lý do ghi đè CL12 cần tối thiểu 5 ký tự.")
        return clean

    def create(self, validated_data: dict[str, Any]) -> Delivery:
        validated_data.pop("cl12_override_reason", None)
        return super().create(validated_data)

    def validate(self, attrs):
        errors: dict[str, str] = {}
        if self.instance is None:
            recipient = (attrs.get("recipient") or "").strip()
            output_path = (attrs.get("output_path") or "").strip()
            if not recipient:
                errors["recipient"] = "Vui lòng nhập người nhận bàn giao."
            if not output_path:
                errors["output_path"] = "Vui lòng nhập đường dẫn đầu ra."
            if errors:
                raise serializers.ValidationError(errors)
            attrs["recipient"] = recipient
            attrs["output_path"] = output_path
        else:
            if "recipient" in attrs:
                recipient = (attrs.get("recipient") or "").strip()
                if not recipient:
                    errors["recipient"] = "Người nhận bàn giao không được để trống."
                else:
                    attrs["recipient"] = recipient
            if "output_path" in attrs:
                output_path = (attrs.get("output_path") or "").strip()
                if not output_path:
                    errors["output_path"] = "Đường dẫn đầu ra không được để trống."
                else:
                    attrs["output_path"] = output_path
            if errors:
                raise serializers.ValidationError(errors)
        return attrs


class ActivityLogSerializer(serializers.ModelSerializer):
    actor = UserBriefSerializer(read_only=True)
    created_at = RFC3339DateTimeField(read_only=True)

    class Meta(ModelMetaBase):
        model = ActivityLog
        fields = [
            "id",
            "actor",
            "action",
            "target_type",
            "target_id",
            "target_label",
            "job",
            "before",
            "after",
            "note",
            "created_at",
        ]


class AnnouncementSerializer(ProjectScopedSerializer):
    sender = UserBriefSerializer(read_only=True)
    target_team_name = serializers.CharField(source="target_team.name", read_only=True, default=None)
    created_at = RFC3339DateTimeField(read_only=True)

    class Meta(ModelMetaBase):
        model = Announcement
        fields = ["id", "sender", "target_roles", "target_team", "target_team_name", "content", "created_at"]

    def validate_target_roles(self, roles):
        if not isinstance(roles, list):
            raise serializers.ValidationError("target_roles phải là danh sách chuỗi.")
        valid = set(Role.values)
        invalid = [str(r) for r in roles if not isinstance(r, str) or r not in valid]
        if invalid:
            raise serializers.ValidationError(f"Vai trò không hợp lệ: {', '.join(invalid)}")
        return roles

    def get_fields(self):
        fields = super().get_fields()
        project = self.context.get("project")
        if "target_team" in fields and isinstance(fields["target_team"], serializers.PrimaryKeyRelatedField):
            team_field = cast(serializers.PrimaryKeyRelatedField, fields["target_team"])
            team_field.queryset = Team.objects.filter(project=project) if project is not None else Team.objects.none()
            team_field.error_messages = {
                **team_field.error_messages,
                "does_not_exist": _INVALID_TEAM_MSG,
                "incorrect_type": _INVALID_TEAM_MSG,
            }
        return fields

    def validate_target_team(self, team):
        if team and team.project_id != self.project.id:
            raise serializers.ValidationError(_INVALID_TEAM_MSG)
        return team


class GuidelineSerializer(serializers.ModelSerializer):
    created_by = UserBriefSerializer(read_only=True)
    created_at = RFC3339DateTimeField(read_only=True)

    class Meta(ModelMetaBase):
        model = Guideline
        fields = ["id", "version", "title", "content", "created_by", "created_at"]
        read_only_fields = ["version"]


class UserNotificationSerializer(serializers.ModelSerializer):
    created_at = RFC3339DateTimeField(read_only=True)

    class Meta(ModelMetaBase):
        model = UserNotification
        fields = [
            "id",
            "category",
            "title",
            "body",
            "job",
            "action_url",
            "is_read",
            "is_pinned_pending",
            "created_at",
        ]
        read_only_fields = fields


class AddMemberRoleSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=GRANTABLE_ROLE_CHOICES)


class BatchNoteSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)


class SyncCvatSerializer(serializers.Serializer):
    count_objects = serializers.BooleanField(required=False, default=False)


class DeliveryReopenSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=2000, allow_blank=False, trim_whitespace=True)
    job_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX),
        required=False,
        allow_empty=False,
    )
    rework_scope = serializers.ChoiceField(
        choices=ReworkScope.choices,
        required=False,
        default=ReworkScope.PARTIAL,
    )

    def validate_reason(self, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise serializers.ValidationError("Vui lòng nhập lý do mở lại bàn giao.")
        return clean

    def validate_job_ids(self, value: list[int]) -> list[int]:
        return list(dict.fromkeys(value))


class CvatOutboxRetrySerializer(serializers.Serializer):
    outbox_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=PG_INT32_MAX),
        required=False,
        allow_empty=False,
    )

    def validate_outbox_ids(self, value: list[int]) -> list[int]:
        return list(dict.fromkeys(value))
