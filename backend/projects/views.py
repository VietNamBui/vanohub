from collections.abc import Iterable
from typing import Protocol, cast

from django.db import transaction
from django.db.models import Count, F, Max, Prefetch, Q
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from accounts import credentials
from accounts.datetime_utils import parse_int_param
from accounts.models import Role, RoleAssignment, User, expand_roles
from accounts.pagination import StandardPagination
from accounts.permissions import CAPABILITY_ROLES, Cap, ProjectScopedViewMixin
from accounts.serializers import ProjectScopedPrimaryKeyRelatedField, UserBriefSerializer
from accounts.validation import validated_dict
from accounts.views import DynamicScopeRateMixin
from cvat_integration.assignee import schedule_assignee_push
from cvat_integration.client import CvatClient, CvatError, CvatNotFoundError, sanitize_cvat_gateway_error
from cvat_integration.membership import ensure_org_members
from cvat_integration.sync import dataset_labels, sync_batch, sync_if_stale, sync_organization
from jobs.models import OPEN_STATUSES, STAGE_STATUSES, Job, JobStatus
from quality.models import AuditSample
from teams.models import Team, TeamMember

from .models import ActivityLog, Announcement, Batch, Dataset, DataStatus, Delivery, Guideline, Project
from .queries import _member_row, member_rows
from .serializers import (
    ActivityLogSerializer,
    AnnouncementSerializer,
    BatchSerializer,
    DatasetSerializer,
    DeliverySerializer,
    GuidelineSerializer,
    ProjectDetailSerializer,
    ProjectListSerializer,
    ProjectSettingsSerializer,
)


class _DeliveryCandidateRow(Protocol):
    """Batch đã `.annotate(job_count, approved_count, open_audits)` trong `DeliveryViewSet.candidates`."""

    id: int
    name: str
    job_count: int
    approved_count: int
    open_audits: int


class ProjectViewSet(viewsets.ReadOnlyModelViewSet):
    """GET /api/projects/ và /api/projects/{id}/ — chỉ organization mà user có vai trò."""

    def get_queryset(self):
        user = self.request.user
        queryset = Project.objects.filter(role_assignments__user=user).distinct()
        queryset = queryset.prefetch_related(
            Prefetch("role_assignments", queryset=RoleAssignment.objects.filter(user=user), to_attr="my_assignments")
        )
        if self.action == "retrieve":
            queryset = queryset.prefetch_related("role_assignments")
        return queryset

    def get_serializer_class(self):
        return ProjectDetailSerializer if self.action == "retrieve" else ProjectListSerializer


class ProjectSettingsView(ProjectScopedViewMixin, APIView):
    """GET/PATCH /api/projects/{id}/settings/ — cấu hình Rework, Sampling, ngưỡng KPI."""

    required_capabilities = {"get": Cap.VIEW_PROJECT, "patch": Cap.MANAGE_SETTINGS}

    def get(self, request, project_id):
        return Response(ProjectSettingsSerializer(self.project).data)

    def patch(self, request, project_id):
        before = ProjectSettingsSerializer(self.project).data
        serializer = ProjectSettingsSerializer(self.project, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        new_name = serializer.validated_data.get("name")
        if new_name and new_name != self.project.name and self.project.cvat_org_id:
            # Tên organization lấy từ CVAT → đổi trên CVAT trước, không thì lần đồng bộ sau sẽ ghi đè.
            from cvat_integration.client import CvatClient

            try:
                with CvatClient() as client:
                    client.update_organization(self.project.cvat_org_id, name=new_name)
            except CvatError as exc:
                return Response(
                    {"detail": f"Không đổi được tên trên CVAT: {sanitize_cvat_gateway_error(exc)}"},
                    status=status.HTTP_502_BAD_GATEWAY,
                )
        serializer.save()
        changed = {k: v for k, v in serializer.data.items() if before.get(k) != v}
        if changed:
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="project.settings",
                target=self.project,
                before={k: before[k] for k in changed},
                after=changed,
            )
        return Response(serializer.data)


