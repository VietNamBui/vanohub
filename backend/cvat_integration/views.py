import logging
from collections.abc import Mapping
from typing import Any, cast

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils.text import slugify
from django.views.decorators.debug import sensitive_post_parameters
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import status as http_status
from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role, RoleAssignment, User
from projects.models import ActivityLog, Project
from quality.models import seed_default_error_categories

from .assignee import _close_quietly, jobs_held_by, push_assignees
from .client import CvatClient, CvatError, sanitize_cvat_gateway_error
from .membership import ensure_user_in_orgs
from .models import CvatAccount
from .sync import sync_organizations, sync_organizations_quietly

logger = logging.getLogger(__name__)


def _sanitize_cvat_status_error(exc: CvatError) -> str:
    msg = str(exc)
    if "Chưa cấu hình" in msg:
        return "Chưa cấu hình kết nối CVAT trên máy chủ."
    if "xác thực" in msg:
        return "CVAT từ chối xác thực tài khoản hệ thống."
    return "Không kết nối được tới máy chủ CVAT."


@extend_schema(responses={200: OpenApiTypes.OBJECT})
@api_view(["GET"])
def status(request: Request) -> Response:
    """GET /api/cvat/status/ — kiểm tra VanoHub có gọi được CVAT không (không trả thông tin bí mật)."""
    client: Any = None
    try:
        client = CvatClient(timeout=5)
        about = client.about()
        return Response({"connected": True, "url": settings.CVAT_PUBLIC_URL, "version": about.get("version")})
    except CvatError as exc:
        logger.warning("CVAT status check failed: %s", exc)
        return Response(
            {
                "connected": False,
                "url": settings.CVAT_PUBLIC_URL,
                "detail": _sanitize_cvat_status_error(exc),
            }
        )
    finally:
        if client is not None:
            _close_quietly(client)


def _link_state(user: User, sync: dict[str, Any] | None = None) -> dict[str, Any]:
    account = CvatAccount.objects.filter(user=user).first()
    data: dict[str, Any] = {
        "linked": account is not None,
        "cvat_user_id": account.cvat_user_id if account else None,
        "cvat_username": account.cvat_username if account else None,
        "linked_at": account.linked_at if account else None,
        "cvat_url": settings.CVAT_PUBLIC_URL,
        "jobs_held": jobs_held_by(user).count(),
    }
    if sync is not None:
        data["sync"] = sync
    return data


def _sync_held_jobs(user: User) -> dict[str, Any]:
    """Đẩy assignee cho các job user đang giữ. Lỗi CVAT không chặn việc liên kết, chỉ báo lại."""
    result = push_assignees(jobs_held_by(user), raise_on_error=False)
    messages = [*result["warnings"], *result.get("errors", [])]
    return {"pushed": result["pushed"], "error": "; ".join(messages) or None}


def _log(user: User, action: str, **extra: Any) -> None:
    """Ghi lịch sử vào mọi dự án user tham gia (ActivityLog gắn theo dự án)."""
    projects = {a.project for a in user.role_assignments.select_related("project")}
    for project in projects:
        ActivityLog.record(project=project, actor=user, action=action, target=user, after=extra or None)


