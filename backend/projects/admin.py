from typing import Any

from django.contrib import admin
from django.contrib.admin.options import ActionLocation
from django.http import HttpRequest

from accounts.models import RoleAssignment

from .models import ActivityLog, Announcement, Batch, Dataset, Delivery, Guideline, Project


class NoDeleteAdminMixin(admin.ModelAdmin):
    """DL06: Không cho phép xoá cứng thực thể nghiệp vụ/nhật ký từ Django Admin."""

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def get_actions(self, request: HttpRequest, action_location: ActionLocation = ActionLocation.CHANGE_LIST):
        actions = super().get_actions(request, action_location=action_location)
        actions.pop("delete_selected", None)
        return actions


class ProjectRoleAssignmentInline(admin.TabularInline):
    """Gán PM / QC2 / ... cho dự án ngay trong trang sửa Project."""

    model = RoleAssignment
    fk_name = "project"
    fields = ["user", "role", "granted_by", "created_at"]
    readonly_fields = ["created_at"]
    autocomplete_fields = ["user"]
    extra = 1


@admin.register(Project)
class ProjectAdmin(NoDeleteAdminMixin):
    list_display = ["name", "created_by", "created_at"]
    search_fields = ["name"]
    readonly_fields = ["created_by", "created_at", "updated_at"]
    inlines = [ProjectRoleAssignmentInline]

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(Dataset)
class DatasetAdmin(NoDeleteAdminMixin):
    list_display = ["name", "project", "status", "cvat_project_id", "last_synced_at"]
    list_filter = ["project", "status"]
    search_fields = ["name"]


@admin.register(Batch)
class BatchAdmin(NoDeleteAdminMixin):
    list_display = ["name", "project", "dataset", "cvat_task_id", "status", "deadline", "team"]
    list_filter = ["status", "project"]
    search_fields = ["name"]


@admin.register(Delivery)
class DeliveryAdmin(NoDeleteAdminMixin):
    list_display = ["batch", "project", "delivered_by", "delivered_at"]


@admin.register(ActivityLog)
class ActivityLogAdmin(NoDeleteAdminMixin):
    list_display = ["created_at", "project", "actor", "action", "target_label"]
    list_filter = ["project", "action"]
    readonly_fields = [f.name for f in ActivityLog._meta.fields]  # nhật ký chỉ xem, không sửa

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


admin.site.register(Announcement)
admin.site.register(Guideline)
