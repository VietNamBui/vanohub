"""Gửi email thông báo cho PM (các sự kiện bật cột "Email" ở Cấu hình › Chung › Thông báo cho PM).

Chạy định kỳ, vd. mỗi 15 phút bằng Task Scheduler / cron:
    python manage.py send_alert_emails
Mỗi thông báo chỉ gửi một lần (nhớ khoá trong Project.emailed_alert_keys). Chưa cấu hình SMTP
(EMAIL_* trong backend/.env) thì email được in ra console.
"""

from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand

from accounts.models import Role, RoleAssignment
from projects.models import Project
from projects.serializers import notification_prefs
from projects.shell_views import compute_alerts

KEEP_KEYS = 2000


class Command(BaseCommand):
    help = "Gửi email thông báo mới cho PM của từng organization."

    def handle(self, *args, **options):
        total = 0
        for project in Project.objects.all():
            prefs = notification_prefs(project)
            sent = set(project.emailed_alert_keys or [])
            fresh = [a for a in compute_alerts(project)
                     if prefs.get(a["kind"], {}).get("email") and a["key"] not in sent]
            if not fresh:
                continue
            pms = [a.user for a in RoleAssignment.objects.filter(project=project, role=Role.PROJECT_MANAGER)
                   .select_related("user") if a.user.email]
            if pms:
                lines = "\n".join(f"• {a['title']} — {a['subtitle']}" for a in fresh)
                link = f"{settings.FRONTEND_URL.rstrip('/')}/projects/{project.id}/dashboard"
                send_mail(
                    subject=f"[VanoHub] {len(fresh)} thông báo mới — {project.name}",
                    message=f"{lines}\n\nXem chi tiết: {link}\n",
                    from_email=None, recipient_list=[u.email for u in pms],
                )
                total += 1
            project.emailed_alert_keys = (list(sent) + [a["key"] for a in fresh])[-KEEP_KEYS:]
            project.save(update_fields=["emailed_alert_keys"])
        self.stdout.write(self.style.SUCCESS(f"Đã gửi {total} email."))
