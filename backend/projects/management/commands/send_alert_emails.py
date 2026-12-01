"""Gửi email thông báo cho PM (các sự kiện bật cột "Email" ở Cấu hình › Chung › Thông báo cho PM).

Chạy định kỳ, vd. mỗi 15 phút bằng Task Scheduler / cron:
    python manage.py send_alert_emails
Mỗi thông báo chỉ gửi một lần (nhớ khoá trong Project.emailed_alert_keys). Chưa cấu hình SMTP
(EMAIL_* trong backend/.env) thì email được in ra console.
"""

from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import Role, RoleAssignment
from projects.models import Project
from projects.serializers import notification_prefs
from projects.shell_views import compute_alerts

KEEP_KEYS = 2000


class Command(BaseCommand):
    help = "Gửi email thông báo mới cho PM của từng organization."

    def handle(self, *args, **options):
        total = 0
        for project_id in Project.objects.order_by("pk").values_list("pk", flat=True):
            # Giai đoạn 1: khoá dòng Project ngắn hạn để giữ chỗ khoá alert trước khi gọi SMTP
            # (không giữ khoá DB trong lúc gửi mạng, đồng thời chặn cron chạy chồng gửi trùng).
            with transaction.atomic():
                project = Project.objects.select_for_update().filter(pk=project_id).first()
                if project is None:
                    continue
                prefs = notification_prefs(project)
                allowed = {key for key, pref in prefs.items() if pref.get("email")}
                if not allowed:
                    continue
                pms = [
                    a.user
                    for a in RoleAssignment.objects.filter(project=project, role=Role.PROJECT_MANAGER)
                    .select_related("user")
                    if a.user.email
                ]
                if not pms:
                    continue
                existing_keys = list(project.emailed_alert_keys or [])
                sent = set(existing_keys)
                fresh = [
                    a for a in compute_alerts(project, allowed_kinds=allowed, limit=None) if a["key"] not in sent
                ]
                if not fresh:
                    continue
                claimed = [a["key"] for a in fresh]
                project.emailed_alert_keys = (existing_keys + claimed)[-KEEP_KEYS:]
                project.save(update_fields=["emailed_alert_keys"])
                project_name = project.name
                recipients = [u.email for u in pms]

            lines = "\n".join(f"• {a['title']} — {a['subtitle']}" for a in fresh)
            link = f"{settings.FRONTEND_URL.rstrip('/')}/projects/{project_id}/dashboard"
            try:
                send_mail(
                    subject=f"[VanoHub] {len(fresh)} thông báo mới — {project_name}",
                    message=f"{lines}\n\nXem chi tiết: {link}\n",
                    from_email=None,
                    recipient_list=recipients,
                )
            except Exception:
                # SMTP lỗi → trả lại các khoá vừa giữ chỗ để lượt chạy sau thử gửi lại.
                claimed_set = set(claimed)
                with transaction.atomic():
                    locked = Project.objects.select_for_update().filter(pk=project_id).first()
                    if locked is not None:
                        locked.emailed_alert_keys = [
                            k for k in (locked.emailed_alert_keys or []) if k not in claimed_set
                        ]
                        locked.save(update_fields=["emailed_alert_keys"])
                raise
            total += 1
        self.stdout.write(self.style.SUCCESS(f"Đã gửi {total} email."))