@sensitive_post_parameters("token")
@extend_schema(request=OpenApiTypes.OBJECT, responses={200: OpenApiTypes.OBJECT})
@api_view(["GET", "POST", "DELETE"])
def link(request: Request) -> Response:
    """/api/cvat/link/ — liên kết tài khoản CVAT của CHÍNH người đang đăng nhập.

    POST {"token": "<CVAT Personal Access Token>"}: VanoHub gọi CVAT /users/self bằng token đó
    để biết token thuộc user CVAT nào, lưu ID + username rồi BỎ token (không lưu).
    """
    user = cast(User, request.user)
    if request.method == "GET":
        return Response(_link_state(user))

    if request.method == "DELETE":
        with transaction.atomic():
            locked_user = User.objects.select_for_update().get(pk=user.pk)
            deleted, _ = CvatAccount.objects.filter(user=locked_user).delete()
            if not deleted:
                raise ValidationError("Bạn chưa liên kết tài khoản CVAT.")
            _log(locked_user, "cvat.unlink")
        # Người giữ job không còn liên kết → bỏ assignee bên CVAT.
        return Response(_link_state(user, _sync_held_jobs(user)))

    if not isinstance(request.data, Mapping):
        raise ValidationError({"detail": "Dữ liệu yêu cầu không hợp lệ."})
    raw_token = request.data.get("token")
    if not isinstance(raw_token, str) or not raw_token.strip():
        raise ValidationError({"token": "Dán Access Token tạo trong CVAT."})
    token = raw_token.strip()
    token_client: Any = None
    try:
        token_client = CvatClient(token=token, timeout=10)
        me = token_client.get_self()
    except CvatError as exc:
        message = str(exc)
        if "xác thực" in message:
            message = "Token không hợp lệ hoặc đã hết hạn / bị thu hồi. Tạo token mới trong CVAT rồi thử lại."
        return Response({"detail": message}, status=http_status.HTTP_400_BAD_REQUEST)
    finally:
        if token_client is not None:
            _close_quietly(token_client)

    cvat_id, cvat_username = me.get("id"), me.get("username", "")
    if not isinstance(cvat_id, int) or isinstance(cvat_id, bool) or cvat_id <= 0:
        return Response({"detail": "CVAT không trả về thông tin người dùng."}, status=http_status.HTTP_502_BAD_GATEWAY)

    try:
        with transaction.atomic():
            locked_user = User.objects.select_for_update().get(pk=user.pk)
            owner = (
                CvatAccount.objects.filter(cvat_user_id=cvat_id)
                .exclude(user=locked_user)
                .select_related("user")
                .first()
            )
            if owner:
                raise ValidationError(
                    {"token": f"Tài khoản CVAT “{cvat_username}” đã được liên kết với một người khác trên VanoHub."}
                )
            clean_username = str(cvat_username or "")
            existing_account = CvatAccount.objects.filter(user=locked_user).first()
            changed = (
                existing_account is None
                or existing_account.cvat_user_id != cvat_id
                or existing_account.cvat_username != clean_username
            )
            CvatAccount.objects.update_or_create(
                user=locked_user,
                defaults={"cvat_user_id": cvat_id, "cvat_username": clean_username},
            )
            if changed:
                _log(locked_user, "cvat.link", cvat_username=clean_username, cvat_user_id=cvat_id)
    except IntegrityError as exc:
        raise ValidationError(
            {"token": f"Tài khoản CVAT “{cvat_username}” đã được liên kết hoặc đang được cập nhật đồng thời."}
        ) from exc
    data = _link_state(user, _sync_held_jobs(user))
    # Organization trên CVAT mà tài khoản này là thành viên → hiện trên VanoHub ngay.
    data["organizations"] = _filter_sync_result_for_user(
        user, sync_organizations_quietly(user, only_cvat_user_id=cvat_id)
    )
    data["cvat_membership"] = ensure_user_in_orgs(user)
    return Response(data, status=http_status.HTTP_200_OK)


def _filter_sync_result_for_user(user: User, result: dict[str, Any]) -> dict[str, Any]:
    """Chỉ trả kết quả thuộc các organization mà user là thành viên (trừ superuser)."""
    if "error" in result:
        return result
    allowed_ids = (
        None
        if user.is_superuser
        else set(Project.objects.filter(role_assignments__user=user).values_list("id", flat=True))
    )

    def _filter_named(names: list[Any], ids: list[Any]) -> list[Any]:
        if allowed_ids is None:
            return list(names)
        return [name for name, pid in zip(names, ids, strict=False) if pid in allowed_ids]

    def _filter_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        filtered: list[dict[str, Any]] = []
        for item in entries:
            if allowed_ids is not None and item.get("organization_id") not in allowed_ids:
                continue
            filtered.append({"organization": item["organization"], "user": item["user"]})
        return filtered

    return {
        "created": _filter_named(result.get("created", []), result.get("created_ids", [])),
        "updated": _filter_named(result.get("updated", []), result.get("updated_ids", [])),
        "pm_added": _filter_entries(result.get("pm_added", [])),
        "pm_removed": _filter_entries(result.get("pm_removed", [])),
        "members_added": _filter_entries(result.get("members_added", [])),
        "waiting": result.get("waiting", []) if user.is_superuser else [],
    }


