from django.conf import settings
from django.db import transaction
from rest_framework import status as http_status
from rest_framework.decorators import api_view
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from projects.models import ActivityLog

from .assignee import jobs_held_by, push_assignees
from .client import CvatClient, CvatError, sanitize_cvat_gateway_error
from .membership import ensure_user_in_orgs
from .models import CvatAccount
from .sync import sync_organizations, sync_organizations_quietly


@api_view(["GET"])
def status(request):
    """GET /api/cvat/status/ — kiểm tra Vanohub có gọi được CVAT không (không trả thông tin bí mật)."""
    try:
        with CvatClient(timeout=5) as client:
            about = client.about()
        return Response({"connected": True, "url": settings.CVAT_PUBLIC_URL, "version": about.get("version")})
    except CvatError as exc:
        return Response(
            {"connected": False, "url": settings.CVAT_PUBLIC_URL, "detail": sanitize_cvat_gateway_error(exc)}
        )


def _link_state(user, sync=None):
    account = CvatAccount.objects.filter(user=user).first()
    data = {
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


def _sync_held_jobs(user):
    """Đẩy assignee cho các job user đang giữ. Lỗi CVAT không chặn việc liên kết, chỉ báo lại."""
    try:
        result = push_assignees(jobs_held_by(user))
        warnings = [sanitize_cvat_gateway_error(CvatError(str(w))) for w in result["warnings"]]
        return {"pushed": result["pushed"], "error": "; ".join(warnings) or None}
    except CvatError as exc:
        return {"pushed": 0, "error": sanitize_cvat_gateway_error(exc)}


def _filter_sync_orgs_for_user(user, result):
    """Chỉ trả thông tin organization người dùng có quyền truy cập (tránh lộ metadata cross-tenant)."""
    if "error" in result:
        return {"error": sanitize_cvat_gateway_error(CvatError(str(result["error"])))}
    if user.is_superuser:
        return result
    from projects.models import Project

    accessible_names = set(Project.objects.filter(role_assignments__user=user).values_list("name", flat=True))
    return {
        "created": [name for name in result.get("created", []) if name in accessible_names],
        "updated": [name for name in result.get("updated", []) if name in accessible_names],
        "pm_added": [item for item in result.get("pm_added", []) if item.get("organization") in accessible_names],
        "members_added": [
            item for item in result.get("members_added", []) if item.get("organization") in accessible_names
        ],
        "waiting": [],
    }


def _log(user, action, **extra):
    """Ghi lịch sử vào mọi dự án user tham gia (ActivityLog gắn theo dự án)."""
    projects = {a.project for a in user.role_assignments.exclude(project=None).select_related("project")}
    for project in projects:
        ActivityLog.record(project=project, actor=user, action=action, target=user, after=extra or None)


@api_view(["GET", "POST", "DELETE"])
def link(request):
    """/api/cvat/link/ — liên kết tài khoản CVAT của CHÍNH người đang đăng nhập.

    POST {"token": "<CVAT Personal Access Token>"}: VanoHub gọi CVAT /users/self bằng token đó
    để biết token thuộc user CVAT nào, lưu ID + username rồi BỎ token (không lưu).
    """
    user = request.user
    if request.method == "GET":
        return Response(_link_state(user))

    if request.method == "DELETE":
        deleted, _ = CvatAccount.objects.filter(user=user).delete()
        if not deleted:
            raise ValidationError("Bạn chưa liên kết tài khoản CVAT.")
        _log(user, "cvat.unlink")
        # Người giữ job không còn liên kết → bỏ assignee bên CVAT.
        return Response(_link_state(user, _sync_held_jobs(user)))

    token = str(request.data.get("token") or "").strip()
    if not token:
        raise ValidationError({"token": "Dán Access Token tạo trong CVAT."})
    try:
        with CvatClient(token=token, timeout=10) as client:
            me = client.get_self()
    except CvatError as exc:
        message = sanitize_cvat_gateway_error(exc)
        if "xác thực" in message:
            message = "Token không hợp lệ hoặc đã hết hạn / bị thu hồi. Tạo token mới trong CVAT rồi thử lại."
        return Response({"detail": message}, status=http_status.HTTP_400_BAD_REQUEST)

    cvat_id, cvat_username = me.get("id"), me.get("username", "")
    if not cvat_id:
        return Response({"detail": "CVAT không trả về thông tin người dùng."}, status=http_status.HTTP_502_BAD_GATEWAY)
    owner = CvatAccount.objects.filter(cvat_user_id=cvat_id).exclude(user=user).select_related("user").first()
    if owner:
        raise ValidationError(
            {"token": f"Tài khoản CVAT “{cvat_username}” đã được liên kết với một người khác trên VanoHub."}
        )

    with transaction.atomic():
        CvatAccount.objects.update_or_create(
            user=user, defaults={"cvat_user_id": cvat_id, "cvat_username": cvat_username}
        )
        _log(user, "cvat.link", cvat_username=cvat_username, cvat_user_id=cvat_id)
    data = _link_state(user, _sync_held_jobs(user))
    # Organization trên CVAT mà tài khoản này là thành viên → hiện trên VanoHub ngay.
    data["organizations"] = _filter_sync_orgs_for_user(user, sync_organizations_quietly(user))
    # Ngược lại: organization VanoHub người này đã được thêm vào → thêm họ vào CVAT organization tương ứng.
    membership = ensure_user_in_orgs(user)
    if membership.get("warnings"):
        membership["warnings"] = [sanitize_cvat_gateway_error(CvatError(str(w))) for w in membership["warnings"]]
    data["cvat_membership"] = membership
    return Response(data, status=http_status.HTTP_200_OK)


@api_view(["POST"])
def sync_organizations_view(request):
    """POST /api/cvat/sync-organizations/ — kéo CVAT organization (và vai trò thành viên) về VanoHub.

    Ai cũng gọi được: chỉ phản chiếu đúng việc phân quyền trên CVAT, không tự cấp thêm quyền nào khác.
    """
    try:
        result = sync_organizations(request.user)
    except CvatError as exc:
        return Response({"detail": sanitize_cvat_gateway_error(exc)}, status=http_status.HTTP_502_BAD_GATEWAY)
    return Response(_filter_sync_orgs_for_user(request.user, result))


@api_view(["POST"])
def create_organization(request):
    """POST /api/cvat/organizations/ {"name", "data_type", "description"} — "Tạo Organization".

    Tạo CVAT organization bằng tài khoản hệ thống, mời tài khoản CVAT của người tạo làm Maintainer
    (= PM theo quy ước đồng bộ) rồi tạo Organization tương ứng trên VanoHub, gán người tạo làm PM.
    ĐỀ XUẤT: chỉ người đang là PM ở ít nhất một organization mới được tạo organization mới.
    """
    from django.utils.text import slugify

    from accounts.models import Role, RoleAssignment
    from projects.models import Project

    user = request.user
    if not RoleAssignment.objects.filter(user=user, role=Role.PROJECT_MANAGER).exists():
        return Response(
            {"detail": "Chỉ Project Manager mới tạo được organization."}, status=http_status.HTTP_403_FORBIDDEN
        )
    account = CvatAccount.objects.filter(user=user).first()
    if account is None:
        raise ValidationError(
            "Liên kết tài khoản CVAT trước (Cài đặt → Liên kết CVAT) để trở thành PM của organization mới."
        )
    name = str(request.data.get("name") or "").strip()
    if not name:
        raise ValidationError({"name": "Nhập tên organization."})
    slug = (slugify(name) or "org")[:14]
    try:
        with CvatClient() as client:
            existing = {o.get("slug") for o in client.list_organizations()}
            base, n = slug, 2
            while slug in existing:
                slug, n = f"{base[:12]}{n}", n + 1
            org = client.create_organization(slug, name[:64], str(request.data.get("description") or ""))
            warning = None
            cvat_user = client.get_user(account.cvat_user_id)
            if cvat_user.get("email"):
                client.invite_to_org(slug, cvat_user["email"], role="maintainer")
            else:
                warning = "Tài khoản CVAT của bạn chưa có email nên chưa tự thêm vào organization — thêm tay trên CVAT."
    except CvatError as exc:
        return Response({"detail": sanitize_cvat_gateway_error(exc)}, status=http_status.HTTP_502_BAD_GATEWAY)
    with transaction.atomic():
        project = Project.objects.create(
            name=name,
            cvat_org_id=org["id"],
            cvat_org_slug=org.get("slug", slug),
            data_type=str(request.data.get("data_type") or ""),
            description=str(request.data.get("description") or ""),
            created_by=user,
        )
        RoleAssignment.objects.create(user=user, role=Role.PROJECT_MANAGER, project=project, granted_by=user)
        ActivityLog.record(
            project=project,
            actor=user,
            action="project.create",
            target=project,
            after={"cvat_org_id": org["id"], "slug": project.cvat_org_slug},
        )
    return Response(
        {"id": project.id, "name": project.name, "slug": project.cvat_org_slug, "warning": warning},
        status=http_status.HTTP_201_CREATED,
    )
