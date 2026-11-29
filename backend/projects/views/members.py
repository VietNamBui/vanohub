from collections import defaultdict
from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts import credentials
from accounts.datetime_utils import parse_int_param
from accounts.models import Role, RoleAssignment, User, expand_roles
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.serializers import UserBriefSerializer
from accounts.validation import validated_dict
from jobs.models import OPEN_STATUSES, STAGE_STATUSES, Job
from quality.models import Audit, AuditSample
from teams.models import Team, TeamMember

from ..models import (
    ActivityLog,
)
from ..serializers import (
    AddMemberRoleSerializer,
    CreateMemberSerializer,
)

# PM gán / gỡ được các vai trò trong organization, trừ PM (PM lấy từ Owner / Maintainer của CVAT organization).
# Vai trò ngầm định (PM → QC2) đã có thì không gán lại.
GRANTABLE_ROLES = [Role.QC2, Role.QC1, Role.ANNOTATOR]


@extend_schema(request=CreateMemberSerializer, responses={200: OpenApiTypes.OBJECT, 201: OpenApiTypes.OBJECT})
class ProjectMembersView(ProjectScopedViewMixin, APIView):
    """GET  /api/projects/{id}/members/ — người trong organization, vai trò, team, số job đang giữ.
    POST /api/projects/{id}/members/ — PM tạo tài khoản mới cho thành viên (hệ thống sinh mật khẩu tạm).
    """

    required_capabilities = {"post": Cap.MANAGE_TEAM, "*": Cap.VIEW_PROJECT}

    def get(self, request, project_id):
        project = self.project
        roles: dict[int, set[str]] = defaultdict(set)
        users: dict[int, User] = {}
        for a in RoleAssignment.objects.filter(project=project).select_related("user__cvat_account"):
            roles[a.user_id].add(a.role)
            users[a.user_id] = a.user
        teams = {
            m.user_id: {"id": m.team_id, "name": m.team.name}
            for m in TeamMember.objects.filter(team__project=project).select_related("team")
        }
        active = dict(
            project.jobs.filter(status__in=OPEN_STATUSES, annotator__isnull=False)
            .values_list("annotator")
            .annotate(n=Count("id"))
        )
        can_manage_team = self.has_cap(Cap.MANAGE_TEAM)
        data = [
            {
                "user": UserBriefSerializer(user).data,
                "roles": sorted(expand_roles(roles[uid])),
                "direct_roles": sorted(roles[uid]),
                "team": teams.get(uid),
                "active_jobs": active.get(uid, 0),
                "cvat_linked": hasattr(user, "cvat_account"),
                "cvat_username": user.cvat_account.cvat_username if hasattr(user, "cvat_account") else None,
                "has_initial_password": bool(user.initial_password_encrypted) if can_manage_team else False,
            }
            for uid, user in sorted(users.items(), key=lambda kv: kv[1].username)
        ]
        role = request.query_params.get("role")
        if role:
            data = [m for m in data if role in m["roles"]]
        return Response(data)

    def post(self, request, project_id):
        data = validated_dict(CreateMemberSerializer(data=request.data, context={"project": self.project}))
        explicit_username = (data.get("username") or "").strip()
        team_obj = data.get("team")
        with transaction.atomic():
            team = None
            if team_obj is not None:
                team = Team.objects.select_for_update().filter(pk=team_obj.pk, project=self.project).first()
                if team is None:
                    raise ValidationError({"team": "Team không thuộc organization này."})

            user: User | None = None
            password = ""
            if explicit_username:
                user_candidate = User(
                    username=explicit_username,
                    first_name=data["full_name"],
                    email=data.get("email", ""),
                )
                password = credentials.set_initial_password(user_candidate)
                try:
                    with transaction.atomic():
                        user_candidate.save()
                    user = user_candidate
                except IntegrityError as exc:
                    raise ValidationError({"username": "Tên tài khoản đã tồn tại."}) from exc
            else:
                for _ in range(10):
                    candidate = credentials.unique_username(data["full_name"], User)
                    user_try = User(
                        username=candidate,
                        first_name=data["full_name"],
                        email=data.get("email", ""),
                    )
                    password_try = credentials.set_initial_password(user_try)
                    try:
                        with transaction.atomic():
                            user_try.save()
                        user = user_try
                        password = password_try
                        break
                    except IntegrityError:
                        continue
                if user is None:
                    raise ValidationError(
                        {"username": "Không thể tạo tên tài khoản duy nhất, vui lòng nhập thủ công."}
                    )

            try:
                with transaction.atomic():
                    RoleAssignment.objects.bulk_create([
                        RoleAssignment(user=user, role=role, project=self.project, granted_by=request.user)
                        for role in data["roles"]
                    ])
                    if team is not None:
                        TeamMember.objects.create(team=team, user=user)
            except IntegrityError as exc:
                raise ValidationError("Dữ liệu thành viên xung đột với bản ghi hiện có.") from exc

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


