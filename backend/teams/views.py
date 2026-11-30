from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import Prefetch
from rest_framework import mixins, viewsets
from rest_framework.exceptions import NotFound, ValidationError

from accounts.datetime_utils import parse_int_param
from accounts.models import RoleAssignment
from accounts.pagination import OptionalPagination
from accounts.permissions import Cap, HasProjectCapability, ProjectScopedViewMixin
from projects.models import ActivityLog, Announcement

from .models import Team, TeamMember
from .serializers import TeamSerializer


class TeamViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = TeamSerializer
    pagination_class = OptionalPagination
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    permission_classes: Any = [HasProjectCapability]
    action: Any
    required_capabilities = {
        "list": [Cap.MANAGE_TEAM, Cap.VIEW_DASHBOARD],
        "retrieve": [Cap.MANAGE_TEAM, Cap.VIEW_DASHBOARD],
        "*": Cap.MANAGE_TEAM,
    }

    def get_queryset(self) -> Any:
        roles = Prefetch(
            "user__role_assignments",
            queryset=RoleAssignment.objects.filter(project=self.project),
            to_attr="project_roles",
        )
        return Team.objects.filter(project=self.project).prefetch_related(
            Prefetch("members", queryset=TeamMember.objects.select_related("user").prefetch_related(roles))
        )

    def get_object(self) -> Any:
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        try:
            parse_int_param(self.kwargs.get(lookup_url_kwarg), "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy team trong organization.") from exc
        return super().get_object()

    def perform_create(self, serializer: Any) -> None:
        try:
            with transaction.atomic():
                team = serializer.save(project=self.project)
                ActivityLog.record(project=self.project, actor=self.request.user, action="team.create", target=team)
        except IntegrityError as exc:
            raise ValidationError({"name": "Dự án đã có team trùng tên."}) from exc

    def perform_update(self, serializer: Any) -> None:
        instance = serializer.instance
        try:
            with transaction.atomic():
                locked_team = Team.objects.select_for_update().filter(pk=instance.pk, project=self.project).first()
                if locked_team is None:
                    raise NotFound("Không tìm thấy team trong organization.")
                serializer.instance = locked_team
                team = serializer.save()
                ActivityLog.record(
                    project=self.project,
                    actor=self.request.user,
                    action="team.update",
                    target=team,
                    after={"name": team.name},
                )
        except IntegrityError as exc:
            raise ValidationError({"name": "Dự án đã có team trùng tên."}) from exc

    @transaction.atomic
    def perform_destroy(self, instance: Any) -> None:
        """Xoá team: thành viên trở thành "chưa có team" (vai trò, job giữ nguyên).

        Thông báo gửi riêng cho team này bị xoá theo — nếu giữ lại, target_team thành NULL
        và thông báo sẽ hiện cho cả dự án (rò rỉ ngoài nhóm nhận).
        """
        team = Team.objects.select_for_update().filter(pk=instance.pk, project=self.project).first()
        if team is None:
            raise NotFound("Không tìm thấy team trong organization.")
        ActivityLog.record(
            project=self.project,
            actor=self.request.user,
            action="team.delete",
            target=team,
            before={"name": team.name, "members": list(team.members.values_list("user__username", flat=True))},
        )
        Announcement.objects.filter(target_team=team).delete()
        team.delete()
