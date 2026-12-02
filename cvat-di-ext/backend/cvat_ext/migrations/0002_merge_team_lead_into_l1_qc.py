# SPDX-License-Identifier: MIT

from django.db import migrations, models


def _migrate_team_lead_into_l1_qc(apps, schema_editor):
    del schema_editor
    TaskRoster = apps.get_model("cvat_ext", "TaskRoster")
    JobPipelineState = apps.get_model("cvat_ext", "JobPipelineState")

    TaskRoster.objects.filter(
        l1_qc_id__isnull=True,
        team_lead_id__isnull=False,
    ).update(l1_qc_id=models.F("team_lead_id"))

    JobPipelineState.objects.filter(
        l1_qc_id__isnull=True,
        team_lead_id__isnull=False,
    ).update(l1_qc_id=models.F("team_lead_id"))

    JobPipelineState.objects.filter(pipeline_step="team_lead").update(
        pipeline_step="l1_qc"
    )
    JobPipelineState.objects.filter(rejection_from_step="team_lead").update(
        rejection_from_step="l1_qc"
    )


class Migration(migrations.Migration):

    dependencies = [
        ("cvat_ext", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(
            _migrate_team_lead_into_l1_qc,
            reverse_code=migrations.RunPython.noop,
        ),
        migrations.RemoveField(
            model_name="taskroster",
            name="team_lead",
        ),
        migrations.RemoveField(
            model_name="jobpipelinestate",
            name="team_lead",
        ),
        migrations.AlterField(
            model_name="jobpipelinestate",
            name="pipeline_step",
            field=models.CharField(
                choices=[
                    ("pre_qc", "Pre-QC"),
                    ("annotator", "Annotator"),
                    ("l1_qc", "L1 QC"),
                    ("l2_qc", "L2 QC"),
                    ("dept_head", "Dept Head"),
                    ("completed", "Completed"),
                ],
                db_index=True,
                default="annotator",
                max_length=24,
            ),
        ),
    ]