class ProjectMembersView(ProjectScopedViewMixin, APIView):
    """GET  /api/projects/{id}/members/ — "Nhân sự tổ chức": vai trò, team, trạng thái, job đang giữ, sản lượng hôm nay.
    POST /api/projects/{id}/members/ — thêm nhân sự:
         {"user": id, "roles": [...], "team": id}             → thêm tài khoản VanoHub có sẵn
         {"full_name", "username?", "email?", "roles", "team"} → tạo tài khoản mới (hệ thống sinh mật khẩu tạm)
    """

    required_capabilities = {"post": Cap.MANAGE_TEAM, "*": Cap.VIEW_PROJECT}

    def get(self, request, project_id):
        return Response(member_rows(self.project, role=request.query_params.get("role")))

    def post(self, request, project_id):
        if isinstance(request.data, dict) and request.data.get("user") is not None:
            return self._add_existing(request)
        serializer = CreateMemberSerializer(data=request.data, context={"project": self.project})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        team = data.get("team")
        with transaction.atomic():
            user = User(
                username=data.get("username") or credentials.unique_username(data["full_name"], User),
                first_name=data["full_name"],
                email=data.get("email", ""),
            )
            password = credentials.set_initial_password(user)
            user.save()
            RoleAssignment.objects.bulk_create(
                [
                    RoleAssignment(user=user, role=role, project=self.project, granted_by=request.user)
                    for role in data["roles"]
                ]
            )
            if team:
                TeamMember.objects.create(team=team, user=user)
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="member.create",
                target=user,
                after={"roles": data["roles"], "team": team.name if team else None},
            )
        response = Response(
            {
                "user": UserBriefSerializer(user).data,
                "username": user.username,
                "password": password,
                "roles": sorted(expand_roles(data["roles"])),
                "team": {"id": team.id, "name": team.name} if team else None,
            },
            status=status.HTTP_201_CREATED,
        )
        response["Cache-Control"] = "no-store"
        return response

    def _add_existing(self, request):
        serializer = AddExistingMemberSerializer(data=request.data, context={"project": self.project})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user, team = data["user"], data.get("team")
        with transaction.atomic():
            RoleAssignment.objects.bulk_create(
                [
                    RoleAssignment(user=user, role=role, project=self.project, granted_by=request.user)
                    for role in data["roles"]
                ]
            )
            if team:
                TeamMember.objects.filter(user=user, team__project=self.project).delete()
                TeamMember.objects.create(team=team, user=user)
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="member.add",
                target=user,
                after={"roles": data["roles"], "team": team.name if team else None},
            )
        row = _member_row(self.project, user.pk)
        # Thêm luôn vào CVAT organization tương ứng (nếu người này đã liên kết CVAT) để họ thấy job trên CVAT.
        row["cvat_membership"] = ensure_org_members(self.project, [user])
        return Response(row, status=status.HTTP_201_CREATED)


def _parse_user_pk(user_id):
    try:
        return parse_int_param(user_id, "user_id")
    except ValidationError as exc:
        raise NotFound("Người này không thuộc dự án.") from exc


def _lock_member_work_and_user(project, user_id):
    """Khoá theo thứ tự chuẩn AuditSample → Job → User trước khi cập nhật hoặc gỡ thành viên."""
    parsed_user_id = _parse_user_pk(user_id)
    list(
        AuditSample.objects.select_for_update(of=("self",))
        .filter(
            audit__project=project,
            auditor_id=parsed_user_id,
            result=AuditSample.Result.PENDING,
        )
        .order_by("id")
        .values_list("id", flat=True)
    )
    list(
        Job.objects.select_for_update(of=("self",))
        .filter(project=project, status__in=OPEN_STATUSES)
        .filter(Q(annotator_id=parsed_user_id) | Q(qc1_reviewer_id=parsed_user_id))
        .order_by("id")
        .values_list("id", flat=True)
    )
    user = User.objects.select_for_update(of=("self",)).filter(pk=parsed_user_id).first()
    if user is None or not RoleAssignment.objects.filter(project=project, user=user).exists():
        raise NotFound("Người này không thuộc dự án.")
    return user


def _validate_wanted_roles(current, raw_wanted):
    wanted_list = [] if raw_wanted is None else raw_wanted
    if not isinstance(wanted_list, list):
        raise ValidationError({"roles": "Danh sách vị trí không hợp lệ."})
    invalid = [str(r) for r in wanted_list if r not in GRANTABLE_ROLES]
    if invalid:
        raise ValidationError({"roles": f"Không gán được: {', '.join(invalid)}."})
    wanted = set(wanted_list)
    keep_pm = current & {Role.PROJECT_MANAGER}
    if not wanted and not keep_pm:
        raise ValidationError({"roles": "Chọn ít nhất một vị trí."})
    return wanted, keep_pm


def _apply_member_roles(project, user, actor, current, raw_wanted):
    wanted, keep_pm = _validate_wanted_roles(current, raw_wanted)
    removed = (current - keep_pm) - wanted
    for role in sorted(removed):
        reason = _role_removal_blocker(project, user, role)
        if reason:
            raise ValidationError({"roles": f"Không gỡ được {Role(role).label}: {reason}"})
    if removed:
        RoleAssignment.objects.filter(project=project, user=user, role__in=removed).delete()
        User.objects.filter(pk=user.pk).update(token_version=F("token_version") + 1)
    RoleAssignment.objects.bulk_create(
        [
            RoleAssignment(user=user, role=role, project=project, granted_by=actor)
            for role in sorted(wanted - expand_roles(current))
        ]
    )


def _apply_member_team(project, user, team_id):
    team = None
    if team_id is not None and team_id != "":
        parsed_team = parse_int_param(team_id, "team")
        team = Team.objects.select_for_update(of=("self",)).filter(pk=parsed_team, project=project).first()
        if team is None:
            raise ValidationError({"team": "Team không thuộc organization này."})
    current_team = (
        TeamMember.objects.select_for_update(of=("self",))
        .filter(user=user, team__project=project)
        .select_related("team")
        .first()
    )
    if team and current_team and current_team.team_id != team.id:
        # Chốt 2026-11-28: mỗi người một team; muốn sang team khác phải rời team hiện tại trước.
        raise ValidationError(
            {
                "team": f"{user.get_full_name() or user.username} đang ở {current_team.team.name}. "
                f"Gỡ khỏi {current_team.team.name} trước rồi mới thêm vào team khác."
            }
        )
    if team is None:
        TeamMember.objects.filter(user=user, team__project=project).delete()
    elif not current_team:
        TeamMember.objects.create(team=team, user=user)


