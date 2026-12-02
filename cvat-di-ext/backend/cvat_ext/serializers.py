# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

from rest_framework import serializers


class IssueTaxonomyCodeSerializer(serializers.Serializer):
    code = serializers.CharField()
    name = serializers.CharField()
    category = serializers.CharField()
    category_title = serializers.CharField(required=False, allow_blank=True)
    owner = serializers.CharField()
    severity = serializers.CharField()
    enabled = serializers.BooleanField(required=False, default=True)
    short_code = serializers.CharField(required=False, allow_blank=True)
    target_scope = serializers.CharField(required=False, allow_blank=True)


class IssueTaxonomySerializer(serializers.Serializer):
    job_id = serializers.IntegerField(allow_null=True, required=False)
    task_id = serializers.IntegerField(allow_null=True, required=False)
    applied_job_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False
    )
    codes = IssueTaxonomyCodeSerializer(many=True)
    category_titles = serializers.DictField(child=serializers.CharField(), required=False)
    can_flag = serializers.BooleanField()
    user_role = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    can_flag_defects = serializers.BooleanField(required=False)
    can_resolve = serializers.BooleanField(required=False)
    can_adjudicate_escalation = serializers.BooleanField(required=False)
    can_review_workspace = serializers.BooleanField(required=False)
    can_mutate_annotations = serializers.BooleanField(required=False)


class DefectAnalyticsScopeSerializer(serializers.Serializer):
    project_id = serializers.IntegerField(allow_null=True)
    task_id = serializers.IntegerField(allow_null=True)
    job_id = serializers.IntegerField(allow_null=True)


class DefectAnalyticsRatesSerializer(serializers.Serializer):
    track_defect_rate = serializers.FloatField()
    defective_tracks = serializers.IntegerField()
    cuboid_frame_defect_rate = serializers.FloatField()
    defective_cuboid_frames = serializers.IntegerField()
    missing_object_density = serializers.FloatField()
    missing_objects = serializers.IntegerField()


class DefectAnalyticsCodeBreakdownSerializer(serializers.Serializer):
    code = serializers.CharField()
    total = serializers.IntegerField()
    open = serializers.IntegerField()
    addressed = serializers.IntegerField()
    resolved = serializers.IntegerField()
    not_an_issue = serializers.IntegerField()
    false_positive_rate = serializers.FloatField()
    false_positive_wilson_95 = serializers.ListField(
        child=serializers.FloatField(), min_length=2, max_length=2
    )


class DefectAnalyticsSerializer(serializers.Serializer):
    scope = DefectAnalyticsScopeSerializer()
    total_jobs = serializers.IntegerField()
    total_frames = serializers.IntegerField()
    total_tracks = serializers.IntegerField()
    total_cuboid_frames = serializers.IntegerField()
    total_issues = serializers.IntegerField()
    detached_track_issues = serializers.IntegerField()
    rates = DefectAnalyticsRatesSerializer()
    by_code = DefectAnalyticsCodeBreakdownSerializer(many=True)


