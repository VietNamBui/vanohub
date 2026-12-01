"""Truy vấn dữ liệu tổng hợp cho nhân sự / organization dùng chung giữa các app."""

from collections import defaultdict

from django.utils import timezone
from rest_framework.exceptions import NotFound

from accounts.models import RoleAssignment, expand_roles
from accounts.serializers import UserBriefSerializer
from analytics import production
from teams.models import TeamMember


def member_rows(project, role=None, user_ids=None):
    """Dữ liệu một dòng "Nhân sự tổ chức" cho từng người trong organization."""
    roles = defaultdict(set)
    users = {}
    assignments = RoleAssignment.objects.filter(project=project).select_related("user__cvat_account")
    if user_ids is not None:
        assignments = assignments.filter(user_id__in=user_ids)
    for a in assignments:
        roles[a.user_id].add(a.role)
        users[a.user_id] = a.user
    teams = {
        m.user_id: {"id": m.team_id, "name": m.team.name}
        for m in TeamMember.objects.filter(team__project=project).select_related("team")
    }
    held = production.held_jobs(project)
    today = production.output_between(project, production.start_of_today())
    targets = production.kpi_targets(project)
    now = timezone.now()
    data = []
    for uid, user in sorted(users.items(), key=lambda kv: (kv[1].get_full_name() or kv[1].username).lower()):
        direct = roles[uid]
        user_held = held.get(uid, {"anno": 0, "qc1": 0, "qc2": 0, "total": 0})
        output = today.get(uid, {"anno": 0, "qc1": 0, "qc2": 0})
        position = production.primary_position(direct)
        account = getattr(user, "cvat_account", None)
        data.append(
            {
                "user": UserBriefSerializer(user).data,
                "email": user.email,
                "roles": sorted(expand_roles(direct)),
                "direct_roles": sorted(direct),
                "team": teams.get(uid),
                "status": production.member_status(user, user_held["total"], project, now),
                "last_seen_at": user.last_seen_at,
                "held": user_held,
                "active_jobs": user_held["total"],
                "today": output,
                "kpi": production.kpi_line(position, output, targets),
                "cvat_linked": account is not None,
                "cvat_username": account.cvat_username if account else None,
                "has_initial_password": bool(user.initial_password_encrypted),
            }
        )
    if role:
        data = [m for m in data if role in m["roles"]]
    return data


def _member_row(project, user_id):
    rows = member_rows(project, user_ids=[user_id])
    if not rows:
        raise NotFound("Người này không thuộc organization.")
    return rows[0]