class ProjectMemberDetailView(ProjectScopedViewMixin, APIView):
    """PATCH  /api/projects/{id}/members/{user_id}/ {"roles": [...], "team": id|null} — "Đổi vị trí".
    DELETE /api/projects/{id}/members/{user_id}/ — xoá khỏi organization; job người đó đang giữ về "Chưa giao".

    ĐỀ XUẤT: không xoá / đổi vị trí của PM (PM lấy từ Owner / Maintainer của CVAT organization).
    """

    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def patch(self, request, project_id, user_id):
        project = self.project
        if not isinstance(request.data, dict):
            raise ValidationError({"detail": "Dữ liệu yêu cầu không hợp lệ."})
        with transaction.atomic():
            user = _lock_member_work_and_user(project, user_id)
            current = set(RoleAssignment.objects.filter(project=project, user=user).values_list("role", flat=True))
            if "roles" in request.data:
                _apply_member_roles(project, user, request.user, current, request.data.get("roles"))
            if "team" in request.data:
                _apply_member_team(project, user, request.data.get("team"))
            ActivityLog.record(
                project=project,
                actor=request.user,
                action="member.update",
                target=user,
                before={"roles": sorted(current)},
                after={"roles": request.data.get("roles"), "team": request.data.get("team")},
            )
        return Response(_member_row(project, user.pk))

    def delete(self, request, project_id, user_id):
        project = self.project
        with transaction.atomic():
            user = _lock_member_work_and_user(project, user_id)
            if user.pk == request.user.pk:
                raise ValidationError("Không tự xoá mình khỏi organization.")
            if RoleAssignment.objects.filter(project=project, user=user, role=Role.PROJECT_MANAGER).exists():
                raise ValidationError("Không xoá được Project Manager (quản lý trên CVAT organization).")
            released = release_member_jobs(project, user)
            RoleAssignment.objects.filter(project=project, user=user).delete()
            TeamMember.objects.filter(user=user, team__project=project).delete()
            User.objects.filter(pk=user.pk).update(token_version=F("token_version") + 1)
            ActivityLog.record(
                project=project,
                actor=request.user,
                action="member.remove",
                target=user,
                after={"released_jobs": len(released)},
            )
            schedule_assignee_push(released)
        return Response({"released_jobs": len(released)})


def release_member_jobs(project, user):
    """Gỡ user khỏi các job chưa xong của organization → job về "Chưa giao". Trả về id các job bị đổi."""
    jobs = Job.objects.filter(project=project).exclude(status__in=[JobStatus.APPROVED, JobStatus.DELIVERED])
    changed = set(jobs.filter(annotator=user).values_list("pk", flat=True))
    changed |= set(jobs.filter(qc1_reviewer=user).values_list("pk", flat=True))
    jobs.filter(annotator=user).update(annotator=None, assigned_at=None)
    jobs.filter(qc1_reviewer=user).update(qc1_reviewer=None)
    samples = AuditSample.objects.filter(audit__project=project, auditor=user, result=AuditSample.Result.PENDING)
    changed |= set(samples.values_list("job_id", flat=True))
    samples.update(auditor=None)
    return sorted(changed)


class RemindCvatLinkView(ProjectScopedViewMixin, APIView):
    """POST /api/projects/{id}/members/{user_id}/remind-cvat/ — gửi email nhắc thành viên liên kết tài khoản CVAT."""

    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def post(self, request, project_id, user_id):
        from django.conf import settings
        from django.core.mail import send_mail

        user = _project_member(self.project, user_id)
        if hasattr(user, "cvat_account"):
            raise ValidationError("Người này đã liên kết CVAT.")
        if not user.email:
            raise ValidationError("Người này chưa có email — nhắc trực tiếp hoặc thêm email cho tài khoản.")
        link = f"{settings.FRONTEND_URL.rstrip('/')}/projects/{self.project.id}/settings?tab=cvat"
        send_mail(
            subject=f"[VanoHub] Liên kết tài khoản CVAT — {self.project.name}",
            message=(
                f"Chào {user.get_full_name() or user.username},\n\n"
                f"PM {request.user.get_full_name() or request.user.username} nhắc bạn liên kết tài khoản CVAT "
                f"để nhận job trong organization {self.project.name}.\n\n"
                f"Mở {link} → Cài đặt → Liên kết CVAT, dán Access Token tạo trong CVAT "
                f"(Profile → Security → Create API Token).\n"
            ),
            from_email=None,
            recipient_list=[user.email],
        )
        ActivityLog.record(project=self.project, actor=request.user, action="member.remind_cvat", target=user)
        return Response({"sent_to": user.email})


USER_SEARCH_LIMIT = 500


class UserSearchThrottle(DynamicScopeRateMixin, UserRateThrottle):
    """Giới hạn tốc độ tìm kiếm tài khoản VanoHub theo người gọi."""

    scope = "user_search"
    default_rate = "60/minute"


