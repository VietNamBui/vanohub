# SPDX-License-Identifier: MIT

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("cvat_ext", "0003_qc_state_and_inspections"),
        ("engine", "0110_rename_task_consensus_replicas_initial_replicas"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="RulingPrecedent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.CharField(db_index=True, max_length=32, unique=True)),
                ("defect_code", models.CharField(blank=True, db_index=True, default="", max_length=32)),
                ("object_label", models.CharField(blank=True, db_index=True, default="", max_length=64)),
                ("situation_tags", models.JSONField(blank=True, default=list)),
                ("decision", models.TextField(blank=True, default="")),
                ("guideline_rule", models.TextField(blank=True, default="")),
                ("before_after_example", models.JSONField(blank=True, default=dict)),
                ("decided_at", models.DateTimeField(blank=True, null=True)),
                ("citation_count", models.PositiveIntegerField(default=0)),
                ("conflict_group", models.CharField(blank=True, db_index=True, default="", max_length=64)),
                ("is_active", models.BooleanField(db_index=True, default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("decided_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("source_issue", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="originated_precedent", to="engine.issue")),
                ("task", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="ruling_precedents", to="engine.task")),
            ],
            options={
                "db_table": "cvat_ext_ruling_precedent",
            },
        ),
        migrations.AddField(
            model_name="issuecategorymeta",
            name="cited_precedent",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="cited_issues", to="cvat_ext.rulingprecedent"),
        ),
        migrations.AddField(
            model_name="issuecategorymeta",
            name="precedent_match_status",
            field=models.CharField(blank=True, db_index=True, default="", max_length=24),
        ),
    ]