def _roles_payload(user_id: int, direct: set[str]) -> dict[str, Any]:
    return {"user": user_id, "roles": sorted(expand_roles(direct)), "direct_roles": sorted(direct)}


def _parse_user_pk(user_id: Any) -> int:
    try:
        return parse_int_param(user_id, "user_id")
    except ValidationError as exc:
        raise NotFound("Người này không thuộc organization.") from exc


@extend_schema(request=AddMemberRoleSerializer, responses={200: OpenApiTypes.OBJECT})
class ProjectMemberRolesView(ProjectScopedViewMixin, APIView):
    """POST /api/projects/{id}/members/{user_id}/roles/ {"role": "qc1"} — gán thêm vai trò cho thành viên."""

    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def post(self, request, project_id, user_id):
        project = self.project
        parsed_user_id = _parse_user_pk(user_id)
        try:
            with transaction.atomic():
                user = User.objects.select_for_update().filter(pk=parsed_user_id).first()
                if user is None:
                    raise NotFound("Người này không thuộc organization.")
                current = set(
                    RoleAssignment.objects.filter(project=project, user=user).values_list("role", flat=True)
                )
                if not current:
                    raise NotFound("Người này không thuộc organization.")
                role = validated_dict(AddMemberRoleSerializer(data=request.data))["role"]
                if role in expand_roles(current):
                    raise ValidationError({"role": "Người này đã có vai trò này."})
                RoleAssignment.objects.create(project=project, user=user, role=role, granted_by=request.user)
                ActivityLog.record(
                    project=project,
                    actor=request.user,
                    action="member.add_role",
                    target=user,
                    after={"role": role},
                )
        except IntegrityError as exc:
            raise ValidationError({"role": "Người này đã có vai trò này."}) from exc
        return Response(_roles_payload(parsed_user_id, current | {role}), status=status.HTTP_201_CREATED)


def _lock_member_work_and_user(project: Any, user_id: int) -> User | None:
    """Khoá theo thứ tự chuẩn AuditSample → Job → User trước khi gỡ vai trò / offboard."""
    list(
        AuditSample.objects.select_for_update(of=("self",))
        .filter(
            audit__project=project,
            audit__status=Audit.Status.IN_PROGRESS,
            auditor_id=user_id,
            result=AuditSample.Result.PENDING,
        )
        .order_by("id")
        .values_list("id", flat=True)
    )
    list(
        Job.objects.select_for_update(of=("self",))
        .filter(project=project, status__in=OPEN_STATUSES)
        .filter(Q(annotator_id=user_id) | Q(qc1_reviewer_id=user_id))
        .order_by("id")
        .values_list("id", flat=True)
    )
    return User.objects.select_for_update(of=("self",)).filter(pk=user_id).first()


def _role_removal_blocker(project, user, role):
    """Lý do KHÔNG được gỡ vai trò (None = gỡ được) — tránh để job / audit mồ côi."""
    if role == Role.QC1 and Job.objects.filter(
        project=project, qc1_reviewer=user, status__in=STAGE_STATUSES["qc1"]
    ).exists():
        return "Đang giữ job ở bước QC1 — giao lại các job đó trước."
    if role == Role.ANNOTATOR and Job.objects.filter(
        project=project, annotator=user, status__in=STAGE_STATUSES["annotation"]
    ).exists():
        return "Đang giữ job đang annotate / rework — giao lại các job đó trước."
    if role == Role.QC2 and AuditSample.objects.filter(
        audit__project=project,
        audit__status=Audit.Status.IN_PROGRESS,
        auditor=user,
        result=AuditSample.Result.PENDING,
    ).exists():
        return "Đang được phân audit mẫu QC2 chưa xong — phân lại mẫu trước."
    return None


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class ProjectMemberRoleDetailView(ProjectScopedViewMixin, APIView):
    """DELETE /api/projects/{id}/members/{user_id}/roles/{role}/ — gỡ một vai trò của thành viên."""

    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def delete(self, request, project_id, user_id, role):
        project = self.project
        parsed_user_id = _parse_user_pk(user_id)
        with transaction.atomic():
            user = _lock_member_work_and_user(project, parsed_user_id)
            if user is None:
                raise NotFound("Người này không thuộc organization.")
            assignments = RoleAssignment.objects.filter(project=project, user=user)
            current = set(assignments.values_list("role", flat=True))
            if not current:
                raise NotFound("Người này không thuộc organization.")
            if role not in GRANTABLE_ROLES:
                raise ValidationError(
                    "Không gỡ được vai trò này (PM lấy từ Owner / Maintainer của CVAT organization)."
                )
            if role not in current:
                if role in expand_roles(current):
                    raise ValidationError("Vai trò này đi kèm vai trò PM — không gỡ riêng được.")
                raise ValidationError("Người này không có vai trò này.")
            if current == {role}:
                raise ValidationError("Phải còn ít nhất một vai trò. Gán vai trò khác trước khi gỡ vai trò này.")
            reason = _role_removal_blocker(project, user, role)
            if reason:
                raise ValidationError(reason)
            deleted, _ = assignments.filter(role=role).delete()
            if deleted == 0:
                raise ValidationError("Người này không có vai trò này.")
            user.token_version += 1
            user.save(update_fields=["token_version"])
            ActivityLog.record(
                project=project,
                actor=request.user,
                action="member.remove_role",
                target=user,
                before={"role": role},
            )
        return Response(_roles_payload(parsed_user_id, current - {role}))