class UserSearchView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/user-search/?q= — tìm tài khoản VanoHub (tên, tài khoản, email) chưa thuộc organization."""

    throttle_classes = [UserSearchThrottle]
    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def get(self, request, project_id):
        term = (request.query_params.get("q") or "").strip()
        # Người đã thuộc organization vẫn trả về (is_member) để giao diện hiện sẵn dấu tích và làm mờ.
        members = set(RoleAssignment.objects.filter(project=self.project).values_list("user_id", flat=True))
        users = User.objects.filter(is_active=True, is_superuser=False)
        if term:
            users = users.filter(
                Q(username__icontains=term)
                | Q(email__icontains=term)
                | Q(first_name__icontains=term)
                | Q(last_name__icontains=term)
            )
        # Trả đủ danh sách (hộp chọn tự cuộn); chỉ chặn trần để tránh payload quá lớn.
        return Response(
            [
                {**UserBriefSerializer(u).data, "email": u.email, "is_member": u.pk in members}
                for u in users.order_by("username")[:USER_SEARCH_LIMIT]
            ]
        )


# PM gán / gỡ được các vai trò trong organization, trừ PM (PM lấy từ Owner / Maintainer của CVAT organization).
# Vai trò ngầm định (PM → QC2) đã có thì không gán lại.
GRANTABLE_ROLES = [Role.QC2, Role.QC1, Role.ANNOTATOR]


class ProjectMemberRolesView(ProjectScopedViewMixin, APIView):
    """POST /api/projects/{id}/members/{user_id}/roles/ {"role": "qc1"} — gán thêm vai trò cho thành viên."""

    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def post(self, request, project_id, user_id):
        project = self.project
        role = request.data.get("role") if isinstance(request.data, dict) else None
        if not isinstance(role, str) or role not in GRANTABLE_ROLES:
            raise ValidationError({"role": f"Không gán được vai trò này. Cho phép: {', '.join(GRANTABLE_ROLES)}."})
        with transaction.atomic():
            user = _lock_member_work_and_user(project, user_id)
            current = set(RoleAssignment.objects.filter(project=project, user=user).values_list("role", flat=True))
            if role in expand_roles(current):
                raise ValidationError({"role": "Người này đã có vai trò này."})
            RoleAssignment.objects.create(project=project, user=user, role=role, granted_by=request.user)
            ActivityLog.record(
                project=project, actor=request.user, action="member.add_role", target=user, after={"role": role}
            )
        return Response(_roles_payload(user.pk, current | {role}), status=status.HTTP_201_CREATED)


def _roles_payload(user_id, direct):
    return {"user": user_id, "roles": sorted(expand_roles(direct)), "direct_roles": sorted(direct)}


def _role_removal_blocker(project, user, role):
    """Lý do KHÔNG được gỡ vai trò (None = gỡ được). ĐỀ XUẤT, chưa chốt — tránh để job / team mồ côi."""
    if (
        role == Role.QC1
        and Job.objects.filter(project=project, qc1_reviewer=user, status__in=STAGE_STATUSES["qc1"]).exists()
    ):
        return "Đang giữ job ở bước QC1 — giao lại các job đó trước."
    if (
        role == Role.ANNOTATOR
        and Job.objects.filter(project=project, annotator=user, status__in=STAGE_STATUSES["annotation"]).exists()
    ):
        return "Đang giữ job đang annotate / rework — giao lại các job đó trước."
    if (
        role == Role.QC2
        and AuditSample.objects.filter(
            audit__project=project, audit__status="in_progress", auditor=user, result=AuditSample.Result.PENDING
        ).exists()
    ):
        return "Đang được phân audit mẫu QC2 chưa xong — phân lại mẫu trước."
    return None


class ProjectMemberRoleDetailView(ProjectScopedViewMixin, APIView):
    """DELETE /api/projects/{id}/members/{user_id}/roles/{role}/ — gỡ một vai trò của thành viên.

    ĐỀ XUẤT (chưa chốt):
    - Chỉ gỡ được các vai trò PM được gán (QC2, QC1, Annotator); PM lấy từ CVAT organization.
    - Vai trò đi kèm (QC2 của PM) không gỡ riêng được.
    - Phải còn ít nhất một vai trò: gỡ hết = rời dự án, chưa có đặc tả.
    - Không gỡ khi người đó đang giữ việc của vai trò ấy (xem _role_removal_blocker).
    """

    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def delete(self, request, project_id, user_id, role):
        project = self.project
        with transaction.atomic():
            user = _lock_member_work_and_user(project, user_id)
            assignments = RoleAssignment.objects.filter(project=project, user=user)
            current = {a.role for a in assignments}
            if role not in GRANTABLE_ROLES:
                raise ValidationError("Không gỡ được vai trò này (PM lấy từ Owner / Maintainer của CVAT organization).")
            if role not in current:
                if role in expand_roles(current):
                    raise ValidationError("Vai trò này đi kèm vai trò PM — không gỡ riêng được.")
                raise ValidationError("Người này không có vai trò này.")
            if current == {role}:
                raise ValidationError("Phải còn ít nhất một vai trò. Gán vai trò khác trước khi gỡ vai trò này.")
            reason = _role_removal_blocker(project, user, role)
            if reason:
                raise ValidationError(reason)
            assignments.filter(role=role).delete()
            User.objects.filter(pk=user.pk).update(token_version=F("token_version") + 1)
            ActivityLog.record(
                project=project, actor=request.user, action="member.remove_role", target=user, before={"role": role}
            )
        return Response(_roles_payload(user.pk, current - {role}))


class AddExistingMemberSerializer(serializers.Serializer):
    user = serializers.PrimaryKeyRelatedField(queryset=User.objects.filter(is_active=True))
    roles = serializers.ListField(
        child=serializers.ChoiceField(choices=GRANTABLE_ROLES),
        allow_empty=False,
        error_messages={"empty": "Chọn ít nhất một vị trí."},
    )
    team = ProjectScopedPrimaryKeyRelatedField(
        Team.objects.all(),
        required=False,
        allow_null=True,
        does_not_exist="Team không thuộc organization này.",
    )

    def validate_user(self, user):
        if RoleAssignment.objects.filter(project=self.context["project"], user=user).exists():
            raise serializers.ValidationError("Người này đã ở trong organization.")
        return user

    def validate_roles(self, value):
        return sorted(set(value))

    def validate_team(self, team):
        if team and team.project_id != self.context["project"].id:
            raise serializers.ValidationError("Team không thuộc organization này.")
        return team


class CreateMemberSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=150)
    username = serializers.RegexField(
        r"^[A-Za-z0-9_.-]{3,150}$",
        required=False,
        allow_blank=True,
        error_messages={"invalid": "Chỉ gồm chữ không dấu, số và . _ - (ít nhất 3 ký tự)."},
    )
    email = serializers.EmailField(required=False, allow_blank=True)
    roles = serializers.ListField(
        child=serializers.ChoiceField(choices=GRANTABLE_ROLES),
        allow_empty=False,
        error_messages={"empty": "Chọn ít nhất một vai trò."},
    )
    team = ProjectScopedPrimaryKeyRelatedField(
        Team.objects.all(),
        required=False,
        allow_null=True,
        does_not_exist="Team không thuộc organization này.",
    )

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
            raise serializers.ValidationError("Team không thuộc organization này.")
        return team


def _project_member(project, user_id):
    parsed_user_id = _parse_user_pk(user_id)
    user = User.objects.filter(pk=parsed_user_id, role_assignments__project=project).distinct().first()
    if user is None:
        raise NotFound("Người này không thuộc dự án.")
    return user


def _ensure_credential_target_manageable(actor, project, target):
    if actor.is_superuser:
        return
    if target.is_superuser or target.is_staff:
        raise ValidationError("Không thao tác mật khẩu của tài khoản quản trị hệ thống.")
    if target.role_assignments.filter(role=Role.PROJECT_MANAGER).exists():
        raise ValidationError("Không thao tác mật khẩu của Project Manager.")
    if target.role_assignments.exclude(project=project).exists():
        raise ValidationError("Thành viên thuộc nhiều organization — liên hệ quản trị viên hệ thống.")


class MemberCredentialView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/members/{user_id}/credential/ — PM xem tài khoản + mật khẩu tạm của thành viên.

    status: "initial" (còn mật khẩu tạm) | "changed" (người dùng đã tự đổi / tài khoản tạo trước đó)
            | "unreadable" (không giải mã được, vd. đã đổi SECRET_KEY → cấp lại).
    Mỗi lần xem mật khẩu đều ghi lịch sử.
    """

    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def get(self, request, project_id, user_id):
        user = _project_member(self.project, user_id)
        _ensure_credential_target_manageable(request.user, self.project, user)
        encrypted = user.initial_password_encrypted
        password = credentials.decrypt(encrypted) if encrypted else None
        state = "initial" if password else ("unreadable" if encrypted else "changed")
        if password:
            ActivityLog.record(project=self.project, actor=request.user, action="member.view_password", target=user)
        response = Response({"username": user.username, "password": password, "status": state})
        response["Cache-Control"] = "no-store"
        return response


