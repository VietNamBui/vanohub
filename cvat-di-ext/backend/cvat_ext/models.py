# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

from django.conf import settings
from django.db import models


class PipelineStepChoice(models.TextChoices):
    PRE_QC = "pre_qc", "Pre-QC"
    ANNOTATOR = "annotator", "Annotator"
    L1_QC = "l1_qc", "L1 QC"
    L2_QC = "l2_qc", "L2 QC"
    DEPT_HEAD = "dept_head", "Dept Head"
    COMPLETED = "completed", "Completed"


class WorkStateChoice(models.TextChoices):
    NEW = "new", "New"
    IN_PROGRESS = "in progress", "In Progress"
    REJECTED = "rejected", "Rejected"
    COMPLETED = "completed", "Completed"


class IssueCategoryChoice(models.TextChoices):
    PRELABEL = "prelabel", "Prelabelled Issue"
    HUMAN_QC = "human_qc", "Human Flagged Issue"


class IssueSourceChoice(models.TextChoices):
    PREQC = "preqc", "Pre-QC Rule"
    PREQC_EXTERNAL = "preqc_external", "External Pre-QC"
    AUTO = "auto", "Auto-Check Rule"
    MANUAL = "manual", "Manual QC Flag"
    CLARIFICATION = "clarification", "Annotator Clarification"


class TaskRoster(models.Model):
    task = models.OneToOneField(
        "engine.Task",
        on_delete=models.CASCADE,
        related_name="qc_roster",
    )
    annotator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    l1_qc = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    l2_qc = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    dept_head = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "cvat_ext_task_roster"


class JobPipelineState(models.Model):
    job = models.OneToOneField(
        "engine.Job",
        on_delete=models.CASCADE,
        related_name="qc_pipeline_state",
    )
    pipeline_step = models.CharField(
        max_length=24,
        choices=PipelineStepChoice.choices,
        default=PipelineStepChoice.ANNOTATOR,
        db_index=True,
    )
    work_state = models.CharField(
        max_length=24,
        choices=WorkStateChoice.choices,
        default=WorkStateChoice.NEW,
        db_index=True,
    )
    annotator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    l1_qc = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    l2_qc = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    dept_head = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    rejection_note = models.TextField(blank=True, default="")
    rejection_author = models.CharField(max_length=150, blank=True, default="")
    rejection_from_step = models.CharField(max_length=24, blank=True, default="")
    rejection_timestamp = models.CharField(max_length=64, blank=True, default="")
    review_round = models.PositiveIntegerField(default=1)
    round_started_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "cvat_ext_job_pipeline_state"


class IssueCategoryMeta(models.Model):
    issue = models.OneToOneField(
        "engine.Issue",
        on_delete=models.CASCADE,
        related_name="qc_category_meta",
    )
    category = models.CharField(
        max_length=24,
        choices=IssueCategoryChoice.choices,
        default=IssueCategoryChoice.HUMAN_QC,
        db_index=True,
    )
    source = models.CharField(
        max_length=32,
        choices=IssueSourceChoice.choices,
        default=IssueSourceChoice.MANUAL,
    )
    defect_code = models.CharField(max_length=32, blank=True, default="")
    ref_key = models.CharField(max_length=255, blank=True, default="", db_index=True)
    lifecycle_status = models.CharField(max_length=24, default="open", db_index=True)
    is_disputed = models.BooleanField(default=False, db_index=True)
    dispute_reason = models.TextField(blank=True, default="")
    resolution_basis = models.CharField(max_length=24, blank=True, default="", db_index=True)
    unclear_aspect = models.CharField(max_length=24, blank=True, default="")
    sensor_visibility = models.CharField(max_length=24, blank=True, default="")
    ruling_label = models.CharField(max_length=128, blank=True, default="")
    ruling_attributes = models.JSONField(default=dict, blank=True)
    ruling_note = models.TextField(blank=True, default="")
    cited_precedent = models.ForeignKey(
        "cvat_ext.RulingPrecedent",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cited_issues",
    )
    precedent_match_status = models.CharField(max_length=24, blank=True, default="", db_index=True)
    is_dismissed_fp = models.BooleanField(default=False, db_index=True)
    dismissed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    dismiss_reason = models.TextField(blank=True, default="")
    dismissed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "cvat_ext_issue_category_meta"


class JobQcInspectionState(models.Model):
    job = models.ForeignKey(
        "engine.Job",
        on_delete=models.CASCADE,
        related_name="qc_inspection_states",
    )
    review_round = models.PositiveIntegerField(default=1, db_index=True)
    role = models.CharField(max_length=24, db_index=True)
    inspected_cuboids = models.JSONField(default=list, blank=True)
    inspected_frames = models.JSONField(default=list, blank=True)
    cuboid_evidence = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "cvat_ext_job_qc_inspection_state"
        unique_together = [("job", "review_round", "role")]


class QcConfigOverride(models.Model):
    scope = models.CharField(max_length=16, db_index=True)
    scope_id = models.PositiveIntegerField(default=0, db_index=True)
    config_json = models.JSONField(default=dict, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "cvat_ext_qc_config_override"
        unique_together = [("scope", "scope_id")]


class RulingPrecedent(models.Model):
    code = models.CharField(max_length=32, unique=True, db_index=True)
    task = models.ForeignKey(
        "engine.Task",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="ruling_precedents",
    )
    source_issue = models.OneToOneField(
        "engine.Issue",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="originated_precedent",
    )
    defect_code = models.CharField(max_length=32, blank=True, default="", db_index=True)
    object_label = models.CharField(max_length=64, blank=True, default="", db_index=True)
    situation_tags = models.JSONField(default=list, blank=True)
    decision = models.TextField(blank=True, default="")
    guideline_rule = models.TextField(blank=True, default="")
    before_after_example = models.JSONField(default=dict, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    citation_count = models.PositiveIntegerField(default=0)
    conflict_group = models.CharField(max_length=64, blank=True, default="", db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "cvat_ext_ruling_precedent"