@extend_schema(request=None, responses={200: OpenApiTypes.OBJECT})
@api_view(["POST"])
def sync_organizations_view(request: Request) -> Response:
    """POST /api/cvat/sync-organizations/ — kéo CVAT organization (và vai trò thành viên) về VanoHub.

    Superuser đồng bộ toàn hệ thống; PM thông thường chỉ đồng bộ các CVAT organization mà tài khoản
    CVAT đã liên kết của chính mình giữ vai trò Owner / Maintainer (tránh side-effect sang organization khác).
    """
    user = cast(User, request.user)
    if not user.is_pm():
        raise PermissionDenied("Chỉ Project Manager hoặc quản trị viên mới có quyền đồng bộ organization từ CVAT.")
    only_cvat_user_id: int | None = None
    if not user.is_superuser:
        account = CvatAccount.objects.filter(user=user).first()
        if account is None:
            raise ValidationError({"detail": "Vui lòng liên kết tài khoản CVAT trước khi đồng bộ organization."})
        only_cvat_user_id = account.cvat_user_id
    try:
        result = (
            sync_organizations(user)
            if only_cvat_user_id is None
            else sync_organizations(user, only_cvat_user_id=only_cvat_user_id, require_pm_role=True)
        )
        return Response(_filter_sync_result_for_user(user, result))
    except CvatError as exc:
        logger.warning("CVAT org sync failed: %s", exc)
        return Response({"detail": sanitize_cvat_gateway_error(exc)}, status=http_status.HTTP_502_BAD_GATEWAY)


class CreateOrganizationView(APIView):
    """POST /api/cvat/organizations/ {"name", "data_type", "description"} — tạo CVAT organization & VanoHub Project."""

    permission_classes = [IsAuthenticated]

    @extend_schema(request=OpenApiTypes.OBJECT, responses={201: OpenApiTypes.OBJECT})
    def post(self, request: Request) -> Response:
        user = cast(User, request.user)
        if not user.is_pm():
            raise PermissionDenied("Chỉ Project Manager mới tạo được organization.")
        account = CvatAccount.objects.filter(user=user).first()
        if account is None:
            raise ValidationError(
                "Liên kết tài khoản CVAT trước (Cài đặt → Liên kết CVAT) để trở thành PM của organization mới."
            )
        if not isinstance(request.data, Mapping):
            raise ValidationError({"detail": "Dữ liệu yêu cầu không hợp lệ."})
        name = str(request.data.get("name") or "").strip()
        if not name:
            raise ValidationError({"name": "Nhập tên organization."})
        data_type = str(request.data.get("data_type") or "").strip()[:60]
        description = str(request.data.get("description") or "").strip()

        slug = (slugify(name) or "org")[:14]
        client: CvatClient | None = None
        warning: str | None = None
        try:
            client = CvatClient(timeout=15)
            existing = {o.get("slug") for o in client.list_organizations()}
            base, n = slug, 2
            while slug in existing:
                slug, n = f"{base[:12]}{n}", n + 1
            org = client.create_organization(slug, name[:64], description)
            cvat_user = client.get_user(account.cvat_user_id)
            email = str(cvat_user.get("email") or "").strip()
            if email:
                client.invite_org_maintainer(str(org.get("slug") or slug), email)
            else:
                warning = "Tài khoản CVAT của bạn chưa có email nên chưa tự thêm vào organization — thêm tay trên CVAT."
        except CvatError as exc:
            logger.warning("CVAT create organization failed: %s", exc)
            return Response({"detail": sanitize_cvat_gateway_error(exc)}, status=http_status.HTTP_502_BAD_GATEWAY)
        finally:
            if client is not None:
                _close_quietly(client)

        with transaction.atomic():
            project = Project.objects.create(
                name=name[:200],
                cvat_org_id=int(org["id"]),
                cvat_org_slug=str(org.get("slug") or slug)[:60],
                data_type=data_type,
                description=description,
                created_by=user,
            )
            RoleAssignment.objects.create(user=user, role=Role.PROJECT_MANAGER, project=project, granted_by=user)
            seed_default_error_categories(project)
            ActivityLog.record(
                project=project,
                actor=user,
                action="project.create",
                target=project,
                after={"cvat_org_id": int(org["id"]), "slug": project.cvat_org_slug},
            )
        return Response(
            {"id": project.id, "name": project.name, "slug": project.cvat_org_slug, "warning": warning},
            status=http_status.HTTP_201_CREATED,
        )