class MemberResetPasswordView(ProjectScopedViewMixin, APIView):
    """POST /api/projects/{id}/members/{user_id}/reset-password/ — cấp lại mật khẩu tạm.

    ĐỀ XUẤT: PM không cấp lại được cho PM khác (kể cả ở organization khác) và cho chính mình.
    """

    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def post(self, request, project_id, user_id):
        parsed_user_id = _parse_user_pk(user_id)
        with transaction.atomic():
            user = User.objects.select_for_update(of=("self",)).filter(pk=parsed_user_id).first()
            if user is None or not RoleAssignment.objects.filter(project=self.project, user=user).exists():
                raise NotFound("Người này không thuộc dự án.")
            if user.pk == request.user.pk:
                raise ValidationError("Tự đổi mật khẩu của mình ở menu tài khoản.")
            _ensure_credential_target_manageable(request.user, self.project, user)
            password = credentials.set_initial_password(user)
            user.token_version += 1
            user.save(update_fields=["password", "initial_password_encrypted", "token_version"])
            ActivityLog.record(project=self.project, actor=request.user, action="member.reset_password", target=user)
        response = Response({"username": user.username, "password": password, "status": "initial"})
        response["Cache-Control"] = "no-store"
        return response


class PermissionMatrixView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/permission-matrix/ — ma trận quyền đang áp dụng (chỉ đọc)."""

    def get(self, request, project_id):
        self.get_project()
        return Response(
            {
                "capabilities": {cap: sorted(roles) for cap, roles in CAPABILITY_ROLES.items()},
                "implied_roles": {Role.PROJECT_MANAGER: [Role.QC2]},
            }
        )


def _set_status(obj, new_status, *, project, actor, action):
    before = obj.status
    if before == DataStatus.DELIVERED:
        raise ValidationError("Đã bàn giao, không thể thay đổi trạng thái.")
    if before == new_status:
        raise ValidationError(f"Đối tượng đã ở trạng thái {new_status}.")
    obj.status = new_status
    obj.save(update_fields=["status"])
    ActivityLog.record(
        project=project, actor=actor, action=action, target=obj, before={"status": before}, after={"status": new_status}
    )


class DatasetViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """ "Project" (CVAT project) của organization. Không tạo trên VanoHub: tạo trên CVAT rồi đồng bộ về."""

    serializer_class = DatasetSerializer
    required_capabilities = {"list": Cap.VIEW_JOBS, "retrieve": Cap.VIEW_JOBS, "*": Cap.MANAGE_DATA}

    def list(self, request, *args, **kwargs):
        sync_if_stale(self.project, request.user)
        return super().list(request, *args, **kwargs)

    def get_queryset(self):
        queryset = (
            Dataset.objects.filter(project=self.project)
            .annotate(
                task_count=Count("batches", distinct=True),
                job_count=Count("jobs", distinct=True),
                done_count=Count(
                    "jobs", filter=Q(jobs__status__in=[JobStatus.APPROVED, JobStatus.DELIVERED]), distinct=True
                ),
                delivered_count=Count("jobs", filter=Q(jobs__status=JobStatus.DELIVERED), distinct=True),
            )
            .order_by("deadline", "name")
        )
        status_filter = self.request.query_params.get("status")
        if status_filter:
            queryset = queryset.filter(status=status_filter)
        search = self.request.query_params.get("search")
        if search:
            queryset = queryset.filter(name__icontains=search)
        return queryset

    @action(detail=True)
    def labels(self, request, project_id, pk=None):
        """Bộ nhãn của CVAT project (đặt trên CVAT) — chỉ đọc."""
        dataset = self.get_object()
        if not dataset.cvat_project_id:
            return Response({"labels": [], "detail": "Project này không gắn CVAT."})
        try:
            return Response({"labels": dataset_labels(dataset)})
        except CvatError as exc:
            return Response({"labels": [], "detail": sanitize_cvat_gateway_error(exc)})

    @action(detail=True, methods=["post"])
    def lock(self, request, project_id, pk=None):
        dataset = self.get_object()
        _set_status(dataset, DataStatus.LOCKED, project=self.project, actor=request.user, action="dataset.lock")
        return Response(self.get_serializer(self.get_object()).data)

    @action(detail=True, methods=["post"])
    def unlock(self, request, project_id, pk=None):
        dataset = self.get_object()
        _set_status(dataset, DataStatus.ACTIVE, project=self.project, actor=request.user, action="dataset.unlock")
        return Response(self.get_serializer(self.get_object()).data)


class SyncCvatSerializer(serializers.Serializer):
    count_objects = serializers.BooleanField(required=False, default=False)


class ProjectCvatSyncView(ProjectScopedViewMixin, APIView):
    """POST /api/projects/{id}/cvat-sync/ {"count_objects": bool} — kéo project / task / job của organization từ CVAT."""

    required_capabilities = {"*": Cap.MANAGE_DATA}

    def post(self, request, project_id):
        try:
            result = sync_organization(
                self.project, request.user, count_objects=bool(request.data.get("count_objects"))
            )
        except CvatError as exc:
            return Response({"detail": sanitize_cvat_gateway_error(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(result)


class ProjectMyCvatSyncView(ProjectScopedViewMixin, APIView):
    """POST /api/projects/{id}/my/cvat-sync/ {"count_objects": bool} — làm mới các batch có job của người gọi từ CVAT."""

    required_capabilities = {"*": Cap.VIEW_PROJECT}

    def post(self, request, project_id):
        count_objects = validated_dict(SyncCvatSerializer(data=request.data))["count_objects"]
        if not self.project.cvat_org_id:
            raise ValidationError("Organization này chưa gắn với CVAT organization.")
        batches = list(
            Batch.objects.select_related("dataset__project")
            .filter(
                project=self.project,
                status=DataStatus.ACTIVE,
                dataset__status=DataStatus.ACTIVE,
                cvat_task_id__isnull=False,
            )
            .filter(
                Q(jobs__annotator=request.user)
                | Q(jobs__qc1_reviewer=request.user)
                | Q(jobs__audit_samples__auditor=request.user)
                | Q(audits__auditor=request.user)
            )
            .distinct()
            .order_by("id")
        )
        if not batches:
            return Response({"batches": 0, "updated": 0, "total": 0, "missing": 0})

        updated = 0
        total = 0
        missing = 0
        try:
            with CvatClient() as client:
                for batch in batches:
                    try:
                        res = sync_batch(batch, request.user, client=client, count_objects=count_objects)
                        updated += int(res.get("updated", 0))
                        total += int(res.get("total", 0))
                    except CvatNotFoundError:
                        missing += 1
        except CvatError as exc:
            return Response({"detail": sanitize_cvat_gateway_error(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response({"batches": len(batches), "updated": updated, "total": total, "missing": missing})


class BatchViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """ "Task" (CVAT task). Không tạo trên VanoHub — đồng bộ từ CVAT. PM đặt team, ngày giao, hạn, tự khoá job quá hạn."""

    serializer_class = BatchSerializer
    required_capabilities = {
        "list": [Cap.VIEW_JOBS, Cap.MANAGE_AUDITS],
        "retrieve": Cap.VIEW_JOBS,
        "*": Cap.MANAGE_DATA,
    }

    def list(self, request, *args, **kwargs):
        sync_if_stale(self.project, request.user)
        return super().list(request, *args, **kwargs)

    def get_queryset(self):
        done = [JobStatus.APPROVED, JobStatus.DELIVERED]
        queryset = (
            Batch.objects.filter(project=self.project)
            .select_related("team", "dataset")
            .annotate(
                job_count=Count("jobs"),
                done_count=Count("jobs", filter=Q(jobs__status__in=done)),
                pending_qc2_count=Count("jobs", filter=Q(jobs__status=JobStatus.PENDING_QC2)),
                escalated_count=Count("jobs", filter=Q(jobs__is_escalated=True)),
                overdue_count=Count(
                    "jobs", filter=Q(jobs__deadline__lt=timezone.now(), jobs__status__in=OPEN_STATUSES)
                ),
                in_progress_count=Count("jobs", filter=Q(jobs__status__in=OPEN_STATUSES)),
            )
            .order_by("deadline", "dataset__name", "name")
        )
        params = self.request.query_params
        if params.get("dataset"):
            queryset = queryset.filter(dataset_id=params["dataset"])
        if params.get("status"):
            queryset = queryset.filter(status=params["status"])
        if params.get("search"):
            queryset = queryset.filter(name__icontains=params["search"])
        return queryset

    def perform_update(self, serializer):
        # UpdateModelMixin.update luôn tạo serializer với instance = get_object().
        instance = cast(Batch, serializer.instance)
        before_deadline = instance.deadline
        before_team = instance.team
        extra = {}
        data = serializer.validated_data
        if "team" in data and data["team"] != before_team:
            # Đổi team: PM chọn ngày giao thì dùng ngày đó, không chọn thì lấy hôm nay. Bỏ team → xoá ngày giao.
            if not data["team"]:
                extra["assigned_at"] = None
            elif not data.get("assigned_at"):
                extra["assigned_at"] = timezone.now()
        batch = serializer.save(**extra)
        if batch.deadline != before_deadline:
            # Deadline đặt theo task → job của task nhận theo (job đã xong thì không đổi).
            batch.jobs.exclude(status__in=[JobStatus.APPROVED, JobStatus.DELIVERED]).update(deadline=batch.deadline)
        if batch.team_id != (before_team and before_team.id):
            ActivityLog.record(
                project=self.project,
                actor=self.request.user,
                action="batch.assign_team",
                target=batch,
                before={"team": before_team and before_team.name},
                after={"team": batch.team and batch.team.name},
            )
        if batch.deadline != before_deadline:
            ActivityLog.record(
                project=self.project,
                actor=self.request.user,
                action="batch.deadline",
                target=batch,
                before={"deadline": before_deadline and before_deadline.isoformat()},
                after={"deadline": batch.deadline and batch.deadline.isoformat()},
            )

    @action(detail=True, methods=["post"])
    def lock(self, request, project_id, pk=None):
        _set_status(self.get_object(), DataStatus.LOCKED, project=self.project, actor=request.user, action="batch.lock")
        return Response(self.get_serializer(self.get_object()).data)

    @action(detail=True, methods=["post"])
    def unlock(self, request, project_id, pk=None):
        _set_status(
            self.get_object(), DataStatus.ACTIVE, project=self.project, actor=request.user, action="batch.unlock"
        )
        return Response(self.get_serializer(self.get_object()).data)


class DeliveryViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """Bàn giao theo batch. Điều kiện (ĐỀ XUẤT, L4 bỏ qua): mọi job của batch đã ở trạng thái Đã duyệt."""

    serializer_class = DeliverySerializer
    required_capabilities = {"list": [Cap.MANAGE_DELIVERY, Cap.VIEW_DASHBOARD], "*": Cap.MANAGE_DELIVERY}

    def get_queryset(self):
        return Delivery.objects.filter(project=self.project).select_related("batch", "delivered_by")

    @action(detail=False)
    def candidates(self, request, project_id):
        """Các batch chưa bàn giao + mức độ sẵn sàng."""
        batches = (
            Batch.objects.filter(project=self.project)
            .exclude(status=DataStatus.DELIVERED)
            .annotate(
                job_count=Count("jobs"),
                approved_count=Count("jobs", filter=Q(jobs__status=JobStatus.APPROVED)),
                open_audits=Count("audits", filter=Q(audits__status="in_progress"), distinct=True),
            )
        )
        return Response(
            [
                {
                    "batch": b.id,
                    "batch_name": b.name,
                    "job_count": b.job_count,
                    "approved_count": b.approved_count,
                    "open_audits": b.open_audits,
                    "ready": b.job_count > 0 and b.approved_count == b.job_count and b.open_audits == 0,
                }
                for b in cast("Iterable[_DeliveryCandidateRow]", batches)
            ]
        )

    def perform_create(self, serializer):
        batch = serializer.validated_data["batch"]
        jobs = batch.jobs.all()
        if batch.status == DataStatus.DELIVERED:
            raise ValidationError("Batch đã được bàn giao.")
        if not jobs.exists() or jobs.exclude(status=JobStatus.APPROVED).exists():
            raise ValidationError("Chỉ bàn giao được khi mọi job trong batch đã ở trạng thái Đã duyệt.")
        if AuditSample.objects.filter(audit__batch=batch, result=AuditSample.Result.PENDING).exists():
            raise ValidationError("Task còn lượt QC2 chưa kiểm.")
        with transaction.atomic():
            delivery = serializer.save(project=self.project, delivered_by=self.request.user)
            jobs.update(status=JobStatus.DELIVERED)
            batch.status = DataStatus.DELIVERED
            batch.save(update_fields=["status"])
            # Bàn giao xong → chốt các đợt QC2 của task.
            batch.audits.filter(status="in_progress").update(status="completed", completed_at=timezone.now())
            ActivityLog.record(
                project=self.project,
                actor=self.request.user,
                action="batch.deliver",
                target=batch,
                after={"delivery": delivery.id, "jobs": jobs.count()},
            )

    def perform_update(self, serializer):
        # Sau khi bàn giao chỉ cho sửa ghi chú và phản hồi khách hàng.
        allowed = {"note", "client_feedback"}
        extra = set(serializer.validated_data) - allowed
        if extra:
            raise ValidationError(f"Không được sửa: {', '.join(sorted(extra))}")
        serializer.save()


class ActivityLogViewSet(ProjectScopedViewMixin, viewsets.ReadOnlyModelViewSet):
    serializer_class = ActivityLogSerializer
    pagination_class = StandardPagination
    required_capabilities = {"*": Cap.VIEW_ACTIVITY}

    def get_queryset(self):
        queryset = ActivityLog.objects.filter(project=self.project).select_related("actor")
        params = self.request.query_params
        if params.get("actor"):
            queryset = queryset.filter(actor_id=params["actor"])
        if params.get("action"):
            queryset = queryset.filter(action__startswith=params["action"])
        if params.get("date_from") and parse_date(params["date_from"]):
            queryset = queryset.filter(created_at__date__gte=parse_date(params["date_from"]))
        if params.get("date_to") and parse_date(params["date_to"]):
            queryset = queryset.filter(created_at__date__lte=parse_date(params["date_to"]))
        return queryset


class AnnouncementViewSet(
    ProjectScopedViewMixin, mixins.ListModelMixin, mixins.CreateModelMixin, viewsets.GenericViewSet
):
    """PM gửi thông báo; mọi người trong dự án đọc thông báo dành cho vai trò/team của mình."""

    serializer_class = AnnouncementSerializer
    required_capabilities = {"list": Cap.VIEW_PROJECT, "*": Cap.SEND_ANNOUNCEMENT}

    def get_queryset(self):  # pyright: ignore[reportIncompatibleMethodOverride]  # non-PM branch returns a role/team-filtered list (target_roles is a JSON list); ListModelMixin only iterates/paginates it
        queryset = Announcement.objects.filter(project=self.project).select_related("sender", "target_team")
        if self.has_cap(Cap.SEND_ANNOUNCEMENT):
            return queryset
        user = self.request.user
        my_roles = expand_roles(
            RoleAssignment.objects.filter(user=user, project=self.project).values_list("role", flat=True)
        )
        my_team_ids = set(
            TeamMember.objects.filter(user=user, team__project=self.project).values_list("team_id", flat=True)
        )
        return [
            a
            for a in queryset
            if (not a.target_roles or set(a.target_roles) & my_roles)
            and (a.target_team_id is None or a.target_team_id in my_team_ids)
        ]

    def perform_create(self, serializer):
        announcement = serializer.save(project=self.project, sender=self.request.user)
        ActivityLog.record(
            project=self.project,
            actor=self.request.user,
            action="announcement.send",
            target=announcement,
            after={"roles": announcement.target_roles},
        )


class GuidelineViewSet(ProjectScopedViewMixin, mixins.ListModelMixin, mixins.CreateModelMixin, viewsets.GenericViewSet):
    """Mỗi lần lưu tạo phiên bản mới; không sửa phiên bản cũ → giữ được lịch sử."""

    serializer_class = GuidelineSerializer
    required_capabilities = {"list": Cap.VIEW_GUIDELINES, "*": Cap.MANAGE_QUALITY_CATALOG}

    def get_queryset(self):
        return Guideline.objects.filter(project=self.project).select_related("created_by")

    def perform_create(self, serializer):
        with transaction.atomic():
            # Khoá dòng Project để hai người lưu cùng lúc không tạo trùng số phiên bản.
            Project.objects.select_for_update().get(pk=self.project.pk)
            last = Guideline.objects.filter(project=self.project).aggregate(v=Max("version"))["v"]
            guideline = serializer.save(project=self.project, created_by=self.request.user, version=(last or 0) + 1)
        ActivityLog.record(
            project=self.project,
            actor=self.request.user,
            action="guideline.publish",
            target=guideline,
            after={"version": guideline.version},
        )
