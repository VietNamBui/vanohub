"""Thành viên organization trên VanoHub ⇒ thành viên CVAT organization tương ứng (vai trò worker)."""

from __future__ import annotations

import logging
from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction

from projects.models import ActivityLog, Project

from .assignee import _OrgMembers
from .client import CvatClient, CvatError

logger = logging.getLogger(__name__)


def ensure_org_members(
    project: Project,
    users: Any = None,
    client: Any = None,
    *,
    actor: Any = None,
) -> dict[str, list[str]]:
    """Đảm bảo thành viên VanoHub của organization được mời vào CVAT organization tương ứng (worker).

    Không ném CvatError ra ngoài — trả về {"added": [username], "warnings": [...]}.
    """
    result: dict[str, list[str]] = {"added": [], "warnings": []}
    if not project.cvat_org_id or not project.cvat_org_slug:
        return result
    if users is None:
        user_model = get_user_model()
        users = user_model.objects.filter(role_assignments__project=project).select_related("cvat_account").distinct()
    accounts = [a for u in users if (a := getattr(u, "cvat_account", None)) is not None]
    if not accounts:
        return result

    owned_client: CvatClient | None = None
    active_client = client
    try:
        if active_client is None:
            owned_client = CvatClient(timeout=10)
            active_client = owned_client
        orgs = _OrgMembers(active_client)
        for account in accounts:
            try:
                warning = orgs.ensure(project, account.cvat_user_id)
            except CvatError as exc:
                warning = (
                    f"Không thêm được {account.cvat_username} vào organization {project.cvat_org_slug} trên CVAT: {exc}"
                )
            if warning:
                if "Đã gửi lời mời" in warning:
                    result["added"].append(account.cvat_username)
                elif warning not in result["warnings"]:
                    result["warnings"].append(warning)
        invite_events = orgs.pop_invite_events(project.pk)
        if invite_events:
            with transaction.atomic():
                for proj, uid, email in invite_events:
                    ActivityLog.record(
                        project=proj,
                        actor=actor,
                        action="cvat.org_invite",
                        target=proj,
                        after={"cvat_user_id": uid, "email": email, "role": "worker"},
                    )
    except CvatError as exc:
        result["warnings"].append(str(exc))
    finally:
        if owned_client is not None:
            owned_client.close()

    if result["warnings"]:
        logger.warning("CVAT membership (%s): %s", project.cvat_org_slug, "; ".join(result["warnings"]))
    return result


def ensure_user_in_orgs(user: Any, client: Any = None) -> dict[str, list[str]]:
    """Sau khi user liên kết CVAT: thêm họ vào CVAT organization của mọi organization VanoHub họ thuộc về."""
    result: dict[str, list[str]] = {"added": [], "warnings": []}
    projects = list(
        Project.objects.filter(
            role_assignments__user=user,
            cvat_org_id__isnull=False,
        )
        .exclude(cvat_org_slug="")
        .distinct()
    )
    if not projects:
        return result
    owned_client: CvatClient | None = None
    active_client = client
    try:
        if active_client is None:
            owned_client = CvatClient(timeout=10)
            active_client = owned_client
        for project in projects:
            part = ensure_org_members(project, [user], active_client, actor=user)
            result["added"].extend(part["added"])
            for w in part["warnings"]:
                if w not in result["warnings"]:
                    result["warnings"].append(w)
    except CvatError as exc:
        result["warnings"].append(str(exc))
    finally:
        if owned_client is not None:
            owned_client.close()
    return result
