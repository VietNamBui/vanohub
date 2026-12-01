"""Thành viên organization trên VanoHub ⇒ thành viên CVAT organization tương ứng (vai trò worker).

Không là thành viên CVAT organization thì người đó không thấy / không làm được job của organization trên CVAT
(và giao diện CVAT báo lỗi khó hiểu, vd. "Could not open a new issue").

Cách thêm: mời qua API bằng email của tài khoản CVAT; CVAT tự chấp nhận ngay khi ORG_INVITATION_CONFIRM = "No"
(mặc định) và email thuộc một tài khoản có sẵn. CVAT không cho sửa thông tin người dùng khác qua API (kể cả admin),
nên tài khoản CVAT chưa có email thì không tự thêm được — báo để người đó thêm email trong CVAT (Profile).

Gọi ở: PM thêm nhân sự, người dùng liên kết tài khoản CVAT, và mỗi lượt đồng bộ đầy đủ (lưới an toàn).
Chỉ THÊM, không gỡ: bớt người khỏi organization trên VanoHub không xoá họ khỏi CVAT organization.
"""

import logging

from django.contrib.auth import get_user_model

from .client import CvatClient, CvatError

logger = logging.getLogger(__name__)


class OrgMembers:
    """Danh sách thành viên CVAT theo organization, nhớ trong một lượt để không gọi CVAT lặp lại."""

    def __init__(self, client):
        self.client = client
        self.members = {}  # org_id → {cvat_user_id: is_active}
        self.added = []  # (org_slug, cvat_username)

    def ensure(self, project, cvat_user_id):
        """Bảo đảm tài khoản CVAT `cvat_user_id` là thành viên CVAT organization của `project`.
        Trả về None nếu ổn (đã là / vừa thêm), hoặc câu cảnh báo nếu không tự thêm được."""
        if not project.cvat_org_id or not project.cvat_org_slug or not cvat_user_id:
            return None
        members = self.members.get(project.cvat_org_id)
        if members is None:
            members = {
                (m.get("user") or {}).get("id"): m.get("is_active", True)
                for m in self.client.list_memberships(project.cvat_org_id)
            }
            self.members[project.cvat_org_id] = members
        if members.get(cvat_user_id):
            return None
        user = self.client.get_user(cvat_user_id)
        name = user.get("username", f"#{cvat_user_id}")
        if cvat_user_id in members:
            return f"{name} có lời mời vào organization {project.cvat_org_slug} trên CVAT nhưng chưa chấp nhận."
        if not user.get("email"):
            return (
                f"Tài khoản CVAT {name} chưa có email nên không tự thêm vào organization "
                f"{project.cvat_org_slug} được — vào CVAT (Profile) thêm email rồi thử lại, hoặc thêm tay trên CVAT."
            )
        self.client.invite_to_org(project.cvat_org_slug, user["email"], role="worker")
        members[cvat_user_id] = True
        self.added.append((project.cvat_org_slug, name))
        return None


def ensure_org_members(project, users=None, client=None):
    """Thêm các thành viên VanoHub của organization vào CVAT organization tương ứng.

    users = None → mọi người có vai trò trong organization. Người chưa liên kết CVAT được bỏ qua
    (khi họ liên kết xong sẽ được thêm). Trả về {"added": [username CVAT], "warnings": [...]}.
    Lỗi CVAT không ném ra — trả về trong warnings.
    """
    result = {"added": [], "warnings": []}
    if not project.cvat_org_id or not project.cvat_org_slug:
        return result
    if users is None:
        users = get_user_model().objects.filter(role_assignments__project=project).distinct()
    accounts = [getattr(u, "cvat_account", None) for u in users]
    accounts = [a for a in accounts if a is not None]
    if not accounts:
        return result
    try:
        orgs = OrgMembers(client or CvatClient())
    except CvatError as exc:  # chưa cấu hình CVAT → không chặn việc thêm nhân sự trên VanoHub
        result["warnings"].append(str(exc))
        return result
    for account in accounts:
        try:
            warning = orgs.ensure(project, account.cvat_user_id)
        except CvatError as exc:
            warning = (
                f"Không thêm được {account.cvat_username} vào organization {project.cvat_org_slug} trên CVAT: {exc}"
            )
        if warning and warning not in result["warnings"]:
            result["warnings"].append(warning)
    result["added"] = [name for _, name in orgs.added]
    if result["warnings"]:
        logger.warning("CVAT membership (%s): %s", project.cvat_org_slug, "; ".join(result["warnings"]))
    return result


def ensure_user_in_orgs(user, client=None):
    """Sau khi `user` liên kết CVAT: thêm họ vào CVAT organization của mọi organization VanoHub họ thuộc về."""
    from projects.models import Project

    result = {"added": [], "warnings": []}
    projects = list(
        Project.objects.filter(role_assignments__user=user, cvat_org_id__isnull=False, cvat_org_slug__gt="").distinct()
    )
    if not projects:
        return result
    try:
        client = client or CvatClient()
    except CvatError as exc:
        result["warnings"].append(str(exc))
        return result
    for project in projects:
        part = ensure_org_members(project, [user], client)
        result["added"] += part["added"]
        result["warnings"] += part["warnings"]
    return result
