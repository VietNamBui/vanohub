from typing import Any

from django.conf import settings
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Q
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts import credentials
from accounts.datetime_utils import parse_int_param
from accounts.models import Role, RoleAssignment, User, expand_roles
from accounts.permissions import Cap, ProjectScopedViewMixin
from accounts.serializers import UserBriefSerializer
from accounts.validation import validated_dict
from cvat_integration.assignee import schedule_assignee_push
from cvat_integration.membership import ensure_org_members
from jobs.models import OPEN_STATUSES, STAGE_STATUSES, Job
from quality.models import Audit, AuditSample
from teams.models import Team, TeamMember

from ..models import (
    ActivityLog,
)
from ..serializers import (
    AddExistingMemberSerializer,
    AddMemberRoleSerializer,
    CreateMemberSerializer,
)
from ..services import member_row, member_rows, release_member_jobs

# PM gán / gỡ được các vai trò trong organization, trừ PM (PM lấy từ Owner / Maintainer của CVAT organization).
# Vai trò ngầm định (PM → QC2) đã có thì không gán lại.
GRANTABLE_ROLES = [Role.QC2, Role.QC1, Role.ANNOTATOR]
USER_SEARCH_LIMIT = 500


class UserSearchThrottle(ScopedRateThrottle):
    scope = "user_search"