def _project_member(project, user_id):
    parsed_user_id = _parse_user_pk(user_id)
    user = User.objects.filter(pk=parsed_user_id, role_assignments__project=project).distinct().first()
    if user is None:
        raise NotFound("Người này không thuộc organization.")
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


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class MemberCredentialView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/members/{user_id}/credential/ — PM xem tài khoản + mật khẩu tạm của thành viên."""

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


@extend_schema(request=None, responses={200: OpenApiTypes.OBJECT})
class MemberResetPasswordView(ProjectScopedViewMixin, APIView):
    """POST /api/projects/{id}/members/{user_id}/reset-password/ — cấp lại mật khẩu tạm."""

    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def post(self, request, project_id, user_id):
        parsed_user_id = _parse_user_pk(user_id)
        with transaction.atomic():
            user = User.objects.select_for_update().filter(pk=parsed_user_id).first()
            if user is None or not RoleAssignment.objects.filter(project=self.project, user=user).exists():
                raise NotFound("Người này không thuộc organization.")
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


@extend_schema(request=None, responses={200: OpenApiTypes.OBJECT})
class MemberOffboardView(ProjectScopedViewMixin, APIView):
    """POST /api/projects/{id}/members/{user_id}/offboard/ — gỡ thành viên khỏi organization (P4A)."""

    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def post(self, request, project_id, user_id):
        project = self.project
        parsed_user_id = _parse_user_pk(user_id)
        with transaction.atomic():
            user = _lock_member_work_and_user(project, parsed_user_id)
            if user is None:
                raise NotFound("Người này không thuộc organization.")
            assignments = RoleAssignment.objects.filter(project=project, user=user)
            current = set(assignments.values_list("role", flat=True))
            if not current:
                raise NotFound("Người này không thuộc organization.")
            if user.pk == request.user.pk:
                raise ValidationError("Không thể tự gỡ chính mình khỏi organization.")
            if (user.is_superuser or user.is_staff) and not getattr(request.user, "is_superuser", False):
                raise ValidationError("Không thể gỡ tài khoản quản trị hệ thống.")
            if Role.PROJECT_MANAGER in current:
                raise ValidationError(
                    "Không thể gỡ thành viên đang giữ vai trò Project Manager — gỡ quyền PM trước."
                )

            for role in sorted(expand_roles(current)):
                blocker = _role_removal_blocker(project, user, role)
                if blocker:
                    raise ValidationError(blocker)

            removed_roles = sorted(current)
            assignments.delete()
            TeamMember.objects.filter(team__project=project, user=user).delete()

            user.token_version += 1
            deactivated_globally = False
            if (
                not user.is_staff
                and not user.is_superuser
                and not RoleAssignment.objects.filter(user=user).exists()
            ):
                user.is_active = False
                deactivated_globally = True
            user.save(update_fields=["token_version", "is_active"])
            ActivityLog.record(
                project=project,
                actor=request.user,
                action="member.offboard",
                target=user,
                before={"roles": removed_roles},
                after={"deactivated_globally": deactivated_globally},
            )
        return Response({
            "user": user.pk,
            "username": user.username,
            "removed_roles": removed_roles,
            "deactivated_globally": deactivated_globally,
        })
