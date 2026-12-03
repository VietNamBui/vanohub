# Generated manually for VanoHub-owned CvatIssue resolution state.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def backfill_cvat_resolved(apps, schema_editor):
    CvatIssue = apps.get_model("jobs", "CvatIssue")
    CvatIssue.objects.filter(resolved=True).update(cvat_resolved=True)


class Migration(migrations.Migration):
    dependencies = [
        ("jobs", "0013_job_first_qc1_fpy"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="cvatissue",
            name="cvat_resolved",
            field=models.BooleanField(default=False, help_text="Trạng thái resolved gốc trên CVAT (chỉ đọc)"),
        ),
        migrations.AddField(
            model_name="cvatissue",
            name="resolved_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="cvatissue",
            name="resolved_by",
            field=models.ForeignKey(
                blank=True,
                help_text="Người đánh dấu đã sửa / mở lại trên VanoHub (khi có, VanoHub giữ quyền trạng thái resolved)",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="cvat_issues_resolved",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.RunPython(backfill_cvat_resolved, migrations.RunPython.noop),
    ]
