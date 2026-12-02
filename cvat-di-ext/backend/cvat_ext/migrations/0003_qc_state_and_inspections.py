# SPDX-License-Identifier: MIT

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("cvat_ext", "0002_merge_team_lead_into_l1_qc"),
        ("engine", "0110_rename_task_consensus_replicas_initial_replicas"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="jobpipelinestate",
            name="review_round",
            field=models.PositiveIntegerField(default=1),
        ),
        migrations.AddField(
            model_name="jobpipelinestate",
            name="round_started_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="issuecategorymeta",
            name="lifecycle_status",
            field=models.CharField(db_index=True, default="open", max_length=24),
        ),
        migrations.AddField(
            model_name="issuecategorymeta",
            name="is_disputed",
            field=models.BooleanField(db_index=True, default=False),
        ),
        migrations.AddField(
            model_name="issuecategorymeta",
            name="dispute_reason",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="issuecategorymeta",
            name="resolution_basis",
            field=models.CharField(blank=True, db_index=True, default="", max_length=24),
        ),
        migrations.AddField(
            model_name="issuecategorymeta",
            name="unclear_aspect",
            field=models.CharField(blank=True, default="", max_length=24),
        ),
        migrations.AddField(
            model_name="issuecategorymeta",
            name="sensor_visibility",
            field=models.CharField(blank=True, default="", max_length=24),
        ),
        migrations.AddField(
            model_name="issuecategorymeta",
            name="ruling_label",
            field=models.CharField(blank=True, default="", max_length=128),
        ),
        migrations.AddField(
            model_name="issuecategorymeta",
            name="ruling_attributes",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="issuecategorymeta",
            name="ruling_note",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.CreateModel(
            name="JobQcInspectionState",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("review_round", models.PositiveIntegerField(db_index=True, default=1)),
                ("role", models.CharField(db_index=True, max_length=24)),
                ("inspected_cuboids", models.JSONField(blank=True, default=list)),
                ("inspected_frames", models.JSONField(blank=True, default=list)),
                ("cuboid_evidence", models.JSONField(blank=True, default=dict)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("job", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="qc_inspection_states", to="engine.job")),
            ],
            options={
                "db_table": "cvat_ext_job_qc_inspection_state",
                "unique_together": {("job", "review_round", "role")},
            },
        ),
        migrations.CreateModel(
            name="QcConfigOverride",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("scope", models.CharField(db_index=True, max_length=16)),
                ("scope_id", models.PositiveIntegerField(db_index=True, default=0)),
                ("config_json", models.JSONField(blank=True, default=dict)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("updated_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "db_table": "cvat_ext_qc_config_override",
                "unique_together": {("scope", "scope_id")},
            },
        ),
    ]
