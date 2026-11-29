"""Gửi email thông báo mới cho PM theo cấu hình `Project.notification_prefs`."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand

from accounts.models import Role, RoleAssignment
from projects.models import Project
from projects.serializers import notification_prefs
from projects.services import build_project_alerts

KEEP_KEYS = 2000


class Command(BaseCommand):
    help = "Gửi email thông báo mới cho PM của từng organization."

    def handle(self, *args: Any, **options: Any) -> None:
        total = 0
        for project in Project.objects.all():
            prefs = notification_prefs(project)
            sent = set(project.emailed_alert_keys or [])
            fresh = [
                a
                for a in build_project_alerts(project)
                if prefs.get(a["kind"], {}).get("email") and a["key"] not in sent
            ]
            if not fresh:
                continue
            pms = [
                a.user
                for a in RoleAssignment.objects.filter(
                    project=project,
                    role=Role.PROJECT_MANAGER,
                    user__is_active=True,
                ).select_related("user")
                if a.user.email
            ]
            if pms:
                lines = "\n".join(f"• {a['title']} — {a['subtitle']}" for a in fresh)
                link = f"{settings.FRONTEND_URL.rstrip('/')}/projects/{project.id}/dashboard"
                send_mail(
                    subject=f"[VanoHub] {len(fresh)} thông báo mới — {project.name}",
                    message=f"{lines}\n\nXem chi tiết: {link}\n",
                    from_email=None,
                    recipient_list=[u.email for u in pms],
                )
                total += 1
            project.emailed_alert_keys = (list(sent) + [a["key"] for a in fresh])[-KEEP_KEYS:]
            project.save(update_fields=["emailed_alert_keys"])
        self.stdout.write(self.style.SUCCESS(f"Đã gửi {total} email."))