@extend_schema(request=CreateMemberSerializer, responses={200: OpenApiTypes.OBJECT, 201: OpenApiTypes.OBJECT})
class ProjectMembersView(ProjectScopedViewMixin, APIView):
    """GET  /api/projects/{id}/members/ — người trong organization, vai trò, team, KPI & số job đang giữ.
    POST /api/projects/{id}/members/ — thêm tài khoản có sẵn (`{"user": id, ...}`) hoặc tạo tài khoản mới.
    """

    required_capabilities = {"post": Cap.MANAGE_TEAM, "*": Cap.VIEW_PROJECT}

    def get(self, request, project_id):
        return Response(
            member_rows(
                self.project,
                role=request.query_params.get("role"),
                include_password_flag=self.has_cap(Cap.MANAGE_TEAM),
            )
        )

    def _add_existing(self, request):
        data = validated_dict(AddExistingMemberSerializer(data=request.data, context={"project": self.project}))
        target_user: User = data["user"]
        team_obj: Team | None = data.get("team")
        with transaction.atomic():
            locked_user = User.objects.select_for_update().filter(pk=target_user.pk, is_active=True).first()
            if locked_user is None:
                raise ValidationError({"user": "Tài khoản không tồn tại hoặc đã ngừng hoạt động."})
            if RoleAssignment.objects.filter(project=self.project, user=locked_user).exists():
                raise ValidationError({"user": "Người này đã ở trong organization."})
            team = None
            if team_obj is not None:
                team = Team.objects.select_for_update().filter(pk=team_obj.pk, project=self.project).first()
                if team is None:
                    raise ValidationError({"team": "Team không thuộc organization này."})
            RoleAssignment.objects.bulk_create(
                [
                    RoleAssignment(user=locked_user, role=role, project=self.project, granted_by=request.user)
                    for role in data["roles"]
                ]
            )
            if team is not None:
                TeamMember.objects.filter(user=locked_user, team__project=self.project).delete()
                TeamMember.objects.create(team=team, user=locked_user)
            ActivityLog.record(
                project=self.project,
                actor=request.user,
                action="member.add_role",
                target=locked_user,
                after={"roles": data["roles"], "team": team.name if team else None},
            )
        row = member_row(self.project, locked_user.pk)
        row["cvat_membership"] = ensure_org_members(self.project, [locked_user], actor=request.user)
        return Response(row, status=status.HTTP_201_CREATED)

    def post(self, request, project_id):
        if isinstance(request.data, dict) and request.data.get("user") is not None:
            return self._add_existing(request)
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
        cvat_membership = ensure_org_members(self.project, [user], actor=request.user)
        response = Response(
            {
                "user": UserBriefSerializer(user).data,
                "username": user.username,
                "password": password,
                "roles": sorted(expand_roles(data["roles"])),
                "team": {"id": team.id, "name": team.name} if team else None,
                "cvat_membership": cvat_membership,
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


@extend_schema(request=OpenApiTypes.OBJECT, responses={200: OpenApiTypes.OBJECT})
class ProjectMemberDetailView(ProjectScopedViewMixin, APIView):
    """PATCH  /api/projects/{id}/members/{user_id}/ — đổi vị trí (roles) và team.
    DELETE /api/projects/{id}/members/{user_id}/ — xoá khỏi organization, trả job chưa xong về Chưa giao.
    """

    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def patch(self, request, project_id, user_id):
        project = self.project
        parsed_user_id = _parse_user_pk(user_id)
        if not isinstance(request.data, dict):
            raise ValidationError({"detail": "Dữ liệu yêu cầu không hợp lệ."})
        with transaction.atomic():
            user = _lock_member_work_and_user(project, parsed_user_id)
            if user is None:
                raise NotFound("Người này không thuộc organization.")
            current = set(RoleAssignment.objects.filter(project=project, user=user).values_list("role", flat=True))
            if not current:
                raise NotFound("Người này không thuộc organization.")
            removed: set[str] = set()
            added: set[str] = set()
            if "roles" in request.data:
                raw_wanted = request.data.get("roles")
                if not isinstance(raw_wanted, list):
                    raise ValidationError({"roles": "Danh sách vị trí không hợp lệ."})
                invalid = [str(r) for r in raw_wanted if r not in GRANTABLE_ROLES]
                if invalid:
                    raise ValidationError({"roles": f"Không gán được: {', '.join(invalid)}."})
                wanted = set(raw_wanted)
                keep_pm = current & {Role.PROJECT_MANAGER}
                if not wanted and not keep_pm:
                    raise ValidationError({"roles": "Chọn ít nhất một vị trí."})
                removed = (current - keep_pm) - wanted
                for role in sorted(removed):
                    reason = _role_removal_blocker(project, user, role)
                    if reason:
                        raise ValidationError({"roles": f"Không gỡ được {Role(role).label}: {reason}"})
                if removed:
                    RoleAssignment.objects.filter(project=project, user=user, role__in=removed).delete()
                    user.token_version += 1
                    user.save(update_fields=["token_version"])
                added = wanted - current
                if added:
                    RoleAssignment.objects.bulk_create(
                        [
                            RoleAssignment(user=user, role=role, project=project, granted_by=request.user)
                            for role in sorted(added)
                        ]
                    )
            if "team" in request.data:
                team_id = request.data.get("team")
                team = None
                if team_id is not None:
                    parsed_team = parse_int_param(team_id, "team")
                    team = Team.objects.select_for_update().filter(pk=parsed_team, project=project).first()
                    if team is None:
                        raise ValidationError({"team": "Team không thuộc organization này."})
                current_team = (
                    TeamMember.objects.select_for_update(of=("self",))
                    .filter(user=user, team__project=project)
                    .select_related("team")
                    .first()
                )
                if team and current_team and current_team.team_id != team.id:
                    raise ValidationError(
                        {
                            "team": (
                                f"{user.get_full_name() or user.username} đang ở {current_team.team.name}. "
                                f"Gỡ khỏi {current_team.team.name} trước rồi mới thêm vào team khác."
                            )
                        }
                    )
                if team is None:
                    if current_team is not None:
                        current_team.delete()
                        ActivityLog.record(
                            project=project,
                            actor=request.user,
                            action="team.remove_member",
                            target=current_team.team,
                            before={"user": user.username},
                        )
                elif current_team is None:
                    TeamMember.objects.create(team=team, user=user)
                    ActivityLog.record(
                        project=project,
                        actor=request.user,
                        action="team.add_member",
                        target=team,
                        after={"user": user.username},
                    )
            if added:
                ActivityLog.record(
                    project=project,
                    actor=request.user,
                    action="member.add_role",
                    target=user,
                    before={"roles": sorted(current)},
                    after={"roles": sorted((current - removed) | added)},
                )
            elif removed:
                ActivityLog.record(
                    project=project,
                    actor=request.user,
                    action="member.remove_role",
                    target=user,
                    before={"roles": sorted(current)},
                    after={"roles": sorted((current - removed) | added)},
                )
        return Response(member_row(project, user.pk))

    def delete(self, request, project_id, user_id):
        project = self.project
        parsed_user_id = _parse_user_pk(user_id)
        with transaction.atomic():
            user = _lock_member_work_and_user(project, parsed_user_id)
            if user is None:
                raise NotFound("Người này không thuộc organization.")
            current = set(RoleAssignment.objects.filter(project=project, user=user).values_list("role", flat=True))
            if not current:
                raise NotFound("Người này không thuộc organization.")
            if user.pk == request.user.pk:
                raise ValidationError("Không tự xoá mình khỏi organization.")
            if (user.is_superuser or user.is_staff) and not getattr(request.user, "is_superuser", False):
                raise ValidationError("Không xoá được tài khoản quản trị hệ thống.")
            if Role.PROJECT_MANAGER in current:
                raise ValidationError("Không xoá được Project Manager (quản lý trên CVAT organization).")
            released = release_member_jobs(project, user)
            RoleAssignment.objects.filter(project=project, user=user).delete()
            TeamMember.objects.filter(user=user, team__project=project).delete()
            user.token_version += 1
            user.save(update_fields=["token_version"])
            ActivityLog.record(
                project=project,
                actor=request.user,
                action="member.offboard",
                target=user,
                before={"roles": sorted(current)},
                after={"released_jobs": len(released)},
            )
            if released:
                schedule_assignee_push(released)
        return Response({"released_jobs": len(released)})


@extend_schema(request=None, responses={200: OpenApiTypes.OBJECT})
class RemindCvatLinkView(ProjectScopedViewMixin, APIView):
    """POST /api/projects/{id}/members/{user_id}/remind-cvat/ — gửi email nhắc thành viên liên kết CVAT."""

    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def post(self, request, project_id, user_id):
        user = _project_member(self.project, user_id)
        if hasattr(user, "cvat_account"):
            raise ValidationError("Người này đã liên kết CVAT.")
        if not user.email:
            raise ValidationError("Người này chưa có email — nhắc trực tiếp hoặc thêm email cho tài khoản.")
        frontend_base = str(getattr(settings, "FRONTEND_URL", "http://localhost:5173")).rstrip("/")
        link = f"{frontend_base}/projects/{self.project.id}/settings?tab=cvat"
        send_mail(
            subject=f"[VanoHub] Liên kết tài khoản CVAT — {self.project.name}",
            message=(
                f"Chào {user.get_full_name() or user.username},\n\n"
                f"PM {request.user.get_full_name() or request.user.username} nhắc bạn liên kết tài khoản CVAT "
                f"để nhận job trong organization {self.project.name}.\n\n"
                f"Mở {link} → Cài đặt → Liên kết CVAT, dán Access Token tạo trong CVAT "
                f"(Profile → Security → Create API Token).\n"
            ),
            from_email=getattr(settings, "DEFAULT_FROM_EMAIL", None),
            recipient_list=[user.email],
        )
        return Response({"sent_to": user.email})


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class UserSearchView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/user-search/?q= — tìm tài khoản VanoHub đang hoạt động."""

    throttle_classes = [UserSearchThrottle]
    required_capabilities = {"*": Cap.MANAGE_TEAM}

    def get(self, request, project_id):
        term = (request.query_params.get("q") or "").strip()
        members = set(RoleAssignment.objects.filter(project=self.project).values_list("user_id", flat=True))
        users = User.objects.filter(is_active=True, is_superuser=False)
        if term:
            users = users.filter(
                Q(username__icontains=term)
                | Q(email__icontains=term)
                | Q(first_name__icontains=term)
                | Q(last_name__icontains=term)
            )
        return Response(
            [
                {**UserBriefSerializer(u).data, "email": u.email, "is_member": u.pk in members}
                for u in users.order_by("username")[:USER_SEARCH_LIMIT]
            ]
        )