class QcSamplingStatusSerializer(serializers.Serializer):
    job_id = serializers.IntegerField(allow_null=True)
    dimension = serializers.CharField()
    policy = serializers.CharField()
    qc_tier = serializers.CharField(required=False, default="l1_qc")
    review_round = serializers.IntegerField()
    cuboid_pool_scope = serializers.CharField(required=False, default="all_cuboids")
    round_rates = serializers.ListField(
        child=serializers.FloatField(), required=False, default=list
    )
    l1_round_rates = serializers.ListField(
        child=serializers.FloatField(), required=False, default=list
    )
    l2_round_rates = serializers.ListField(
        child=serializers.FloatField(), required=False, default=list
    )
    l2_job_sample_rate = serializers.FloatField(required=False, default=0.50)
    l2_job_sampled = serializers.BooleanField(required=False, default=True)
    l2_required = serializers.BooleanField(required=False, default=True)
    task_l2_sampled_jobs = serializers.IntegerField(required=False, default=0)
    task_total_jobs = serializers.IntegerField(required=False, default=0)
    target_cuboid_rate = serializers.FloatField(required=False, default=1.00)
    annotator_cuboid_rate = serializers.FloatField(required=False, default=1.00)
    annotator_required_cuboids = serializers.IntegerField(required=False, default=0)
    annotator_threshold_met = serializers.BooleanField(required=False, default=True)
    dept_head_cuboid_rate = serializers.FloatField(required=False, default=1.00)
    total_cuboids = serializers.IntegerField(required=False, default=0)
    required_cuboids = serializers.IntegerField(required=False, default=0)
    inspected_cuboids = serializers.IntegerField(required=False, default=0)
    inspected_cuboid_rate = serializers.FloatField(required=False, default=1.0)
    annotator_inspected_cuboids = serializers.IntegerField(required=False, default=0)
    annotator_coverage_pct = serializers.FloatField(required=False, default=100.0)
    uninspected_target_cuboids = serializers.ListField(
        child=serializers.DictField(), required=False, default=list
    )
    faulty_track_checks = serializers.ListField(
        child=serializers.DictField(), required=False, default=list
    )
    faulty_track_frames_complete = serializers.BooleanField(required=False, default=True)
    threshold_met = serializers.BooleanField(required=False, default=True)
    frame_threshold_met = serializers.BooleanField(required=False, default=True)
    l1_configurable = serializers.BooleanField(required=False, default=False)
    require_all_track_frames = serializers.BooleanField(required=False, default=True)
    require_all_job_frames = serializers.BooleanField(required=False, default=False)
    warning_active = serializers.BooleanField(required=False, default=False)
    total_frames = serializers.IntegerField()
    required_frames = serializers.IntegerField()
    target_sample_frames = serializers.ListField(child=serializers.IntegerField())
    inspected_frames = serializers.IntegerField()
    inspected_sample_frames = serializers.IntegerField(required=False, default=0)
    inspected_frame_numbers = serializers.ListField(child=serializers.IntegerField())
    defective_sampled_frames = serializers.IntegerField()
    sample_defect_rate = serializers.FloatField()
    max_defective_sample_rate = serializers.FloatField()
    min_dwell_ms = serializers.IntegerField()
    rework_count = serializers.IntegerField(required=False, default=0)
    max_rework_count = serializers.IntegerField(required=False, default=1)
    can_request_rework = serializers.BooleanField(required=False, default=True)
    rework_recommended = serializers.BooleanField()
    lot_rejected = serializers.BooleanField()
    passed = serializers.BooleanField()


ROOT_CAUSE_CHOICES = (
    "",
    "annotator_error",
    "prelabel_bias",
    "guideline_gap",
    "sensor_occlusion",
)


class IssueQcTransitionRequestSerializer(serializers.Serializer):
    transition = serializers.ChoiceField(
        choices=(
            "resolve",
            "resolve_consensus",
            "resolve_customer",
            "adjudicate_ruling",
            "reopen",
            "addressed",
            "reject_fix",
            "not_an_issue",
            "dismiss_prelabel_fp",
            "unclear",
            "qc_fixed",
            "edit_defect",
        )
    )
    detail = serializers.CharField(required=False, allow_blank=True, max_length=240)
    defect_code = serializers.CharField(required=False, allow_blank=True, max_length=32)
    severity = serializers.ChoiceField(
        choices=("minor", "major", "critical"),
        required=False,
        allow_blank=True,
    )
    message = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    params = serializers.DictField(required=False)
    frames = serializers.ListField(
        child=serializers.IntegerField(min_value=0),
        required=False,
        allow_empty=True,
    )
    position = serializers.ListField(
        child=serializers.FloatField(),
        required=False,
    )
    frame = serializers.IntegerField(required=False, min_value=0)
    ruling_label = serializers.CharField(required=False, allow_blank=True, max_length=128)
    ruling_attributes = serializers.DictField(required=False, default=dict)
    root_cause = serializers.ChoiceField(
        choices=ROOT_CAUSE_CHOICES,
        required=False,
        allow_blank=True,
    )
    return_job_to_annotator = serializers.BooleanField(required=False, default=False)
    confirm_no_object = serializers.BooleanField(required=False, default=False)
    confirm_unchanged_reason = serializers.CharField(required=False, allow_blank=True, max_length=240)
    precedent_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    precedent_code = serializers.CharField(required=False, allow_blank=True, max_length=32)
    situation_tags = serializers.ListField(
        child=serializers.CharField(max_length=48),
        required=False,
        default=list,
    )
    guideline_rule = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    promote_to_precedent = serializers.BooleanField(required=False, default=False)
    before_after_example = serializers.DictField(required=False, default=dict)


class JobQcStageTransitionRequestSerializer(serializers.Serializer):
    action = serializers.ChoiceField(
        choices=(
            "advance",
            "reject",
            "start_work",
            "submit_for_review",
            "return_for_rework",
            "return_to_annotator",
            "recall_from_annotator",
            "escalate_l2",
            "accept_l1",
            "accept_final",
        )
    )
    reason = serializers.CharField(required=False, allow_blank=True, default="")
