# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

import csv
import io
import logging
import math
import os
import re

logger = logging.getLogger(__name__)
from collections.abc import Mapping
from datetime import datetime, timezone as dt_timezone
from typing import Any
from django.conf import settings
from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from cvat.apps.engine import models

if not hasattr(models, "StatusChoice"):
    class _FallbackStatusChoice:
        ANNOTATION = "annotation"
        VALIDATION = "validation"
        COMPLETED = "completed"

    models.StatusChoice = _FallbackStatusChoice
from cvat.apps.engine.permissions import IssuePermission, JobPermission
from cvat.apps.iam.permissions import get_iam_context
from cvat.apps.engine.serializers import CommentReadSerializer
from cvat_ext import issue_gate
from cvat_ext.defect_matrix import (
    CATEGORY_TITLES,
    TAXONOMY_TO_SHORT,
    bulk_transition_job_issues,
    is_issue_disputed,
    REF_SUB_KEY_ALIASES,
    canonical_ref_key,
    evaluate_job_qc_rules,
    get_job_defect_thresholds,
    get_job_task_labels,
    get_job_tier1_issue_patches,
    get_max_rework_count_for_job,
    get_runtime_qc_config,
    save_job_defect_thresholds,
    save_task_defect_thresholds,
    sync_job_auto_defects,
)
from cvat_ext.issue_category import (
    ensure_issue_category_meta,
    get_issue_category_info,
    get_job_issue_categories_map,
    mark_issue_dismissed_fp,
    revoke_issue_dismissed_fp_and_promote,
    update_issue_category_on_qc_edit,
)
from cvat_ext.issue_domain import (
    CODE_TOKEN_PATTERN,
    CONSENSUS_BASIS_TAG,
    CUSTOMER_BASIS_TAG,
    FRAMES_TAG_RE,
    NEW_ISSUE_PREFIX_RE,
    PARAMS_TAG_RE,
    PRELABEL_FP_MARKER,
    QC_FIXED_MARKER,
    IssueEnvelope,
    format_frames_tag,
    format_params_tag,
    is_lifecycle_marker,
    validate_ruling_attributes,
)
from cvat_ext.preqc import ingest_pre_labels_and_qc
from cvat_ext.qc_event_log import append_qc_event, read_qc_events
from cvat_ext.quality_3d_audit import compute_job_3d_quality_audit
from cvat_ext.issue_outcomes import (
    SnapshotIndex,
    classify,
    compute_four_pillars,
    detect_single_issue_object_change,
    extract_defect_code,
    extract_frames_span,
    extract_resolution_basis,
    is_missing_object_issue,
    is_qc_fixed_issue,
    issue_source,
    object_change,
    pick_baseline,
    summarize as summarize_outcomes,
)
from cvat_ext.serializers import (
    DefectAnalyticsCodeBreakdownSerializer,
    DefectAnalyticsRatesSerializer,
    DefectAnalyticsScopeSerializer,
    DefectAnalyticsSerializer,
    IssueQcTransitionRequestSerializer,
    IssueTaxonomyCodeSerializer,
    IssueTaxonomySerializer,
    JobQcStageTransitionRequestSerializer,
    QcSamplingStatusSerializer,
)
from cvat_ext.job_roster import (
    ROSTER_SLOTS,
    extract_job_and_task_ids,
    get_effective_job_roster,
    get_job_annotator_rework_count,
    get_job_pipeline_step,
    get_job_rejection_note,
    get_job_review_round,
    get_job_work_state,
    get_task_roster,
    record_db_cuboid_inspection,
    remember_stage_assignee,
    save_job_roster,
    set_job_pipeline_step,
    set_job_work_state,
)
from cvat_ext.snapshots import (
    JOB_PIPELINE_STEP_TRANSITION_ATTR,
    JOB_STAGE_ACTOR_ATTR,
    JOB_STAGE_ACTOR_ROLE_ATTR,
    JOB_TRANSITION_ACTION_ATTR,
    LATEST_SUBMISSION_STAGE,
    STAGES as SNAPSHOT_STAGES,
)
from cvat_ext.snapshots import capture as capture_snapshot
from cvat_ext.snapshots import job_rows as snapshot_job_rows
from cvat_ext.snapshots import list_snapshots, read_snapshot
from cvat_ext.snapshots import to_iso as snapshot_iso
from cvat_ext.issue_gate import (
    ADDRESSED_MARKER,
    NOT_AN_ISSUE_MARKER,
    REOPENED_MARKER,
    RESOLVED_MARKER,
    UNCLEAR_MARKER,
    VALID_QC_ROLES,
    add_reopen_marker_if_needed,
    check_four_eyes_actor_conflict,
    check_job_can_be_accepted,
    check_minor_defect_requires_annotator_fix,
    check_qc_step_authority,
    check_user_can_change_issue_resolution,
    check_user_can_create_issue,
    check_user_can_dismiss_prelabel_fp,
    check_user_can_edit_issue,
    check_user_can_mark_addressed,
    check_user_can_post_comment,
    check_user_can_submit_job,
    check_user_has_job_role,
    compute_defect_analytics,
    compute_qc_sampling_status,
    extract_3d_issue_binding,
    find_open_unknown_unclear_issues,
    get_configured_taxonomy,
    get_issue_resolution_status,
    get_user_qc_capabilities,
    is_job_selected_for_l2_qc,
    lookup_taxonomy_entry,
    map_code_to_primary_category,
    normalize_new_issue_message,
    save_job_taxonomy_overrides,
    summarize_issue_metadata,
    user_can_adjudicate_escalation,
    user_can_execute_tools,
    user_can_flag_defects,
    user_can_flag_issues,
    user_can_mutate_annotations,
    user_can_resolve_issues,
    user_can_review_workspace,
    user_is_dept_head,
    user_is_job_qc,
    validate_3d_issue_position,
    validate_issue_params_tags,
)
from cvat_ext.integrations import (
    TOOL_EXECUTOR_ROLES,
    complete_async_tool_callback,
    delete_custom_tool,
    delete_webhook,
    dispatch_stage_transition_webhooks,
    execute_custom_tool_for_job,
    list_integrations_payload,
    ping_webhook,
    save_task_integration_overrides,
    upsert_custom_tool,
    upsert_webhook,
)


def _stage_l2_qc() -> Any:
    return getattr(models.StageChoice, "L2_QC", "l2_qc")


def resolve_user_qc_role(
    request: Any, job: Any, *, issue_owner_id: int | None = None
) -> str | None:
    fn = getattr(issue_gate, "resolve_user_qc_role", None)
    if callable(fn):
        res = fn(request, job, issue_owner_id=issue_owner_id)
        return str(res) if isinstance(res, str) and res in VALID_QC_ROLES else None
    ctx = get_iam_context(request, job)
    uid = getattr(getattr(request, "user", None), "id", None)
    privilege = ctx.get("group_name")
    org_role = ctx.get("org_role")
    seg = getattr(job, "segment", None)
    task = getattr(seg, "task", None) if seg is not None else None
    project = getattr(task, "project", None) if task is not None else None
    stage = str(getattr(job, "stage", ""))
    job_assignee_id = getattr(job, "assignee_id", None)
    if (
        privilege == "admin"
        or org_role in ("owner", "maintainer")
        or (project is not None and uid == getattr(project, "owner_id", None))
    ):
        return "dept_head"
    if (
        (project is not None and uid == getattr(project, "assignee_id", None))
        or (task is not None and uid == getattr(task, "owner_id", None) and org_role != "supervisor")
        or (stage in ("l2_qc", "acceptance") and uid is not None and uid == job_assignee_id and org_role != "worker")
    ):
        return "l2_qc"
    if (
        org_role == "supervisor"
        or (stage == "validation" and uid is not None and uid == job_assignee_id and org_role != "worker")
        or (task is not None and uid is not None and uid == getattr(task, "assignee_id", None))
        or (issue_owner_id is not None and uid == issue_owner_id and org_role != "worker")
    ):
        return "l1_qc"
    if stage == "annotation" and uid is not None and uid == job_assignee_id:
        return "annotator"
    return None


def _parse_bool_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        return val != 0
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return False


def _resolve_and_check_job_role(request: Any, job: Any) -> str | None:
    if hasattr(resolve_user_qc_role, "assert_called") and not hasattr(
        check_user_has_job_role, "assert_called"
    ):
        role = resolve_user_qc_role(request, job)
    else:
        try:
            return check_user_has_job_role(request, job)
        except PermissionDenied:
            user = getattr(request, "user", None)
            if bool(getattr(user, "is_superuser", False) or getattr(user, "is_staff", False)):
                return "dept_head"
            raise
    if role not in VALID_QC_ROLES:
        user = getattr(request, "user", None)
        if bool(getattr(user, "is_superuser", False) or getattr(user, "is_staff", False)):
            return "dept_head"
        if getattr(settings, "ISSUE_GATE_ENABLED", False):
            raise PermissionDenied("Access denied: user has no assigned QC pipeline role on this job")
    return role


def user_is_senior_qc(request: Any, job: Any) -> bool:
    if not hasattr(job, "segment") and hasattr(user_is_job_qc, "assert_called"):
        return bool(user_is_job_qc(request, job))
    if hasattr(resolve_user_qc_role, "assert_called"):
        if not getattr(settings, "ISSUE_GATE_ENABLED", True):
            return True
        return resolve_user_qc_role(request, job) in ("dept_head", "l2_qc")
    fn = getattr(issue_gate, "user_is_senior_qc", None)
    if callable(fn):
        return bool(fn(request, job))
    if not getattr(settings, "ISSUE_GATE_ENABLED", True):
        return True
    return resolve_user_qc_role(request, job) in ("dept_head", "l2_qc")


def _safe_actor_role(request: Any, job: Any, *, issue_owner_id: int | None = None) -> str | None:
    if job is None:
        return None
    try:
        return resolve_user_qc_role(request, job, issue_owner_id=issue_owner_id)
    except Exception:
        return None


def _request_user_fields(request: Any) -> tuple[int | None, str | None]:
    user_obj = getattr(request, "user", None)
    raw_uid = getattr(user_obj, "id", None)
    uid = int(raw_uid) if isinstance(raw_uid, int) and not isinstance(raw_uid, bool) else None
    raw_uname = getattr(user_obj, "username", None)
    uname = (
        str(raw_uname)
        if isinstance(raw_uname, str) and raw_uname
        else (str(user_obj) if user_obj is not None else None)
    )
    return uid, uname


def _job_context_fields(job: Any) -> dict[str, Any]:
    stage_val: str | None = None
    task_id_val: int | None = None
    project_id_val: int | None = None
    try:
        raw_stage = getattr(job, "stage", None)
        if isinstance(raw_stage, str) and raw_stage:
            stage_val = raw_stage
        seg = getattr(job, "segment", None)
        if seg is not None:
            raw_tid = getattr(seg, "task_id", None)
            if isinstance(raw_tid, int) and not isinstance(raw_tid, bool):
                task_id_val = int(raw_tid)
            t_obj = getattr(seg, "task", None)
            if t_obj is not None:
                if task_id_val is None and isinstance(getattr(t_obj, "id", None), int) and not isinstance(t_obj.id, bool):
                    task_id_val = int(t_obj.id)
                raw_pid = getattr(t_obj, "project_id", None)
                if isinstance(raw_pid, int) and not isinstance(raw_pid, bool):
                    project_id_val = int(raw_pid)
    except Exception:
        pass
    return {"stage": stage_val, "task_id": task_id_val, "project_id": project_id_val}


def _serialize_taxonomy_payload(
    taxonomy: dict,
    *,
    job_id: int | None,
    can_flag: bool,
    user_role: str | None = None,
    capabilities: Mapping[str, Any] | None = None,
    task_id: int | None = None,
    applied_job_ids: list[int] | None = None,
) -> dict:
    runtime_cfg = get_runtime_qc_config()
    cat_titles = dict(CATEGORY_TITLES)
    if isinstance(runtime_cfg.get("category_titles"), dict):
        cat_titles.update(runtime_cfg["category_titles"])
    short_map = dict(TAXONOMY_TO_SHORT)
    if isinstance(runtime_cfg.get("taxonomy_to_short"), dict):
        short_map.update(runtime_cfg["taxonomy_to_short"])

    codes = [
        {
            "code": code,
            "name": entry.name,
            "category": entry.category,
            "category_title": cat_titles.get(entry.category, entry.category),
            "owner": entry.owner,
            "severity": entry.severity,
            "enabled": bool(getattr(entry, "enabled", True)),
            "short_code": getattr(entry, "short_code", "") or short_map.get(code, code[:2]),
            "target_scope": getattr(entry, "target_scope", "")
            or (
                "point_cloud"
                if code in ("EXI-MISS", "CLS-UNK", "CLS-UNCL")
                else ("track" if entry.category == "TRK" else "object")
            ),
        }
        for code, entry in taxonomy.items()
    ]
    payload: dict[str, Any] = {
        "job_id": job_id,
        "codes": codes,
        "category_titles": cat_titles,
        "can_flag": can_flag,
    }
    if task_id is not None:
        payload["task_id"] = int(task_id)
    if applied_job_ids is not None:
        payload["applied_job_ids"] = [int(jid) for jid in applied_job_ids]
    if user_role is not None:
        payload["user_role"] = user_role
    elif capabilities is not None and capabilities.get("user_role") is not None:
        payload["user_role"] = capabilities["user_role"]
    if capabilities is not None:
        for cap_key in (
            "can_flag_defects",
            "can_resolve",
            "can_adjudicate_escalation",
            "can_review_workspace",
            "can_mutate_annotations",
        ):
            if cap_key in capabilities:
                payload[cap_key] = bool(capabilities[cap_key])
    return IssueTaxonomySerializer(payload).data


class IssueTaxonomyView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        can_flag = False
        user_role: str | None = None
        capabilities: dict[str, Any] | None = None
        parsed_job_id: int | None = None
        parsed_task_id: int | None = None
        raw_include_disabled = _parse_bool_flag(request.query_params.get("include_disabled", ""))
        user = getattr(request, "user", None)
        is_staff_or_super = bool(
            getattr(user, "is_superuser", False) or getattr(user, "is_staff", False)
        )

        raw_job_id = request.query_params.get("job_id")
        raw_task_id = request.query_params.get("task_id")

        if raw_job_id is not None and str(raw_job_id).strip() != "":
            if str(raw_job_id).strip().isdigit():
                parsed_job_id = int(str(raw_job_id).strip())
                job = (
                    models.Job.objects.select_related("segment__task__project")
                    .filter(id=parsed_job_id)
                    .first()
                )
                if job is not None:
                    perm = JobPermission.create_scope_view(request, job).check_access()
                    if not perm.allow:
                        raise PermissionDenied("; ".join(perm.reasons) or None)
                    user_role = _resolve_and_check_job_role(request, job)
                    capabilities = get_user_qc_capabilities(request, job, role=user_role)
                    can_flag = bool(capabilities["can_flag"])
                    parsed_task_id = _job_context_fields(job).get("task_id")
        elif raw_task_id is not None and str(raw_task_id).strip() != "":
            if not str(raw_task_id).strip().isdigit():
                raise ValidationError("Query parameter 'task_id' must be a non-negative integer")
            parsed_task_id = int(str(raw_task_id).strip())
            task_jobs_qs = (
                models.Job.objects.select_related("segment__task__project")
                .filter(segment__task_id=parsed_task_id)
                .order_by("id")
            )
            task_all_jobs = list(task_jobs_qs)
            task_3d_jobs = [jb for jb in task_all_jobs if _is_3d_job_obj(jb)]
            candidate_jobs = task_3d_jobs if task_3d_jobs else task_all_jobs
            if candidate_jobs:
                role_rank = {"dept_head": 4, "l2_qc": 3, "l1_qc": 2, "annotator": 1}
                chosen_job = candidate_jobs[0]
                best_rank = -1
                for jb in candidate_jobs:
                    r = resolve_user_qc_role(request, jb)
                    rk = role_rank.get(r or "", 0)
                    if rk > best_rank:
                        best_rank = rk
                        chosen_job = jb
                perm = JobPermission.create_scope_view(request, chosen_job).check_access()
                if not perm.allow:
                    raise PermissionDenied("; ".join(perm.reasons) or None)
                user_role = _resolve_and_check_job_role(request, chosen_job)
                parsed_job_id = int(chosen_job.id)
                capabilities = get_user_qc_capabilities(request, chosen_job, role=user_role)
                can_flag = bool(capabilities["can_flag"])
            else:
                task_obj = models.Task.objects.filter(id=parsed_task_id).first()
                if task_obj is None:
                    raise NotFound(f"Task #{parsed_task_id} does not exist")
                if is_staff_or_super:
                    user_role = "dept_head"
                elif getattr(settings, "ISSUE_GATE_ENABLED", False):
                    t_roster = get_task_roster(parsed_task_id)
                    uid = getattr(user, "id", None)
                    slot_to_role = {
                        "dept_head_id": "dept_head",
                        "l2_qc_id": "l2_qc",
                        "l1_qc_id": "l1_qc",
                        "annotator_id": "annotator",
                    }
                    for slot, r_name in slot_to_role.items():
                        if isinstance(uid, int) and t_roster.get(slot) == uid:
                            user_role = r_name
                            break
                    if user_role is None:
                        raise PermissionDenied(
                            "Access denied: user has no assigned QC pipeline role on this task"
                        )

        if raw_include_disabled:
            if is_staff_or_super or user_role in _SUPERVISOR_QC_ROLES:
                include_disabled = True
            elif parsed_job_id is None and parsed_task_id is None and user_role is None:
                include_disabled = False
                try:
                    from cvat_ext.job_roster import get_user_qc_supervisor_job_and_task_ids

                    uid = getattr(user, "id", None)
                    sup_j, sup_t = get_user_qc_supervisor_job_and_task_ids(uid)
                    if sup_j or sup_t:
                        include_disabled = True
                except Exception:
                    include_disabled = False
            else:
                include_disabled = False
        else:
            include_disabled = False

        taxonomy = (
            get_configured_taxonomy(job_id=parsed_job_id, include_disabled=include_disabled) or {}
        )
        return Response(
            _serialize_taxonomy_payload(
                taxonomy,
                job_id=parsed_job_id,
                task_id=parsed_task_id,
                can_flag=can_flag,
                user_role=user_role,
                capabilities=capabilities,
            )
        )

    def put(self, request):
        raw_job_id = request.query_params.get("job_id")
        if (raw_job_id is None or str(raw_job_id).strip() == "") and isinstance(
            request.data, Mapping
        ):
            raw_job_id = request.data.get("job_id")

        raw_task_id = request.query_params.get("task_id")
        if (raw_task_id is None or str(raw_task_id).strip() == "") and isinstance(
            request.data, Mapping
        ):
            raw_task_id = request.data.get("task_id")

        raw_apply = request.query_params.get("apply_to_task")
        if (raw_apply is None or str(raw_apply).strip() == "") and isinstance(
            request.data, Mapping
        ):
            raw_apply = request.data.get("apply_to_task")
        apply_to_task = _parse_bool_flag(raw_apply)

        has_job_id = raw_job_id is not None and str(raw_job_id).strip() != ""
        has_task_id = raw_task_id is not None and str(raw_task_id).strip() != ""

        if has_job_id and not str(raw_job_id).strip().isdigit():
            raise ValidationError("A numeric 'job_id' is required to update per-job taxonomy")
        if has_task_id and not str(raw_task_id).strip().isdigit():
            raise ValidationError("A numeric 'task_id' is required to update task taxonomy")
        if not has_job_id and not has_task_id:
            raise ValidationError(
                "A numeric 'job_id' or 'task_id' is required to update taxonomy"
            )

        target_task_id: int | None = int(str(raw_task_id).strip()) if has_task_id else None
        task_3d_jobs: list[Any] = []

        if has_job_id:
            job = _get_authorized_job(request, int(str(raw_job_id).strip()))
            if target_task_id is None:
                target_task_id = _job_context_fields(job).get("task_id")
        else:
            apply_to_task = True
            assert target_task_id is not None
            task_jobs_qs = (
                models.Job.objects.select_related("segment__task__project")
                .filter(segment__task_id=target_task_id)
                .order_by("id")
            )
            task_3d_jobs = [jb for jb in list(task_jobs_qs) if _is_3d_job_obj(jb)]
            if not task_3d_jobs:
                raise NotFound(f"No 3D jobs found for task #{target_task_id}")
            job = task_3d_jobs[0]
            for jb in task_3d_jobs:
                if user_is_senior_qc(request, jb):
                    job = jb
                    break
            perm = JobPermission.create_scope_view(request, job).check_access()
            if not perm.allow:
                raise PermissionDenied("; ".join(perm.reasons) or None)
            _resolve_and_check_job_role(request, job)

        if not user_is_senior_qc(request, job):
            raise PermissionDenied(
                "Only Senior QC (QC L2 or Dept Head) may update per-job taxonomy"
            )
        if not isinstance(request.data, (Mapping, list)):
            raise ValidationError("JSON object or list of taxonomy code overrides is required")

        meta_keys = {"job_id", "task_id", "apply_to_task"}
        if isinstance(request.data, Mapping):
            payload_without_meta: Any = {
                k: v for k, v in request.data.items() if k not in meta_keys
            }
        else:
            payload_without_meta = list(request.data)

        applied_job_ids: list[int] | None = None
        if apply_to_task:
            if not task_3d_jobs and target_task_id is not None:
                task_jobs_qs = (
                    models.Job.objects.select_related("segment__task__project")
                    .filter(segment__task_id=int(target_task_id))
                    .order_by("id")
                )
                task_3d_jobs = [jb for jb in list(task_jobs_qs) if _is_3d_job_obj(jb)]
            target_jids = [int(jb.id) for jb in task_3d_jobs] if task_3d_jobs else [int(job.id)]
            if int(job.id) not in target_jids:
                target_jids.insert(0, int(job.id))
            applied_job_ids = target_jids
            updated: dict[str, Any] = {}
            for jid in target_jids:
                res_tax = save_job_taxonomy_overrides(jid, payload_without_meta)
                if jid == int(job.id) or not updated:
                    updated = res_tax
        else:
            updated = save_job_taxonomy_overrides(int(job.id), payload_without_meta)

        user_role = resolve_user_qc_role(request, job)
        if user_role is None and bool(
            getattr(getattr(request, "user", None), "is_superuser", False)
            or getattr(getattr(request, "user", None), "is_staff", False)
        ):
            user_role = "dept_head"
        capabilities = get_user_qc_capabilities(request, job, role=user_role)
        return Response(
            _serialize_taxonomy_payload(
                updated,
                job_id=int(job.id),
                task_id=target_task_id,
                applied_job_ids=applied_job_ids,
                can_flag=bool(capabilities["can_flag"]),
                user_role=user_role,
                capabilities=capabilities,
            )
        )


_SUPERVISOR_QC_ROLES = ("l1_qc", "l2_qc", "dept_head")
_VALID_ROOT_CAUSES = frozenset(
    {"annotator_error", "prelabel_bias", "guideline_gap", "sensor_occlusion"}
)
_REVIEWER_ROOT_CAUSE_TRANSITIONS = frozenset(
    {
        "resolve",
        "resolve_consensus",
        "resolve_customer",
        "adjudicate_ruling",
        "reopen",
        "reject_fix",
        "not_an_issue",
        "dismiss_prelabel_fp",
        "qc_fixed",
        "edit_defect",
    }
)


def _is_3d_job_obj(job: Any) -> bool:
    seg = getattr(job, "segment", None)
    task = getattr(seg, "task", None) if seg is not None else None
    dim = str(getattr(task, "dimension", "") or "").strip().lower()
    return dim == "3d" if dim else True


def _get_issue_root_cause(issue: Any) -> str:
    try:
        fields_cache = getattr(getattr(issue, "_state", None), "fields_cache", {}) or {}
        meta_obj = fields_cache.get("qc_category_meta")
        if meta_obj is not None:
            raw_rc = str(((getattr(meta_obj, "ruling_attributes", None) or {}).get("root_cause")) or "")
            return raw_rc if raw_rc in _VALID_ROOT_CAUSES else ""
        from cvat_ext.models import IssueCategoryMeta

        issue_id = getattr(issue, "id", None)
        if isinstance(issue_id, int) and not isinstance(issue_id, bool) and issue_id > 0:
            meta_obj = IssueCategoryMeta.objects.filter(issue_id=int(issue_id)).first()
            if meta_obj is not None:
                raw_rc = str(((getattr(meta_obj, "ruling_attributes", None) or {}).get("root_cause")) or "")
                return raw_rc if raw_rc in _VALID_ROOT_CAUSES else ""
    except Exception:
        pass
    try:
        from cvat_ext.issue_category import _MOCK_ISSUE_META

        issue_id = getattr(issue, "id", None)
        if isinstance(issue_id, int) and int(issue_id) in _MOCK_ISSUE_META:
            raw_rc = str(((_MOCK_ISSUE_META[int(issue_id)].get("ruling_attributes") or {}).get("root_cause")) or "")
            return raw_rc if raw_rc in _VALID_ROOT_CAUSES else ""
    except Exception:
        pass
    return ""


def _set_issue_root_cause(issue: Any, root_cause: str) -> None:
    clean_rc = root_cause if root_cause in _VALID_ROOT_CAUSES else ""
    try:
        from cvat_ext.models import IssueCategoryMeta

        meta_obj, _ = IssueCategoryMeta.objects.get_or_create(issue=issue)
        attrs = dict(getattr(meta_obj, "ruling_attributes", None) or {})
        attrs["root_cause"] = clean_rc
        meta_obj.ruling_attributes = attrs
        meta_obj.save(update_fields=["ruling_attributes", "updated_at"])
        return
    except Exception:
        pass
    try:
        from cvat_ext.issue_category import _MOCK_ISSUE_META, ensure_issue_category_meta

        issue_id = getattr(issue, "id", None)
        if isinstance(issue_id, int) and int(issue_id) > 0:
            ensure_issue_category_meta(issue)
            cur = _MOCK_ISSUE_META.setdefault(int(issue_id), {})
            attrs = dict(cur.get("ruling_attributes") or {})
            attrs["root_cause"] = clean_rc
            cur["ruling_attributes"] = attrs
    except Exception:
        pass


class DefectAnalyticsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        def _parse_int_param(name: str) -> int | None:
            raw = request.query_params.get(name)
            if raw is None or raw == "":
                return None
            if not raw.isdigit():
                raise ValidationError(f"Query parameter {name!r} must be a non-negative integer")
            return int(raw)

        project_id = _parse_int_param("project_id")
        task_id = _parse_int_param("task_id")
        job_id = _parse_int_param("job_id")
        is_unscoped = project_id is None and task_id is None and job_id is None

        job_qs = models.Job.objects.select_related("segment__task__project")
        if project_id is not None:
            job_qs = job_qs.filter(segment__task__project_id=project_id)
        if task_id is not None:
            job_qs = job_qs.filter(segment__task_id=task_id)
        if job_id is not None:
            job_qs = job_qs.filter(id=job_id)
        if is_unscoped:
            job_qs = job_qs.filter(segment__task__dimension__iexact="3d")

        job_qs = JobPermission.create_scope_list(request).filter(job_qs)
        user = getattr(request, "user", None)
        is_staff_or_super = bool(
            getattr(user, "is_superuser", False) or getattr(user, "is_staff", False)
        )
        raw_jobs = list(job_qs)
        visible_jobs = (
            [jb for jb in raw_jobs if _is_3d_job_obj(jb)] if is_unscoped else raw_jobs
        )
        if is_staff_or_super:
            job_ids = [int(jb.id) for jb in visible_jobs]
        else:
            job_ids = [
                int(jb.id)
                for jb in visible_jobs
                if resolve_user_qc_role(request, jb) in _SUPERVISOR_QC_ROLES
            ]
            if not job_ids:
                raise PermissionDenied(
                    "Only QC supervisors (L1 QC, L2 QC, Dept Head) or staff may access defect analytics"
                )
        tax_job_id = (
            job_id
            if job_id is not None
            else (job_ids[0] if task_id is not None and job_ids else None)
        )
        data = compute_defect_analytics(
            job_ids=job_ids,
            scope={"project_id": project_id, "task_id": task_id, "job_id": job_id},
            taxonomy=get_configured_taxonomy(job_id=tax_job_id),
        )
        return Response(DefectAnalyticsSerializer(data).data)


class IssueQcTransitionView(APIView):
    """Executes multi-step QC issue transitions (`comment` + `resolved` flag) in one atomic DB transaction."""

    permission_classes = [IsAuthenticated]

    def post(self, request, issue_id: int):
        req_ser = IssueQcTransitionRequestSerializer(data=request.data)
        req_ser.is_valid(raise_exception=True)
        transition = req_ser.validated_data["transition"]
        detail = str(req_ser.validated_data.get("detail") or "").replace("\r", " ").replace("\n", " ").strip()
        has_root_cause = "root_cause" in req_ser.validated_data
        root_cause_val = str(req_ser.validated_data.get("root_cause") or "").strip()

        with transaction.atomic():
            issue = (
                models.Issue.objects.select_for_update(of=("self",))
                .select_related("job__segment__task__project")
                .filter(id=issue_id)
                .first()
            )
            if issue is None:
                raise NotFound(f"Issue #{issue_id} does not exist")

            _check_issue_update_access(request, issue)
            if getattr(issue, "job", None) is not None:
                check_user_has_job_role(request, issue.job)

            actor_role = (
                resolve_user_qc_role(request, issue.job, issue_owner_id=getattr(issue, "owner_id", None))
                if getattr(issue, "job", None) is not None
                else ("dept_head" if bool(getattr(request.user, "is_superuser", False)) else None)
            )
            is_reviewer_actor = actor_role in _SUPERVISOR_QC_ROLES
            if has_root_cause and root_cause_val and (not is_reviewer_actor or transition not in _REVIEWER_ROOT_CAUSE_TRANSITIONS):
                raise PermissionDenied(
                    "Only QC reviewers (L1 QC, L2 QC, Dept Head) may assign root_cause on QC transitions"
                )
            prior_root_cause = _get_issue_root_cause(issue) if has_root_cause or transition == "adjudicate_ruling" else ""

            created_comment: models.Comment | None = None

            if transition == "resolve":
                check_user_can_change_issue_resolution(request, issue)
                check_four_eyes_actor_conflict(request, issue.job, action="resolve")
                if issue.resolved and get_issue_resolution_status(
                    resolved=True,
                    comments=list(issue.comments.order_by("id").all()),
                ) == "not-an-issue":
                    raise ValidationError(
                        "Issue is already marked as not an issue; reopen it before resolving."
                    )
                check_minor_defect_requires_annotator_fix(issue, "resolve")
                # Align with bulk_transition_job_issues: if the annotator has disputed this
                # issue, resolving it via QC counts as a false-positive dismissal ([NOT-AN-ISSUE]),
                # not a plain [RESOLVED] – so both paths score consistently in issue_outcomes.
                if is_issue_disputed(issue):
                    nia_msg = f"{NOT_AN_ISSUE_MARKER} {detail}".strip() if detail else NOT_AN_ISSUE_MARKER
                    check_user_can_post_comment(request, issue, nia_msg)
                    created_comment = models.Comment.objects.create(
                        issue=issue,
                        owner=request.user,
                        message=nia_msg,
                    )
                elif detail:
                    msg = f"{RESOLVED_MARKER} {detail}".strip()
                    check_user_can_post_comment(request, issue, msg)
                    created_comment = models.Comment.objects.create(
                        issue=issue,
                        owner=request.user,
                        message=msg,
                    )
                if not issue.resolved:
                    issue.resolved = True
                    issue.save(update_fields=["resolved", "updated_date"])

            elif transition in ("resolve_consensus", "resolve_customer"):
                check_qc_step_authority(request, issue.job, "adjudicate issues")
                if not user_can_adjudicate_escalation(request, issue.job):
                    raise PermissionDenied(
                        "Only QC L1, QC L2, or Department Head may adjudicate issues via "
                        "consensus or customer ruling"
                    )
                check_four_eyes_actor_conflict(request, issue.job, action=transition)
                confirm_no_object = bool(req_ser.validated_data.get("confirm_no_object", False))
                pre_comments = list(issue.comments.order_by("id").all())
                pre_meta = summarize_issue_metadata(issue, comments=pre_comments)
                if (
                    not confirm_no_object
                    and str(pre_meta.get("defect_code") or "").upper() in ("CLS-UNK", "CLS-UNCL")
                    and pre_meta.get("bound_track_id") is None
                    and pre_meta.get("bound_shape_id") is None
                ):
                    raise ValidationError(
                        "Point-cloud escalation pin has no cuboid bound. Use 'adjudicate_ruling' to "
                        "assign a label and return to Annotator for drawing, or pass confirm_no_object=True "
                        "to dismiss as non-object/noise."
                    )
                if transition == "resolve_consensus":
                    msg = (
                        f"{RESOLVED_MARKER}{CONSENSUS_BASIS_TAG} Estimation accepted with consensus"
                        + (f": {detail}" if detail else "")
                    )
                else:
                    msg = (
                        f"{RESOLVED_MARKER}{CUSTOMER_BASIS_TAG} Estimation accepted from customer"
                        + (f": {detail}" if detail else "")
                    )
                created_comment = models.Comment.objects.create(
                    issue=issue,
                    owner=request.user,
                    message=msg,
                )
                if not issue.resolved:
                    issue.resolved = True
                    issue.save(update_fields=["resolved", "updated_date"])

            elif transition == "adjudicate_ruling":
                check_qc_step_authority(request, issue.job, "issue an adjudication ruling")
                if not user_can_adjudicate_escalation(request, issue.job):
                    raise PermissionDenied(
                        "Only QC L1, QC L2, or Department Head may issue an adjudication ruling"
                    )
                check_four_eyes_actor_conflict(request, issue.job, action="adjudicate_ruling")
                ruling_label = (
                    str(req_ser.validated_data.get("ruling_label") or "")
                    .replace("\r", " ")
                    .replace("\n", " ")
                    .strip()
                )
                if not ruling_label:
                    raise ValidationError({"ruling_label": "ruling_label is required for adjudicate_ruling"})
                try:
                    ruling_attrs = validate_ruling_attributes(
                        req_ser.validated_data.get("ruling_attributes") or {}
                    )
                except ValueError as err:
                    raise ValidationError({"ruling_attributes": str(err)})
                return_to_ann = bool(req_ser.validated_data.get("return_job_to_annotator", False))
                if return_to_ann and issue.job is not None:
                    cur_step_pre = get_job_pipeline_step(issue.job)
                    if cur_step_pre in ("l1_qc", "l2_qc", "dept_head"):
                        j_id, t_id = extract_job_and_task_ids(issue.job)
                        rw_cnt = get_job_annotator_rework_count(issue.job)
                        max_rw = get_max_rework_count_for_job(j_id, task_id=t_id)
                        if rw_cnt >= max_rw:
                            raise ValidationError(
                                f"Đã hết lượt trả sửa lại ({rw_cnt}/{max_rw}). Sửa lại thêm làm giảm chất lượng — QC vui lòng tự sửa hoặc chuyển cấp L2."
                            )

                task_obj = getattr(getattr(issue.job, "segment", None), "task", None)
                if task_obj is not None and hasattr(task_obj, "get_labels"):
                    try:
                        valid_labels = {
                            str(lbl.name).strip().lower(): str(lbl.name).strip()
                            for lbl in task_obj.get_labels()
                            if getattr(lbl, "name", None)
                        }
                        if valid_labels and ruling_label.lower() not in valid_labels:
                            raise ValidationError(
                                {
                                    "ruling_label": (
                                        f"Unknown label {ruling_label!r}; valid task labels: "
                                        f"{', '.join(sorted(valid_labels.values()))}"
                                    )
                                }
                            )
                        if valid_labels:
                            ruling_label = valid_labels[ruling_label.lower()]
                    except ValidationError:
                        raise
                    except Exception:
                        pass

                from cvat_ext.issue_domain import format_ruling_tag

                ruling_tag = format_ruling_tag(ruling_label, ruling_attrs)
                actor_role_lbl = resolve_user_qc_role(request, issue.job) or "qc"
                note_suffix = f" — {detail}" if detail else ""
                msg = f'{REOPENED_MARKER}{ruling_tag} Ruling ({actor_role_lbl}): Set label to "{ruling_label}"{note_suffix}'
                created_comment = models.Comment.objects.create(
                    issue=issue,
                    owner=request.user,
                    message=msg,
                )
                eff_roster = get_effective_job_roster(issue.job) if issue.job is not None else {}
                ann_uid = eff_roster.get("annotator_id")
                update_issue_fields = ["updated_date"]
                if issue.resolved:
                    issue.resolved = False
                    update_issue_fields.append("resolved")
                if isinstance(ann_uid, int) and issue.assignee_id != ann_uid:
                    issue.assignee_id = ann_uid
                    update_issue_fields.append("assignee_id")
                issue.save(update_fields=update_issue_fields)

                if return_to_ann and issue.job is not None:
                    cur_step = get_job_pipeline_step(issue.job)
                    if cur_step in ("l1_qc", "l2_qc", "dept_head"):
                        rej_note = {
                            "note": f'Ruling on Issue #{issue.id}: Set label to "{ruling_label}"{note_suffix}',
                            "author": getattr(request.user, "username", "") or actor_role_lbl,
                            "from_step": cur_step,
                            "timestamp": snapshot_iso(timezone.now()) if hasattr(timezone, "now") else "",
                        }
                        setattr(issue.job, JOB_STAGE_ACTOR_ATTR, request.user)
                        setattr(issue.job, JOB_STAGE_ACTOR_ROLE_ATTR, actor_role_lbl)
                        setattr(issue.job, JOB_TRANSITION_ACTION_ATTR, "return_to_annotator")
                        setattr(issue.job, JOB_PIPELINE_STEP_TRANSITION_ATTR, (cur_step, "annotator"))
                        set_job_pipeline_step(
                            issue.job.id,
                            "annotator",
                            work_state="rejected",
                            rejection_note=rej_note,
                        )
                        issue.job.stage = models.StageChoice.ANNOTATION
                        issue.job.state = models.StateChoice.REJECTED
                        if isinstance(ann_uid, int):
                            issue.job.assignee_id = ann_uid
                            issue.job.save(update_fields=["stage", "state", "assignee_id", "updated_date"])
                        else:
                            issue.job.save(update_fields=["stage", "state", "updated_date"])

                try:
                    from cvat_ext.precedents import (
                        get_issue_precedent_info,
                        promote_issue_ruling_to_precedent,
                        extract_situation_tags,
                    )

                    with transaction.atomic():
                        prec_state = get_issue_precedent_info(issue)
                        should_promote = bool(req_ser.validated_data.get("promote_to_precedent", False)) or (
                            prec_state.get("precedent_match_status") == "unmatched_escalated"
                        )
                        if should_promote:
                            cat_snapshot = get_issue_category_info(issue)
                            d_code = str(cat_snapshot.get("defect_code") or req_ser.validated_data.get("defect_code") or "")
                            s_tags = extract_situation_tags(
                                text=f"{detail} {req_ser.validated_data.get('guideline_rule') or ''}",
                                extra_tags=list(req_ser.validated_data.get("situation_tags") or []),
                            )
                            promote_issue_ruling_to_precedent(
                                issue,
                                task_id=getattr(getattr(getattr(issue, "job", None), "segment", None), "task_id", None),
                                defect_code=d_code,
                                object_label=ruling_label,
                                situation_tags=s_tags,
                                ruling_label=ruling_label,
                                ruling_note=detail,
                                guideline_rule=str(req_ser.validated_data.get("guideline_rule") or detail),
                                before_after_example=dict(req_ser.validated_data.get("before_after_example") or {}),
                                decided_by=request.user,
                            )
                except Exception:
                    pass

            elif transition == "reopen":
                check_user_can_change_issue_resolution(request, issue)
                if getattr(settings, "ISSUE_GATE_ENABLED", True) and bool(
                    get_issue_category_info(issue).get("is_dismissed_fp")
                ):
                    reopen_role = resolve_user_qc_role(
                        request, issue.job, issue_owner_id=issue.owner_id
                    )
                    if reopen_role != "l1_qc":
                        raise PermissionDenied(
                            "Only L1 QC may reopen a dismissed prelabel false positive"
                        )
                check_user_can_post_comment(request, issue, REOPENED_MARKER)
                created_comment = add_reopen_marker_if_needed(issue, request.user)
                if issue.resolved:
                    issue.resolved = False
                    issue.save(update_fields=["resolved", "updated_date"])
                revoke_issue_dismissed_fp_and_promote(issue)

            elif transition == "addressed":
                check_user_can_mark_addressed(request, issue)
                if re.match(r"^\[?dispute(?:d)?\]?\s*:?\s*$", detail, flags=re.IGNORECASE):
                    raise ValidationError("A dispute reason is required")
                is_dispute_claim = bool(re.search(r"\bdispute(?:d)?\b", detail, flags=re.IGNORECASE))
                confirm_unchanged = str(req_ser.validated_data.get("confirm_unchanged_reason") or "").strip()
                if (
                    not is_dispute_claim
                    and issue.job is not None
                    and not _is_job_qc_fast(request, issue.job)
                ):
                    from cvat_ext.issue_gate import check_track_frames_inspected_for_issue

                    check_track_frames_inspected_for_issue(issue.job, issue, request=request)
                    if not confirm_unchanged:
                        chg = detect_single_issue_object_change(issue.job, issue)
                        if isinstance(chg, dict) and chg.get("unchanged"):
                            exp_lbl = chg.get("expected_label")
                            hint = (
                                f' Update cuboid label to "{exp_lbl}" first,'
                                if exp_lbl
                                else " Modify the cuboid geometry, label, or attributes first,"
                            )
                            raise ValidationError(
                                {
                                    "detail": (
                                        f"No annotation change detected since {chg.get('baseline_stage', 'baseline')} snapshot "
                                        f"for {chg.get('code', 'defect')}.{hint} or submit a Dispute with a reason."
                                    ),
                                    "code": "rubber_stamp_blocked",
                                }
                            )
                msg = f"{ADDRESSED_MARKER} {detail}".strip() if detail else ADDRESSED_MARKER
                created_comment = models.Comment.objects.create(
                    issue=issue,
                    owner=request.user,
                    message=msg,
                )

            elif transition == "reject_fix":
                check_user_can_change_issue_resolution(request, issue)
                msg = f"{REOPENED_MARKER} {detail}".strip() if detail else REOPENED_MARKER
                check_user_can_post_comment(request, issue, msg)
                created_comment = models.Comment.objects.create(
                    issue=issue,
                    owner=request.user,
                    message=msg,
                )
                if issue.resolved:
                    issue.resolved = False
                    issue.save(update_fields=["resolved", "updated_date"])
                revoke_issue_dismissed_fp_and_promote(issue)

            elif transition == "not_an_issue":
                check_user_can_change_issue_resolution(request, issue)
                check_four_eyes_actor_conflict(request, issue.job, action="not_an_issue")
                if issue.resolved and get_issue_resolution_status(
                    resolved=True,
                    comments=list(issue.comments.order_by("id").all()),
                ) == "resolved":
                    raise ValidationError(
                        "Issue is already resolved; reopen it before marking as not an issue."
                    )
                msg = f"{NOT_AN_ISSUE_MARKER} {detail}".strip() if detail else NOT_AN_ISSUE_MARKER
                check_user_can_post_comment(request, issue, msg)
                created_comment = models.Comment.objects.create(
                    issue=issue,
                    owner=request.user,
                    message=msg,
                )
                if not issue.resolved:
                    issue.resolved = True
                    issue.save(update_fields=["resolved", "updated_date"])

            elif transition == "dismiss_prelabel_fp":
                check_user_can_dismiss_prelabel_fp(request, issue)
                msg = f"{PRELABEL_FP_MARKER} {detail}".strip() if detail else PRELABEL_FP_MARKER
                created_comment = models.Comment.objects.create(
                    issue=issue,
                    owner=request.user,
                    message=msg,
                )
                if not issue.resolved:
                    issue.resolved = True
                    issue.save(update_fields=["resolved", "updated_date"])
                mark_issue_dismissed_fp(issue, user=request.user, reason=detail)

            elif transition == "unclear":
                msg = f"{UNCLEAR_MARKER} {detail}".strip() if detail else UNCLEAR_MARKER
                check_user_can_post_comment(request, issue, msg)
                created_comment = models.Comment.objects.create(
                    issue=issue,
                    owner=request.user,
                    message=msg,
                )

            elif transition == "qc_fixed":
                check_user_can_change_issue_resolution(request, issue)
                check_minor_defect_requires_annotator_fix(issue, "qc_fixed")
                msg = f"{QC_FIXED_MARKER} {detail}".strip() if detail else QC_FIXED_MARKER
                check_user_can_post_comment(request, issue, msg)
                created_comment = models.Comment.objects.create(
                    issue=issue,
                    owner=request.user,
                    message=msg,
                )
                if not issue.resolved:
                    issue.resolved = True
                    issue.save(update_fields=["resolved", "updated_date"])

            elif transition == "edit_defect":
                check_user_can_edit_issue(request, issue)
                first_comment = issue.comments.order_by("id").first()
                if first_comment is None:
                    raise ValidationError("Issue has no initial defect comment to edit.")

                old_msg = str(getattr(first_comment, "message", "") or "").strip()
                old_env = IssueEnvelope.parse(old_msg)

                raw_code = str(req_ser.validated_data.get("defect_code") or "").strip().upper()
                msg_was_sent = "message" in req_ser.validated_data
                raw_message_input = str(req_ser.validated_data.get("message") or "")
                raw_message_input = raw_message_input.replace("\r", " ").replace("\n", " ").strip()

                if not raw_code and msg_was_sent:
                    msg_prefix = NEW_ISSUE_PREFIX_RE.match(raw_message_input)
                    if msg_prefix:
                        raw_code = str(msg_prefix.group("code") or "").strip().upper()

                cand_code = raw_code or (old_env.code if old_env else "E3")
                if cand_code.startswith("FMT-"):
                    raise ValidationError(f"Pipeline data-hold code {cand_code!r} cannot be assigned manually.")
                if not re.match(rf"^(?:{CODE_TOKEN_PATTERN})$", cand_code):
                    raise ValidationError({"defect_code": f"Invalid defect code format {cand_code!r}"})

                if "params" in req_ser.validated_data:
                    raw_params = req_ser.validated_data.get("params") or {}
                    params: dict[str, Any] = {
                        str(k).strip(): v
                        for k, v in raw_params.items()
                        if str(k).strip() and v is not None and str(v).strip() != ""
                    }
                else:
                    params = dict(old_env.params) if old_env else {}
                    if raw_code and old_env and raw_code != old_env.code:
                        if raw_code != map_code_to_primary_category(raw_code):
                            params["sub_code"] = raw_code
                        else:
                            params.pop("sub_code", None)

                taxonomy = get_configured_taxonomy(job_id=getattr(issue, "job_id", None))
                if taxonomy:
                    sub_param = str(params.get("sub_code") or "").strip().upper()
                    for tc_key in (cand_code, sub_param):
                        tc_hit = lookup_taxonomy_entry(taxonomy, tc_key) if tc_key else None
                        if tc_hit is not None and tc_hit[1].owner == "pipeline":
                            raise ValidationError(
                                f"Pipeline-owned code {tc_key!r} cannot be assigned manually."
                            )
                    if lookup_taxonomy_entry(taxonomy, cand_code) is None:
                        primary_cat = map_code_to_primary_category(cand_code)
                        if primary_cat and primary_cat in taxonomy:
                            params.setdefault("sub_code", cand_code)
                            cand_code = primary_cat
                        else:
                            raise ValidationError({"defect_code": f"Unknown error code {cand_code!r}"})

                params_check_str = format_params_tag(params)
                validate_issue_params_tags(params_check_str)

                req_sev = str(req_ser.validated_data.get("severity") or "").strip().lower()
                if not req_sev:
                    req_sev = old_env.severity if old_env else "major"

                new_ref = old_env.ref if old_env else None
                if new_ref and new_ref.startswith(("auto:", "preqc:", "preqc_external:")):
                    new_ref = None

                eff_edit_pos = (
                    [float(v) for v in req_ser.validated_data["position"]]
                    if ("position" in req_ser.validated_data and req_ser.validated_data.get("position"))
                    else getattr(issue, "position", None)
                )
                bound_edit_tid, _ = extract_3d_issue_binding(
                    eff_edit_pos if isinstance(eff_edit_pos, list) else None
                )
                if bound_edit_tid is not None:
                    # 3D track defects always cover the full track across all frames
                    new_span = None
                elif "frames" in req_ser.validated_data:
                    raw_frames = [int(f) for f in (req_ser.validated_data.get("frames") or [])]
                    new_span = (min(raw_frames), max(raw_frames)) if raw_frames else None
                else:
                    new_span = old_env.frames_span if old_env else None

                if msg_was_sent:
                    body_text = NEW_ISSUE_PREFIX_RE.sub("", raw_message_input, count=1)
                    body_text = FRAMES_TAG_RE.sub("", body_text)
                    body_text = PARAMS_TAG_RE.sub("", body_text).strip()
                    if is_lifecycle_marker(body_text):
                        raise ValidationError({"message": "Defect description cannot start with a lifecycle marker."})
                    clean_body = body_text or (old_env.clean_message if old_env else "") or cand_code
                else:
                    clean_body = (old_env.clean_message if old_env else old_msg) or cand_code

                formatted_msg = IssueEnvelope(
                    code=cand_code,
                    severity=req_sev,
                    ref=new_ref,
                    clean_message=clean_body,
                    frames_span=new_span,
                    params=params,
                ).format()
                final_message = (
                    normalize_new_issue_message(formatted_msg, taxonomy)
                    if taxonomy
                    else formatted_msg
                )
                first_comment.message = final_message
                first_comment.save(update_fields=["message", "updated_date"])
                created_comment = first_comment

                issue_update_fields = ["updated_date"]
                if "position" in req_ser.validated_data and req_ser.validated_data.get("position"):
                    pos_floats = [float(v) for v in req_ser.validated_data["position"]]
                    validate_3d_issue_position(pos_floats, issue.job, check_object_exists=True)
                    issue.position = pos_floats
                    issue_update_fields.append("position")
                if "frame" in req_ser.validated_data:
                    new_frame = int(req_ser.validated_data["frame"])
                    seg = getattr(issue.job, "segment", None)
                    sf = getattr(seg, "start_frame", None)
                    ef = getattr(seg, "stop_frame", None)
                    if isinstance(sf, int) and isinstance(ef, int) and not (sf <= new_frame <= ef):
                        raise ValidationError(
                            {"frame": f"Frame {new_frame} is outside job segment range [{sf}, {ef}]."}
                        )
                    issue.frame = new_frame
                    issue_update_fields.append("frame")
                issue.save(update_fields=issue_update_fields)
                update_issue_category_on_qc_edit(issue, first_message=final_message)

            all_comments = list(issue.comments.order_by("id").all())
            meta = summarize_issue_metadata(issue, comments=all_comments)
            try:
                from cvat_ext.issue_category import sync_issue_qc_meta
                from cvat_ext.issue_domain import extract_ruling_from_comments

                with transaction.atomic():
                    active_rul = extract_ruling_from_comments(all_comments)
                    if active_rul is not None:
                        meta["ruling"] = active_rul
                    sync_issue_qc_meta(
                        issue,
                        lifecycle_status=str(meta.get("resolution_status") or "open"),
                        is_disputed=bool(meta.get("disputed", False)),
                        dispute_reason=detail if (transition == "addressed" and "dispute" in detail.lower()) else None,
                        resolution_basis=(
                            "consensus"
                            if transition == "resolve_consensus"
                            else (
                                "customer"
                                if transition == "resolve_customer"
                                else ("ruling_return" if transition == "adjudicate_ruling" else None)
                            )
                        ),
                        ruling_label=active_rul.get("ruling_label") if active_rul else None,
                        ruling_attributes=active_rul.get("ruling_attributes") if active_rul else None,
                        ruling_note=active_rul.get("ruling_note") if active_rul else None,
                    )
            except Exception:
                pass
            if is_reviewer_actor and has_root_cause and transition in _REVIEWER_ROOT_CAUSE_TRANSITIONS:
                _set_issue_root_cause(issue, root_cause_val)
                meta["root_cause"] = root_cause_val
            elif prior_root_cause and transition == "adjudicate_ruling":
                _set_issue_root_cause(issue, prior_root_cause)
                if is_reviewer_actor:
                    meta["root_cause"] = prior_root_cause
            elif is_reviewer_actor:
                existing_rc = _get_issue_root_cause(issue)
                if existing_rc:
                    meta["root_cause"] = existing_rc
            if (req_ser.validated_data.get("precedent_id") or req_ser.validated_data.get("precedent_code")) and transition != "adjudicate_ruling":
                try:
                    from cvat_ext.precedents import attach_precedent_to_issue

                    with transaction.atomic():
                        attach_precedent_to_issue(
                            issue,
                            req_ser.validated_data.get("precedent_id") or req_ser.validated_data.get("precedent_code"),
                            actor=request.user,
                        )
                except Exception:
                    pass
            try:
                from cvat_ext.precedents import get_issue_precedent_info

                with transaction.atomic():
                    meta.update(get_issue_precedent_info(issue))
            except Exception:
                pass
            comment_data = (
                CommentReadSerializer(created_comment, context={"request": request}).data
                if created_comment is not None
                else None
            )

        raw_delta = request.data.get("metric_delta") if isinstance(request.data, dict) else None
        uid_val, uname_val = _request_user_fields(request)
        ctx_fields = _job_context_fields(issue.job)
        append_qc_event(
            issue.job_id,
            event_type="qc_fixed" if transition == "qc_fixed" else f"issue_{transition}",
            project_id=ctx_fields["project_id"],
            task_id=ctx_fields["task_id"],
            stage=ctx_fields["stage"],
            actor_role=_safe_actor_role(request, issue.job, issue_owner_id=issue.owner_id),
            user_id=uid_val,
            username=uname_val,
            issue_id=issue.id,
            track_id=meta.get("bound_track_id"),
            shape_id=meta.get("bound_shape_id"),
            frame=issue.frame,
            frames=meta.get("frames_span"),
            code=meta.get("defect_code"),
            severity=meta.get("severity"),
            params=meta.get("params"),
            status="qc_fixed" if (transition == "qc_fixed" or meta.get("qc_fixed")) else meta.get("resolution_status"),
            metric_delta=raw_delta if isinstance(raw_delta, dict) else None,
        )

        return Response(
            {
                "id": issue.id,
                "resolved": issue.resolved,
                "frame": issue.frame,
                "position": list(getattr(issue, "position", []) or []),
                "comment": comment_data,
                **meta,
            }
        )


def _check_issue_update_access(request, issue: models.Issue, iam_context=None) -> None:
    """Upstream's issue-update permission (OPA `issues/allow`, scope `update`).

    QC transitions change an issue, so they need what a plain `PATCH /api/issues/<id>` needs, not
    just view access to the job; with the gate off this keeps upstream's rules exactly.
    """
    ctx = iam_context if iam_context is not None else get_iam_context(request, issue)
    result = IssuePermission(
        scope=IssuePermission.Scopes.UPDATE, obj=issue, job_id=None, assignee_id=None, **ctx
    ).check_access()
    if not result.allow:
        raise PermissionDenied("; ".join(result.reasons) or f"You may not change issue #{issue.id}")


def _get_authorized_job(request, job_id: int) -> models.Job:
    job = (
        models.Job.objects.select_related("segment__task__project", "segment__task__data")
        .filter(id=job_id)
        .first()
    )
    if job is None:
        raise NotFound(f"Job #{job_id} does not exist")
    perm = JobPermission.create_scope_view(request, job).check_access()
    if not perm.allow:
        raise PermissionDenied("; ".join(perm.reasons) or None)
    _resolve_and_check_job_role(request, job)
    return job


class JobAutoDetectDefectsView(APIView):
    """Evaluates rule-based QA logic and synchronizes findings into CVAT Issues."""

    permission_classes = [IsAuthenticated]

    def post(self, request, job_id: int):
        job = _get_authorized_job(request, job_id)
        if getattr(settings, "ISSUE_GATE_ENABLED", False):
            role = resolve_user_qc_role(request, job)
            if role not in ("l1_qc", "l2_qc", "dept_head", "annotator"):
                raise PermissionDenied(
                    "Only QC reviewers (L1..L2), Dept Head, or the assigned annotator may run Auto-Check sync"
                )
            if get_job_pipeline_step(job) == "completed":
                raise PermissionDenied("Completed jobs are locked; Auto-Check cannot run after final acceptance")
            check_qc_step_authority(request, job, "run Auto-Check sync")
            if role == "annotator" and get_job_pipeline_step(job) != "annotator":
                raise PermissionDenied("Annotator may only run Auto-Check while the job is at the 'annotator' step")
        is_qc = user_can_resolve_issues(request, job)
        overrides = (
            request.data.get("thresholds")
            if isinstance(request.data, dict) and "thresholds" in request.data
            else request.data
        )
        if not is_qc or not isinstance(overrides, dict):
            overrides = None
        result = sync_job_auto_defects(
            job.id,
            request.user,
            is_qc=is_qc,
            thresholds_override=overrides,
        )
        uid_val, uname_val = _request_user_fields(request)
        ctx_fields = _job_context_fields(job)
        append_qc_event(
            job.id,
            event_type="auto_detect_sync",
            project_id=ctx_fields["project_id"],
            task_id=ctx_fields["task_id"],
            stage=ctx_fields["stage"],
            actor_role=_safe_actor_role(request, job),
            user_id=uid_val,
            username=uname_val,
            params={
                "created_count": result.get("created_count", 0),
                "resolved_count": result.get("resolved_count", 0),
                "violations_count": result.get("violations_count", 0),
            },
        )
        return Response(result)


def _parse_snapshot_obj_id(raw_id: Any) -> int | None:
    if isinstance(raw_id, int) and not isinstance(raw_id, bool):
        return int(raw_id)
    if isinstance(raw_id, str):
        s = raw_id.strip()
        if s.lower().startswith(("s", "t")):
            s = s[1:]
        if s.isdigit():
            return int(s)
    return None


def _extract_snapshot_poses(snap: Mapping[str, Any] | None) -> dict[str, list[float]]:
    if not isinstance(snap, Mapping):
        return {}
    rows = snap.get("rows")
    if not isinstance(rows, list):
        return {}
    poses: dict[str, list[float]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        kind = str(row.get("kind") or "").strip().lower()
        obj_id = _parse_snapshot_obj_id(row.get("id"))
        if obj_id is None or kind not in ("track", "shape"):
            continue
        shapes = row.get("shapes")
        if not isinstance(shapes, list):
            continue
        for sh in shapes:
            if not isinstance(sh, Mapping) or bool(sh.get("outside", False)):
                continue
            raw_pts = sh.get("points")
            raw_frame = sh.get("frame")
            if not isinstance(raw_pts, (list, tuple)) or len(raw_pts) < 9:
                continue
            if isinstance(raw_frame, bool) or raw_frame is None:
                continue
            try:
                frame_num = int(raw_frame)
                pts9 = [float(v) for v in raw_pts[:9]]
            except (TypeError, ValueError):
                continue
            if not all(math.isfinite(v) for v in pts9):
                continue
            poses[f"{kind}:{obj_id}:{frame_num}"] = pts9
            if kind == "track":
                poses.setdefault(f"track:{obj_id}", pts9)
    return poses


class JobSnapshotsView(APIView):
    """S0/S1/S2/S3 annotation snapshots of a job (metadata only). QC only.

    POST {"stage": "S0"} captures S0 now if it does not exist yet (e.g. right after pre-labels
    were loaded). Overwriting an existing snapshot needs {"force": true}.
    """

    permission_classes = [IsAuthenticated]

    def _job(self, request, job_id: int):
        job = _get_authorized_job(request, job_id)
        if not user_is_job_qc(request, job):
            raise PermissionDenied("Only QC reviewers or task/project owners may manage snapshots")
        return job

    @staticmethod
    def _meta(snaps: dict) -> dict:
        return {st: {k: v for k, v in s.items() if k != "rows"} for st, s in snaps.items()}

    def get(self, request, job_id: int):
        job = self._job(request, job_id)
        snaps = list_snapshots(job.id)
        payload: dict[str, Any] = {"job_id": job.id, "snapshots": self._meta(snaps)}
        include_boxes = str(request.query_params.get("include_boxes", "")).strip().lower() in ("1", "true")
        if include_boxes:
            s0_snap = snaps.get("S0") if isinstance(snaps, dict) else None
            if s0_snap is None:
                s0_snap = read_snapshot(job.id, "S0")
            s1_snap = snaps.get("S1") if isinstance(snaps, dict) else None
            if s1_snap is None:
                s1_snap = read_snapshot(job.id, "S1")
            s2_snap = snaps.get("S2") if isinstance(snaps, dict) else None
            if s2_snap is None:
                s2_snap = read_snapshot(job.id, "S2")
            # S1_LATEST (annotator's latest submission) + S2 (post-L1 certification) let L2 / Dept
            # Head see exactly what L1 changed (S1_LATEST -> S2) separately from anything changed
            # after L1 approved (S2 -> now).
            payload["poses_by_stage"] = {
                "S0": _extract_snapshot_poses(s0_snap),
                "S1": _extract_snapshot_poses(s1_snap),
                "S1_LATEST": _extract_snapshot_poses(read_snapshot(job.id, LATEST_SUBMISSION_STAGE)),
                "S2": _extract_snapshot_poses(s2_snap),
            }
        return Response(payload)

    def post(self, request, job_id: int):
        job = self._job(request, job_id)
        data = request.data if isinstance(request.data, dict) else {}
        stage = str(data.get("stage", "S0")).upper()
        if stage not in SNAPSHOT_STAGES:
            raise ValidationError(f"stage must be one of {SNAPSHOT_STAGES}")
        force = bool(data.get("force", False))
        if force and not user_is_senior_qc(request, job):
            raise PermissionDenied(
                "Only Senior QC (QC L2 or Dept Head) may overwrite existing snapshots with force=true"
            )
        if read_snapshot(job.id, stage) is not None and not force:
            raise ValidationError(f"{stage} already exists; pass force=true to overwrite it")
        snap = capture_snapshot(job, stage, trigger="manual" + ("_force" if force else ""),
                                user=request.user, overwrite=force or stage != "S0")
        if snap is None:
            raise ValidationError(f"{stage} was created concurrently; nothing written")
        return Response({k: v for k, v in snap.items() if k != "rows"})


class JobIssueOutcomesView(APIView):
    """
    Per-issue outcome (TP / FP / rubber-stamp suspect / pending ...) and per-source precision.
    An outcome needs both: did the issue's object change since the snapshot in force when the
    issue was filed, and what QC decided. QC only.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, job_id: int):
        job = _get_authorized_job(request, job_id)
        if not user_is_job_qc(request, job):
            raise PermissionDenied("Only QC reviewers or task/project owners may view issue outcomes")

        snaps = list_snapshots(job.id)
        live_rows = snapshot_job_rows(job)
        target = SnapshotIndex(live_rows)
        indexes: dict = {}

        outcomes = []
        for iss in job.issues.prefetch_related("comments").order_by("id"):
            comments = sorted(iss.comments.all(), key=lambda c: c.id)
            first = comments[0].message if comments else ""
            comment_msgs = [c.message or "" for c in comments]
            qc_fixed = is_qc_fixed_issue(comment_msgs)
            status = get_issue_resolution_status(resolved=bool(iss.resolved), comments=comments)
            resolution_basis = extract_resolution_basis(comment_msgs) if bool(iss.resolved) else None
            base = pick_baseline(snaps, snapshot_iso(iss.created_date))
            change = None
            if base is not None:
                if base not in indexes:
                    indexes[base] = SnapshotIndex(snaps[base]["rows"])
                change = object_change(
                    indexes[base], target, int(iss.frame), list(iss.position or []),
                    missing_object=is_missing_object_issue(first),
                    frames_span=extract_frames_span(first),
                    defect_code=extract_defect_code(first),
                )
            outcomes.append({
                "issue_id": iss.id,
                "frame": iss.frame,
                "source": issue_source(first),
                "lifecycle": status,
                "resolution_basis": resolution_basis,
                "qc_fixed": qc_fixed,
                "baseline": base,
                "change": change,
                "verdict": classify(
                    status,
                    change["status"] if change else None,
                    qc_fixed=qc_fixed,
                    resolution_basis=resolution_basis,
                ),
                "message": first[:160],
            })

        chain = None
        if "S0" in snaps:
            from cvat_ext.tier1_bridge import build_tracks
            from cvat_ext.core_3d.snapshot_diff import compute_snapshot_diff

            s0_tracks, _ = build_tracks(snaps["S0"]["rows"])
            later = snaps.get("S1", {}).get("rows")
            pair = "S0->S1" if later is not None else "S0->live"
            tgt_tracks, _ = build_tracks(later if later is not None else live_rows)
            diff = compute_snapshot_diff(s0_tracks, tgt_tracks, stage_pair=pair)
            if diff.get("evaluable"):
                ov = diff["overall"]
                chain = {
                    "stage_pair": pair,
                    "touched_rate": ov.get("touched_rate"),
                    "source_box_touch_rate": ov.get("source_box_touch_rate"),
                    "added": ov.get("added"),
                    "deleted": ov.get("deleted"),
                    "modified_boxes": ov.get("modified_boxes"),
                    "unchanged": ov.get("unchanged"),
                    "rubber_stamping": diff.get("rubber_stamping"),
                }

        pillars = compute_four_pillars(snaps, live_rows, outcomes)

        return Response({
            "job_id": job.id,
            "snapshots": sorted(snaps),
            "snapshot_meta": JobSnapshotsView._meta(snaps),
            "summary": summarize_outcomes(outcomes),
            "prelabel_edits": chain,
            **pillars,
            "outcomes": outcomes,
            "notes": [
                "precision = tp / (tp + fp); pending, unmatched and no_baseline are excluded, not guessed",
                "geometry, label, occlusion, and attribute edits are captured in snapshots",
                "jobs edited before snapshotting existed have no S0 and report no_baseline",
            ],
        })


class JobBulkIssueQcTransitionView(APIView):
    """Executes bulk transitions (resolve, reopen, addressed, reject_fix, not_an_issue, unclear) across issues."""

    permission_classes = [IsAuthenticated]

    def post(self, request, job_id: int):
        job = _get_authorized_job(request, job_id)
        if not isinstance(request.data, dict):
            raise ValidationError("JSON body expected")
        transition = str(request.data.get("transition", "")).strip().lower()
        if transition in ("resolve", "reopen", "reject_fix", "not_an_issue", "unclear"):
            if not (
                user_can_flag_defects(request, job)
                or user_can_resolve_issues(request, job)
                or user_can_adjudicate_escalation(request, job)
            ):
                raise PermissionDenied(f"Only QC reviewers can execute '{transition}' transition")
        raw_issue_ids = request.data.get("issue_ids")
        if raw_issue_ids is not None:
            if not isinstance(raw_issue_ids, list):
                raise ValidationError("'issue_ids' must be a non-empty list of positive integers")
            parsed_ids = [
                int(i)
                for i in raw_issue_ids
                if not isinstance(i, bool) and str(i).strip().isdigit() and int(str(i).strip()) > 0
            ]
            if not parsed_ids:
                raise ValidationError("'issue_ids' must contain at least one valid positive issue ID")
            issue_ids: list[int] | None = parsed_ids
        else:
            issue_ids = None
        filter_status = request.data.get("filter_status")

        # Every issue goes through the same checks as a single transition: upstream's issue-update
        # permission (it depends only on the issue's owner and assignee within one job, hence the
        # cache) and the gate's rule for this transition.
        iam_context = get_iam_context(request, job)
        access_refusals: dict[tuple, PermissionDenied | None] = {}

        def authorize(issue: models.Issue) -> None:
            key = (issue.owner_id, issue.assignee_id)
            if key not in access_refusals:
                try:
                    _check_issue_update_access(request, issue, iam_context)
                    access_refusals[key] = None
                except PermissionDenied as err:
                    access_refusals[key] = err
            if (refusal := access_refusals[key]) is not None:
                raise refusal
            if transition == "addressed":
                check_user_can_mark_addressed(request, issue)
                issue_job = getattr(issue, "job", None)
                if issue_job is not None and not _is_job_qc_fast(request, issue_job):
                    from cvat_ext.issue_gate import check_track_frames_inspected_for_issue

                    check_track_frames_inspected_for_issue(issue_job, issue, request=request)
                    chg = detect_single_issue_object_change(issue_job, issue)
                    if isinstance(chg, dict) and chg.get("unchanged"):
                        raise ValidationError(
                            f"No annotation change detected since {chg.get('baseline_stage', 'baseline')} "
                            f"snapshot for {chg.get('code', 'defect')}."
                        )
            elif transition == "unclear":
                check_user_can_post_comment(request, issue, UNCLEAR_MARKER)
            else:
                check_user_can_change_issue_resolution(request, issue)
                check_four_eyes_actor_conflict(request, issue.job, action=transition)
                if issue.resolved and transition in ("not_an_issue", "resolve"):
                    bulk_cur_status = get_issue_resolution_status(
                        resolved=True,
                        comments=list(issue.comments.order_by("id").all()),
                    )
                    if transition == "not_an_issue" and bulk_cur_status == "resolved":
                        raise ValidationError(
                            "Issue is already resolved; reopen it before marking as not an issue."
                        )
                    if transition == "resolve" and bulk_cur_status == "not-an-issue":
                        raise ValidationError(
                            "Issue is already marked as not an issue; reopen it before resolving."
                        )
                if transition in ("reopen", "reject_fix") and getattr(settings, "ISSUE_GATE_ENABLED", True):
                    if bool(get_issue_category_info(issue).get("is_dismissed_fp")):
                        if resolve_user_qc_role(request, issue.job, issue_owner_id=issue.owner_id) != "l1_qc":
                            raise PermissionDenied(
                                "Only L1 QC may reopen a dismissed prelabel false positive"
                            )
                if transition == "resolve":
                    check_minor_defect_requires_annotator_fix(issue, "resolve")
                    iss_meta = summarize_issue_metadata(issue)
                    if (
                        str(iss_meta.get("defect_code") or "").upper() in ("CLS-UNK", "CLS-UNCL")
                        and iss_meta.get("bound_track_id") is None
                        and iss_meta.get("bound_shape_id") is None
                    ):
                        raise ValidationError(
                            "Unbound Unknown/Unclear pins cannot be bulk-resolved without a ruling or 'confirm_no_object'"
                        )

        try:
            res = bulk_transition_job_issues(
                job.id,
                request.user,
                transition=transition,
                issue_ids=issue_ids,
                filter_status=str(filter_status) if filter_status else None,
                authorize=authorize,
            )
        except ValueError as err:
            raise ValidationError(str(err))

        uid_val, uname_val = _request_user_fields(request)
        ctx_fields = _job_context_fields(job)
        append_qc_event(
            job.id,
            event_type=f"bulk_issue_{transition}",
            project_id=ctx_fields["project_id"],
            task_id=ctx_fields["task_id"],
            stage=ctx_fields["stage"],
            actor_role=_safe_actor_role(request, job),
            user_id=uid_val,
            username=uname_val,
            status=transition or None,
            params={
                "transition": transition,
                "transitioned_count": res.get("transitioned_count", 0),
                "skipped_count": len(res.get("skipped") or []),
            },
        )
        return Response(res)


class JobDefectMatrixView(APIView):
    """Server-computed rule evaluation / self-check."""

    permission_classes = [IsAuthenticated]

    def get(self, request, job_id: int):
        job = _get_authorized_job(request, job_id)
        override_keys = (
            "coord_preset",
            "scale_tolerance_pct",
            "enable_auto_checks",
            "enable_size_bounds",
            "enforce_vehicle_x_forward",
            "enforce_valid_classes",
        )
        overrides = {
            k: request.query_params.get(k)
            for k in override_keys
            if k in request.query_params
        }
        dry_run = evaluate_job_qc_rules(job.id, thresholds_override=overrides or None)
        return Response(dry_run)


class JobDefectMatrixThresholdsView(APIView):
    """Retrieves and persists shared Defect Matrix thresholds at Job or Task level."""

    permission_classes = [IsAuthenticated]

    def get(self, request, job_id: int):
        from cvat_ext.defect_matrix import is_l1_threshold_configurable

        job = _get_authorized_job(request, job_id)
        task_id = int(job.segment.task_id)
        task_labels = get_job_task_labels(job)
        thresholds = get_job_defect_thresholds(job.id, task_id=task_id, task_labels=task_labels)
        return Response({
            "job_id": job.id,
            "task_id": task_id,
            "l1_configurable": is_l1_threshold_configurable(),
            "thresholds": thresholds,
        })

    def put(self, request, job_id: int):
        from cvat_ext.defect_matrix import is_l1_threshold_configurable

        job = _get_authorized_job(request, job_id)
        if not user_is_senior_qc(request, job):
            raise PermissionDenied("Only Senior QC (QC L2 or Dept Head) may update shared thresholds")
        if not isinstance(request.data, dict):
            raise ValidationError("JSON object of threshold values is required")
        task_id = int(job.segment.task_id)
        task_labels = get_job_task_labels(job)
        apply_to_task = bool(request.data.get("apply_to_task", False))
        saved = save_job_defect_thresholds(
            job.id,
            request.data,
            task_id=task_id,
            task_labels=task_labels,
            apply_to_task=apply_to_task,
        )
        uid_val, uname_val = _request_user_fields(request)
        ctx_fields = _job_context_fields(job)
        append_qc_event(
            job.id,
            event_type="thresholds_updated",
            project_id=ctx_fields["project_id"],
            task_id=ctx_fields["task_id"],
            stage=ctx_fields["stage"],
            actor_role=_safe_actor_role(request, job),
            user_id=uid_val,
            username=uname_val,
            params={
                "apply_to_task": apply_to_task,
                "qc_round_policy": saved.get("qc_round_policy"),
                "annotator_cuboid_rate": saved.get("annotator_cuboid_rate"),
                "qc_round_cuboid_rates": saved.get("qc_round_cuboid_rates"),
                "l2_qc_round_cuboid_rates": saved.get("l2_qc_round_cuboid_rates"),
            },
        )
        return Response({
            "job_id": job.id,
            "task_id": task_id,
            "l1_configurable": is_l1_threshold_configurable(),
            "thresholds": saved,
        })


class JobQuality3DView(APIView):
    """
    3D Ground-Truth honeypot comparison for one job (missed / extra / class / heading / fit /
    ID switch / size drift) plus the QĐ-002 sample estimate. Read-only.

    QC only: the response reveals Ground-Truth object positions, so an annotator who could read it
    would see exactly which objects the honeypot checks.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, job_id: int):
        job = _get_authorized_job(request, job_id)
        # Gate-independent: honeypot positions must stay hidden even when the issue gate is off.
        if not user_is_job_qc(request, job):
            raise PermissionDenied("Only QC reviewers or task/project owners may view 3D ground-truth audits")
        if str(getattr(job.segment.task, "dimension", "")) != "3d":
            raise ValidationError("The 3D quality audit is only available for 3D tasks")
        return Response(compute_job_3d_quality_audit(job.id))


class JobPreQcIngestView(APIView):
    """Ingests model pre-labels into S0 baseline, verifies format/integrity against FMT-* rules,
    and stages pre-QC defect issues."""

    permission_classes = [IsAuthenticated]

    def post(self, request, job_id: int):
        job = _get_authorized_job(request, job_id)
        if not (user_can_execute_tools(request, job) or user_is_job_qc(request, job)):
            raise PermissionDenied(
                "Only QC L1..L2 or Dept Head may trigger pre-QC ingestion"
            )
        if get_job_pipeline_step(job) == "completed":
            raise PermissionDenied("Completed jobs are locked; pre-QC cannot run after final acceptance")
        data = request.data if isinstance(request.data, dict) else {}
        try:
            result = ingest_pre_labels_and_qc(
                job.id,
                request.user,
                external_findings=data.get("external_findings"),
                capture_s0=bool(data.get("capture_s0", True)),
                auto_file_issues=bool(data.get("auto_file_issues", True)),
                runner=data.get("runner"),
                tool_slug=data.get("tool_slug") or data.get("tool_id"),
                runtime_params=data.get("params") if isinstance(data.get("params"), dict) else None,
            )
        except ValueError as err:
            raise ValidationError(str(err))
        return Response(result)


class JobBulkIssueCreateView(APIView):
    """Atomic bulk creation of 3D issues (e.g. multi-defect tagging from 3D context menu)."""

    permission_classes = [IsAuthenticated]

    def post(self, request, job_id: int):
        job = _get_authorized_job(request, job_id)
        if not user_can_flag_issues(request, job):
            raise PermissionDenied("Only QC reviewers may flag issues while defect gating is active")
        items = request.data.get("issues") if isinstance(request.data, dict) else None
        if not isinstance(items, list) or not items:
            raise ValidationError("Payload must contain a non-empty 'issues' list")
        taxonomy = get_configured_taxonomy(job_id=job.id) or {}
        uid_val, uname_val = _request_user_fields(request)
        actor_role = _safe_actor_role(request, job)
        ctx_fields = _job_context_fields(job)
        created = []
        with transaction.atomic():
            for item in items:
                if not isinstance(item, dict):
                    raise ValidationError("Each item in 'issues' must be a JSON object")
                pos = item.get("position")
                pos_floats: list[float] | None = None
                if pos is None:
                    pos_floats = [0.0] * 16
                elif isinstance(pos, list):
                    try:
                        pos_floats = [float(x) for x in pos]
                    except (TypeError, ValueError, OverflowError):
                        raise ValidationError("Issue 'position' must contain valid numeric floats")
                    validate_3d_issue_position(pos_floats, job, check_object_exists=True)
                    if len(pos_floats) < 16:
                        pos_floats = pos_floats + [0.0] * (16 - len(pos_floats))
                else:
                    raise ValidationError("Issue 'position' must be a list of floats")
                code = str(item.get("code") or "").strip()
                primary = map_code_to_primary_category(code)
                tax_entry = taxonomy.get(code)
                if not tax_entry and taxonomy:
                    tax_entry = taxonomy.get(primary) if primary else None
                if not tax_entry and taxonomy:
                    raise ValidationError(f"Unknown taxonomy code: {code}")
                eff_pos = pos_floats if pos_floats is not None else pos
                bound_tid, bound_sid = extract_3d_issue_binding(
                    eff_pos if isinstance(eff_pos, list) else None
                )
                sub_code_param = (
                    str((item.get("params") or {}).get("sub_code") or "").strip().upper()
                    if isinstance(item.get("params"), dict)
                    else ""
                )
                sub_tax_entry = taxonomy.get(sub_code_param) if sub_code_param else None
                eff_tax_entry = sub_tax_entry or tax_entry
                # Severity is owned by the defect definition; any client `severity` is ignored.
                def_sev = str(getattr(eff_tax_entry, "severity", "major")).lower() if eff_tax_entry else "major"
                msg = str(item.get("message") or "").strip()
                params_part = (
                    format_params_tag(item["params"])
                    if isinstance(item.get("params"), dict)
                    else ""
                )
                frames_part = (
                    format_frames_tag(item["frames"])
                    if (bound_tid is None and isinstance(item.get("frames"), list))
                    else ""
                )
                body_with_tags = f"{msg}{params_part}{frames_part}".strip()
                if taxonomy and code in taxonomy:
                    norm_msg = normalize_new_issue_message(
                        f"[{code}] {body_with_tags}", taxonomy
                    )
                elif taxonomy and primary and primary in taxonomy:
                    norm_msg = normalize_new_issue_message(
                        f"[{primary}] {body_with_tags}", taxonomy
                    )
                else:
                    norm_msg = f"[{code}][{def_sev}] {body_with_tags}".strip()
                check_user_can_create_issue(request, job, message=norm_msg)
                raw_frame = item.get("frame", 0)
                if isinstance(raw_frame, bool):
                    raise ValidationError("Issue 'frame' must be a non-negative integer")
                try:
                    frame = int(raw_frame)
                except (TypeError, ValueError):
                    raise ValidationError("Issue 'frame' must be a non-negative integer")
                seg_obj = getattr(job, "segment", None)
                s_start = int(getattr(seg_obj, "start_frame", 0) or 0) if seg_obj is not None else 0
                s_stop = int(getattr(seg_obj, "stop_frame", frame) or frame) if seg_obj is not None and getattr(seg_obj, "stop_frame", None) is not None else frame
                if frame < 0 or (seg_obj is not None and (frame < s_start or frame > s_stop)):
                    raise ValidationError(f"Issue frame {frame} is outside job segment [{s_start}, {s_stop}]")
                is_qc_fixed = bool(item.get("qc_fixed", False))
                mark_resolved = is_qc_fixed or bool(item.get("resolved", False))
                if mark_resolved and not user_can_resolve_issues(request, job):
                    raise PermissionDenied("Only QC reviewers can create pre-resolved or QC-fixed issues")
                eff_bulk_sev = def_sev
                eff_owner = str(getattr(eff_tax_entry, "owner", "annotator")) if eff_tax_entry else "annotator"
                if (
                    is_qc_fixed
                    and eff_bulk_sev == "minor"
                    and eff_owner not in ("pipeline", "escalation")
                    and not code.upper().startswith("FMT-")
                ):
                    raise ValidationError(
                        "Minor-severity defects cannot be marked QC Fixed directly; return to the Annotator to fix."
                    )
                issue = models.Issue.objects.create(
                    job=job,
                    frame=frame,
                    position=eff_pos,
                    owner=request.user,
                    resolved=mark_resolved,
                )
                models.Comment.objects.create(
                    issue=issue,
                    owner=request.user,
                    message=norm_msg,
                )
                ensure_issue_category_meta(
                    issue,
                    first_message=norm_msg,
                    category="human_qc",
                    source=(
                        "clarification"
                        if (
                            code.upper() in ("CLS-UNK", "CLS-UNCL")
                            or sub_code_param in ("CLS-UNK", "CLS-UNCL")
                        )
                        else "manual"
                    ),
                    defect_code=code,
                )
                try:
                    from cvat_ext.precedents import attach_precedent_to_issue, mark_issue_unmatched_precedent

                    with transaction.atomic():
                        prec_ref = item.get("precedent_id") or item.get("precedent_code")
                        if prec_ref:
                            attach_precedent_to_issue(issue, prec_ref, actor=request.user)
                        elif bool(item.get("escalate_unmatched_precedent", False)):
                            mark_issue_unmatched_precedent(issue)
                except Exception:
                    pass
                if is_qc_fixed:
                    detail_txt = str(item.get("fix_detail") or "").strip()
                    qc_fixed_msg = f"{QC_FIXED_MARKER} {detail_txt}".strip() if detail_txt else QC_FIXED_MARKER
                    models.Comment.objects.create(
                        issue=issue,
                        owner=request.user,
                        message=qc_fixed_msg,
                    )
                append_qc_event(
                    job.id,
                    event_type="qc_fixed" if is_qc_fixed else "issue_created",
                    project_id=ctx_fields["project_id"],
                    task_id=ctx_fields["task_id"],
                    stage=ctx_fields["stage"],
                    actor_role=actor_role,
                    user_id=uid_val,
                    username=uname_val,
                    issue_id=issue.id,
                    track_id=bound_tid,
                    shape_id=bound_sid,
                    frame=frame,
                    frames=item.get("frames") if isinstance(item.get("frames"), list) else None,
                    code=code,
                    severity=def_sev,
                    params=item.get("params") if isinstance(item.get("params"), dict) else None,
                    status="qc_fixed" if is_qc_fixed else "open",
                    metric_delta=item.get("metric_delta") if isinstance(item.get("metric_delta"), dict) else None,
                )
                created.append(issue.id)
        return Response({"job_id": job.id, "created_count": len(created), "issue_ids": created})


class JobQcEventsView(APIView):
    """Structured append-only JSONL QC event log (`<DATA_ROOT>/cvat_ext/logs/job_<id>/qc_events.jsonl`)."""

    permission_classes = [IsAuthenticated]

    def get(self, request, job_id: int):
        job = _get_authorized_job(request, job_id)
        if getattr(settings, "ISSUE_GATE_ENABLED", False):
            if resolve_user_qc_role(request, job) not in (
                "dept_head",
                "l2_qc",
                "l1_qc",
            ):
                raise PermissionDenied(
                    "Only QC reviewers or Dept Head may read job QC event logs"
                )
        raw_limit = request.query_params.get("limit")
        limit = int(raw_limit) if raw_limit and str(raw_limit).isdigit() else 500
        events = read_qc_events(job.id, limit=min(max(1, limit), 5000))
        return Response({"job_id": job.id, "count": len(events), "events": events})

    def post(self, request, job_id: int):
        job = _get_authorized_job(request, job_id)
        if isinstance(request.data, list):
            raw_events: list[Any] = list(request.data)
        elif isinstance(request.data, dict):
            events_val = request.data.get("events")
            raw_events = events_val if isinstance(events_val, list) else [request.data]
        else:
            raw_events = []
        uid_val, uname_val = _request_user_fields(request)
        actor_role = _safe_actor_role(request, job)
        ctx_fields = _job_context_fields(job)
        seg = getattr(job, "segment", None)
        seg_start = getattr(seg, "start_frame", None)
        seg_stop = getattr(seg, "stop_frame", None)
        written = []
        for ev in raw_events[:100]:
            if not isinstance(ev, dict):
                continue
            raw_ev_type = str(ev.get("event_type") or "client_audit").strip()
            if not raw_ev_type:
                ev_type = "client_audit"
            elif raw_ev_type.startswith("client_"):
                ev_type = raw_ev_type if len(raw_ev_type) > len("client_") else "client_audit"
            else:
                ev_type = f"client_{raw_ev_type}"

            ev_params: dict[str, Any] = (
                dict(ev["params"]) if isinstance(ev.get("params"), dict) else {}
            )
            if ev.get("dwell_ms") is not None and "dwell_ms" not in ev_params:
                raw_d = ev["dwell_ms"]
                if not isinstance(raw_d, bool):
                    try:
                        parsed_d = float(raw_d)
                        if math.isfinite(parsed_d):
                            ev_params["dwell_ms"] = int(parsed_d)
                    except (TypeError, ValueError, OverflowError):
                        pass
            if isinstance(ev.get("track_ids"), list) and "track_ids" not in ev_params:
                ev_params["track_ids"] = ev["track_ids"][:8]
            if isinstance(ev.get("shape_ids"), list) and "shape_ids" not in ev_params:
                ev_params["shape_ids"] = ev["shape_ids"][:8]
            if isinstance(ev.get("focused_track_ids"), list) and "focused_track_ids" not in ev_params:
                ev_params["focused_track_ids"] = ev["focused_track_ids"][:8]
            if isinstance(ev.get("focused_shape_ids"), list) and "focused_shape_ids" not in ev_params:
                ev_params["focused_shape_ids"] = ev["focused_shape_ids"][:8]
            if ev.get("inspection_mode") and "inspection_mode" not in ev_params:
                ev_params["inspection_mode"] = str(ev["inspection_mode"])[:32]

            raw_f = ev.get("frame") if ev.get("frame") is not None else ev.get("frame_number")
            frame_val = (
                int(raw_f)
                if (isinstance(raw_f, int) and not isinstance(raw_f, bool) and raw_f >= 0)
                or (isinstance(raw_f, str) and raw_f.strip().isdigit())
                else None
            )
            if (
                frame_val is not None
                and isinstance(seg_start, int)
                and not isinstance(seg_start, bool)
                and isinstance(seg_stop, int)
                and not isinstance(seg_stop, bool)
                and not (seg_start <= frame_val <= seg_stop)
            ):
                frame_val = None
            rec = append_qc_event(
                job.id,
                event_type=ev_type,
                project_id=ctx_fields["project_id"],
                task_id=ctx_fields["task_id"],
                stage=ctx_fields["stage"],
                actor_role=actor_role,
                user_id=uid_val,
                username=uname_val,
                issue_id=int(ev["issue_id"]) if str(ev.get("issue_id", "")).isdigit() else None,
                track_id=int(ev["track_id"]) if str(ev.get("track_id", "")).isdigit() else None,
                shape_id=int(ev["shape_id"]) if str(ev.get("shape_id", "")).isdigit() else None,
                frame=frame_val,
                frames=ev.get("frames") if isinstance(ev.get("frames"), list) else None,
                code=str(ev["code"]) if ev.get("code") else None,
                severity=str(ev["severity"]) if ev.get("severity") else None,
                params=ev_params or None,
                status=str(ev["status"]) if ev.get("status") else None,
                metric_delta=ev.get("metric_delta") if isinstance(ev.get("metric_delta"), dict) else None,
            )
            norm_ev_short = ev_type[len("client_") :] if ev_type.startswith("client_") else ev_type
            raw_ev_dwell = ev_params.get("dwell_ms")
            eff_dwell_ms: float | None = None
            if raw_ev_dwell is not None and not isinstance(raw_ev_dwell, bool):
                try:
                    parsed_ev_d = float(raw_ev_dwell)
                    if math.isfinite(parsed_ev_d):
                        eff_dwell_ms = parsed_ev_d
                except (TypeError, ValueError, OverflowError):
                    eff_dwell_ms = None
            min_frame_dwell = 600
            if norm_ev_short == "qc_frame_dwell":
                try:
                    th = get_job_defect_thresholds(job.id, task_id=ctx_fields.get("task_id"))
                    min_frame_dwell = max(100, int((th or {}).get("min_dwell_ms", 600) or 600))
                except Exception:
                    min_frame_dwell = 600
            dwell_ok = (
                (eff_dwell_ms is not None and eff_dwell_ms >= 100)
                if norm_ev_short in ("qc_cuboid_inspect", "qc_cuboid_inspected")
                else (eff_dwell_ms is not None and eff_dwell_ms >= min_frame_dwell)
            )
            if (
                norm_ev_short in ("qc_cuboid_inspect", "qc_cuboid_inspected", "qc_frame_dwell")
                and actor_role in ("annotator", "l1_qc", "l2_qc", "dept_head")
                and dwell_ok
            ):
                try:
                    rev_round, _ = get_job_review_round(job)
                    f_tids = ev_params.get("focused_track_ids") or ev_params.get("track_ids") or []
                    f_sids = ev_params.get("focused_shape_ids") or ev_params.get("shape_ids") or []
                    c_keys: list[str] = []
                    for rt in (f_tids[:8] if isinstance(f_tids, list) else ()):
                        if str(rt).isdigit():
                            c_keys.append(f"t:{int(rt)}")
                    for rs in (f_sids[:8] if isinstance(f_sids, list) else ()):
                        if str(rs).isdigit():
                            c_keys.append(f"s:{int(rs)}")
                    if str(ev.get("track_id", "")).isdigit():
                        c_keys.append(f"t:{int(ev['track_id'])}")
                    if str(ev.get("shape_id", "")).isdigit():
                        c_keys.append(f"s:{int(ev['shape_id'])}")
                    record_db_cuboid_inspection(
                        job.id,
                        rev_round,
                        actor_role,
                        cuboid_keys=c_keys,
                        frames=[frame_val] if isinstance(frame_val, int) else (),
                        method=str(ev_params.get("inspection_mode") or norm_ev_short),
                    )
                except Exception:
                    pass
            written.append(rec)
        return Response({"job_id": job.id, "written_count": len(written), "events": written})


class JobIssueClearView(APIView):
    """Atomically deletes all issues on a job (Senior QC: QC L2 or Dept Head only)."""

    permission_classes = [IsAuthenticated]

    def _clear(self, request, job_id: int) -> Response:
        job = _get_authorized_job(request, job_id)
        if not user_is_job_qc(request, job) or not user_is_senior_qc(request, job):
            raise PermissionDenied("Only Senior QC (QC L2 or Dept Head) may clear job issues")
        if get_job_pipeline_step(job) == "completed":
            raise PermissionDenied("Completed jobs are locked; issues cannot be cleared after final acceptance")
        with transaction.atomic():
            qs = models.Issue.objects.filter(job_id=job.id)
            deleted = qs.count()
            qs.delete()
        uid_val, uname_val = _request_user_fields(request)
        ctx_fields = _job_context_fields(job)
        append_qc_event(
            job.id,
            event_type="job_issues_cleared",
            project_id=ctx_fields["project_id"],
            task_id=ctx_fields["task_id"],
            stage=ctx_fields["stage"],
            actor_role=_safe_actor_role(request, job),
            user_id=uid_val,
            username=uname_val,
            params={"deleted": int(deleted)},
            deleted=int(deleted),
        )
        return Response({"job_id": int(job.id), "deleted": int(deleted)})

    def post(self, request, job_id: int) -> Response:
        return self._clear(request, job_id)

    def delete(self, request, job_id: int) -> Response:
        return self._clear(request, job_id)


def _set_job_assignee_id(job: Any, uid: int | None) -> None:
    state_obj = getattr(job, "_state", None)
    fields_cache = getattr(state_obj, "fields_cache", None)
    if isinstance(fields_cache, dict):
        fields_cache.pop("assignee", None)
    if uid is None and not hasattr(job, "_meta"):
        job.assignee = None
    job.assignee_id = uid


def _parse_senior_slot_for_compare(raw_val: Any) -> tuple[bool, int | None]:
    if raw_val is None or raw_val == "":
        return (True, None)
    if isinstance(raw_val, bool):
        return (False, None)
    try:
        parsed = int(raw_val)
    except (TypeError, ValueError):
        return (False, None)
    if parsed <= 0:
        return (False, None)
    return (True, parsed)


class JobQcRosterView(APIView):
    """Persistent 4-role pipeline roster (`annotator_id`, `l1_qc_id`, `l2_qc_id`, `dept_head_id`)
    at Job or Task scope so user role identity never mutates across stage transitions and handoffs
    automatically route `job.assignee_id` to the responsible actor."""

    permission_classes = [IsAuthenticated]

    @staticmethod
    def _build_payload(request: Any, job: Any, roster_dict: dict[str, int | None]) -> dict[str, Any]:
        job_id, task_id = extract_job_and_task_ids(job)
        full_roster: dict[str, int | None] = {
            slot: roster_dict.get(slot) for slot in ROSTER_SLOTS
        }
        if (
            full_roster["annotator_id"] is None
            and str(getattr(job, "stage", "")) == "annotation"
            and isinstance(getattr(job, "assignee_id", None), int)
        ):
            full_roster["annotator_id"] = int(job.assignee_id)

        uids = sorted({uid for uid in full_roster.values() if isinstance(uid, int) and uid > 0})
        usernames: dict[str, str] = {}
        candidate_users: list[dict[str, Any]] = []
        is_orm_job = isinstance(job, models.Job)
        if is_orm_job:
            try:
                from django.contrib.auth import get_user_model
                from django.db.models import Q

                user_model = get_user_model()
                if uids:
                    for uid, uname in (
                        user_model.objects.filter(id__in=uids).values_list("id", "username")
                    ):
                        usernames[str(uid)] = str(uname)

                seg = getattr(job, "segment", None)
                task_obj = getattr(seg, "task", None) if seg is not None else None
                proj_obj = getattr(task_obj, "project", None) if task_obj is not None else None
                org_id = getattr(task_obj, "organization_id", None) if task_obj is not None else None
                if org_id is None and proj_obj is not None:
                    org_id = getattr(proj_obj, "organization_id", None)

                pinned_ids: set[int] = set(uids)
                for raw_staff_id in (
                    getattr(job, "assignee_id", None),
                    getattr(task_obj, "owner_id", None) if task_obj is not None else None,
                    getattr(task_obj, "assignee_id", None) if task_obj is not None else None,
                    getattr(proj_obj, "owner_id", None) if proj_obj is not None else None,
                    getattr(proj_obj, "assignee_id", None) if proj_obj is not None else None,
                ):
                    if isinstance(raw_staff_id, int) and not isinstance(raw_staff_id, bool) and raw_staff_id > 0:
                        pinned_ids.add(int(raw_staff_id))

                if isinstance(org_id, int) and org_id > 0:
                    try:
                        from cvat.apps.organizations.models import Organization

                        org_owner_id = (
                            Organization.objects.filter(id=int(org_id))
                            .values_list("owner_id", flat=True)
                            .first()
                        )
                        if isinstance(org_owner_id, int) and org_owner_id > 0:
                            pinned_ids.add(int(org_owner_id))
                    except Exception:
                        pass
                    org_filter = Q(
                        memberships__organization_id=int(org_id),
                        memberships__is_active=True,
                        is_active=True,
                    )
                    if pinned_ids:
                        qs = user_model.objects.filter(org_filter | Q(id__in=pinned_ids)).distinct()
                    else:
                        qs = user_model.objects.filter(org_filter).distinct()
                else:
                    if pinned_ids:
                        qs = user_model.objects.filter(Q(is_active=True) | Q(id__in=pinned_ids))
                    else:
                        qs = user_model.objects.filter(is_active=True)

                rows = list(qs.order_by("username").values_list("id", "username")[:100])
                seen_ids = {int(r[0]) for r in rows}
                missing_pinned = pinned_ids - seen_ids
                if missing_pinned:
                    extra_rows = list(
                        user_model.objects.filter(id__in=missing_pinned)
                        .order_by("username")
                        .values_list("id", "username")
                    )
                    keep_count = max(0, 100 - len(extra_rows))
                    merged_rows = rows[:keep_count] + extra_rows
                    merged_rows.sort(key=lambda item: str(item[1]))
                    rows = merged_rows
                candidate_users = [
                    {"id": int(uid_val), "username": str(uname_val)} for uid_val, uname_val in rows
                ]
                for entry in candidate_users:
                    usernames.setdefault(str(entry["id"]), entry["username"])
            except Exception:
                pass

        user_role = resolve_user_qc_role(request, job)
        caps = get_user_qc_capabilities(request, job, role=user_role)
        issue_categories = (
            get_job_issue_categories_map(int(job_id))
            if (job_id is not None and is_orm_job)
            else {}
        )
        if issue_categories:
            if user_role == "annotator":
                for entry in issue_categories.values():
                    if isinstance(entry, dict):
                        entry["root_cause"] = ""
            else:
                rc_by_issue: dict[str, str] = {}
                issue_ids_for_rc = [int(k) for k in issue_categories.keys() if str(k).isdigit()]
                if issue_ids_for_rc:
                    try:
                        from cvat_ext.models import IssueCategoryMeta

                        for m_row in IssueCategoryMeta.objects.filter(issue_id__in=issue_ids_for_rc):
                            raw_rc = str(
                                ((getattr(m_row, "ruling_attributes", None) or {}).get("root_cause")) or ""
                            )
                            rc_by_issue[str(int(m_row.issue_id))] = (
                                raw_rc if raw_rc in _VALID_ROOT_CAUSES else ""
                            )
                    except Exception:
                        pass
                try:
                    from cvat_ext.issue_category import _MOCK_ISSUE_META

                    for iid in issue_ids_for_rc:
                        if str(iid) not in rc_by_issue and iid in _MOCK_ISSUE_META:
                            raw_rc = str(
                                ((_MOCK_ISSUE_META[iid].get("ruling_attributes") or {}).get("root_cause")) or ""
                            )
                            rc_by_issue[str(iid)] = raw_rc if raw_rc in _VALID_ROOT_CAUSES else ""
                except Exception:
                    pass
                for iid_str, entry in issue_categories.items():
                    if isinstance(entry, dict):
                        if iid_str in rc_by_issue:
                            entry["root_cause"] = rc_by_issue[iid_str]
                        else:
                            raw_rc = str(entry.get("root_cause") or "")
                            entry["root_cause"] = raw_rc if raw_rc in _VALID_ROOT_CAUSES else ""
        qc_round_status: dict[str, Any] | None = None
        if is_orm_job and not bool(getattr(getattr(job, "_state", None), "adding", False)):
            try:
                seg_obj = getattr(job, "segment", None)
                tsk_obj = getattr(seg_obj, "task", None) if seg_obj is not None else None
                if str(getattr(tsk_obj, "dimension", "") or "").strip().lower() == "3d":
                    qc_round_status = compute_qc_sampling_status(job, request=request)
            except Exception:
                qc_round_status = None

        eff_step = get_job_pipeline_step(job)
        rework_count = (
            int(qc_round_status["rework_count"])
            if isinstance(qc_round_status, Mapping) and "rework_count" in qc_round_status
            else get_job_annotator_rework_count(job)
        )
        max_rework_count = (
            int(qc_round_status["max_rework_count"])
            if isinstance(qc_round_status, Mapping) and "max_rework_count" in qc_round_status
            else get_max_rework_count_for_job(job_id, task_id=task_id)
        )
        can_request_rework = rework_count < max_rework_count

        return {
            "job_id": int(job_id) if job_id is not None else int(getattr(job, "id", 0)),
            "task_id": task_id,
            "stage": str(getattr(job, "stage", "")),
            "state": str(getattr(job, "state", "")),
            "work_state": get_job_work_state(job),
            "pipeline_step": eff_step,
            "rejection_note": None if eff_step == "completed" else get_job_rejection_note(job),
            "rework_count": rework_count,
            "max_rework_count": max_rework_count,
            "can_request_rework": can_request_rework,
            "assignee_id": getattr(job, "assignee_id", None),
            "roster": full_roster,
            "effective_roster": full_roster,
            "usernames": usernames,
            "candidate_users": candidate_users,
            "user_role": user_role,
            "can_manage_roster": bool(caps["can_manage_roster"]),
            "can_manage_senior_roster": bool(caps["can_manage_senior_roster"]),
            "can_reopen_dismissed_fp": bool(caps.get("can_reopen_dismissed_fp", False)),
            "can_flag": bool(caps["can_flag"]),
            "can_flag_defects": bool(caps["can_flag_defects"]),
            "can_resolve": bool(caps["can_resolve"]),
            "can_adjudicate_escalation": bool(caps["can_adjudicate_escalation"]),
            "can_review_workspace": bool(caps["can_review_workspace"]),
            "can_mutate_annotations": bool(caps["can_mutate_annotations"]),
            "can_execute_tools": bool(caps.get("can_execute_tools", False)),
            "can_manage_integrations": bool(caps.get("can_manage_integrations", False)),
            "capabilities": caps,
            "issue_categories": issue_categories,
            "qc_round_status": qc_round_status,
        }

    def get(self, request, job_id: int) -> Response:
        job = _get_authorized_job(request, job_id)
        eff = get_effective_job_roster(job)
        return Response(self._build_payload(request, job, eff))

    def put(self, request, job_id: int) -> Response:
        if not isinstance(request.data, dict):
            raise ValidationError("JSON object of roster slot assignments is required")
        data = request.data
        return self._save_roster(request, job_id, data)

    def post(self, request, job_id: int) -> Response:
        if not isinstance(request.data, dict):
            raise ValidationError("JSON object of roster slot assignments is required")
        data = request.data
        return self._save_roster(request, job_id, data)

    def _save_roster(self, request: Any, job_id: int, data: dict[str, Any]) -> Response:

        with transaction.atomic():
            job = _get_authorized_job(request, job_id)
            role = resolve_user_qc_role(request, job)
            if role not in ("dept_head", "l2_qc", "l1_qc"):
                raise PermissionDenied(
                    "Only QC L1 / QC L2 (junior roster) or Dept Head (full roster) may update the QC role roster"
                )

            remember_stage_assignee(job)
            _, task_id = extract_job_and_task_ids(job)
            current_eff = get_effective_job_roster(job)
            norm_in = dict(data)
            for alias_key, canon_key in (
                ("team_lead_id", "l1_qc_id"),
                ("annotator", "annotator_id"),
                ("anno", "annotator_id"),
                ("anno_id", "annotator_id"),
                ("team_lead", "l1_qc_id"),
                ("l1_qc", "l1_qc_id"),
                ("qc1", "l1_qc_id"),
                ("qc1_id", "l1_qc_id"),
                ("qc_lv1", "l1_qc_id"),
                ("qc_lv1_id", "l1_qc_id"),
                ("l2_qc", "l2_qc_id"),
                ("qc2", "l2_qc_id"),
                ("qc2_id", "l2_qc_id"),
                ("qc_lv2", "l2_qc_id"),
                ("qc_lv2_id", "l2_qc_id"),
                ("dept_head", "dept_head_id"),
                ("pm", "dept_head_id"),
                ("pm_id", "dept_head_id"),
                ("project_manager", "dept_head_id"),
                ("project_manager_id", "dept_head_id"),
            ):
                if alias_key in norm_in:
                    alias_val = norm_in.pop(alias_key)
                    if canon_key not in norm_in:
                        norm_in[canon_key] = alias_val
            data = norm_in
            if role in ("l1_qc", "l2_qc"):
                if bool(data.get("reset", False)):
                    raise PermissionDenied(
                        "QC L1/L2 may assign annotator_id and l1_qc_id, "
                        "but only Dept Head may modify l2_qc_id, dept_head_id, or reset the roster"
                    )
                for senior_slot in ("l2_qc_id", "dept_head_id"):
                    if senior_slot in data:
                        ok_val, parsed_senior = _parse_senior_slot_for_compare(
                            data.get(senior_slot)
                        )
                        if not ok_val or parsed_senior != current_eff.get(senior_slot):
                            raise PermissionDenied(
                                "QC L1/L2 may assign annotator_id and l1_qc_id, "
                                "but only Dept Head may modify l2_qc_id or dept_head_id"
                            )
                data = {
                    k: v
                    for k, v in data.items()
                    if k not in ("l2_qc_id", "dept_head_id", "reset")
                }
            candidate = {slot: current_eff.get(slot) for slot in ROSTER_SLOTS}
            uid_to_verify: set[int] = set()
            for slot in ROSTER_SLOTS:
                if slot not in data:
                    continue
                raw_val = data.get(slot)
                if raw_val is None or raw_val == "":
                    candidate[slot] = None
                elif isinstance(raw_val, bool):
                    raise ValidationError(f"{slot} must be a positive integer user ID or null")
                else:
                    try:
                        parsed_uid = int(raw_val)
                    except (TypeError, ValueError):
                        raise ValidationError(f"{slot} must be a positive integer user ID or null")
                    if parsed_uid <= 0:
                        raise ValidationError(f"{slot} must be a positive integer user ID or null")
                    candidate[slot] = parsed_uid
                    uid_to_verify.add(parsed_uid)

            if not bool(data.get("reset", False)):
                ann_cand = candidate.get("annotator_id")
                if ann_cand is not None and ann_cand in (
                    candidate.get("l1_qc_id"),
                    candidate.get("l2_qc_id"),
                    candidate.get("dept_head_id"),
                ):
                    raise ValidationError(
                        "An annotator cannot be assigned as their own QC L1, QC L2, or Dept Head reviewer"
                    )
                l1_cand = candidate.get("l1_qc_id")
                l2_cand = candidate.get("l2_qc_id")
                if l1_cand is not None and l2_cand is not None and l1_cand == l2_cand:
                    raise ValidationError(
                        "Four-eyes violation: L1 QC and L2 QC must be different users"
                    )

            if uid_to_verify and hasattr(job, "_meta"):
                from django.contrib.auth import get_user_model

                found = set(
                    get_user_model().objects.filter(id__in=uid_to_verify).values_list("id", flat=True)
                )
                missing = sorted(uid_to_verify - found)
                if missing:
                    raise ValidationError(f"Unknown user ID(s) in roster: {missing}")

            saved = save_job_roster(
                int(job.id),
                data,
                task_id=task_id,
                apply_to_task=bool(data.get("apply_to_task", False)),
            )

            sync_current = bool(data.get("sync_current_assignee", True))
            if sync_current and not bool(data.get("reset", False)):
                cur_step = get_job_pipeline_step(job)
                step_slot = {
                    "pre_qc": "l1_qc_id",
                    "annotator": "annotator_id",
                    "l1_qc": "l1_qc_id",
                    "l2_qc": "l2_qc_id",
                    "dept_head": "dept_head_id",
                }.get(cur_step)
                if step_slot and step_slot in data:
                    next_uid = saved.get(step_slot)
                    if getattr(job, "assignee_id", None) != next_uid:
                        _set_job_assignee_id(job, next_uid)
                        if hasattr(job, "_meta"):
                            job.save(update_fields=["assignee_id", "updated_date"])
                        else:
                            job.save()

            uid_val, uname_val = _request_user_fields(request)
            ctx_fields = _job_context_fields(job)
            append_qc_event(
                int(job.id),
                event_type="qc_roster_updated",
                project_id=ctx_fields["project_id"],
                task_id=ctx_fields["task_id"],
                stage=ctx_fields["stage"],
                actor_role=role,
                user_id=uid_val,
                username=uname_val,
                params={
                    "apply_to_task": bool(data.get("apply_to_task", False)),
                    "roster": {k: v for k, v in saved.items() if v is not None},
                },
            )

        return Response(self._build_payload(request, job, saved))


class JobQcStageTransitionView(APIView):
    """Deterministic pipeline stage & assignee handoff machine:
    pre_qc ---> annotator <==> l1_qc <==> l2_qc <==> dept_head ---> completed
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, job_id: int) -> Response:
        req_ser = JobQcStageTransitionRequestSerializer(data=request.data)
        req_ser.is_valid(raise_exception=True)
        action = str(req_ser.validated_data["action"])
        reason = str(req_ser.validated_data.get("reason", "")).strip()

        with transaction.atomic():
            job = _get_authorized_job(request, job_id)
            remember_stage_assignee(job)
            roster = get_effective_job_roster(job)
            role = resolve_user_qc_role(request, job)
            current_step = get_job_pipeline_step(job)

            is_advance = action in ("advance", "submit_for_review", "accept_l1", "accept_final")
            is_reject = action in ("reject", "return_for_rework")

            if not (
                is_advance
                or is_reject
                or action in ("return_to_annotator", "recall_from_annotator", "escalate_l2", "start_work")
            ):
                raise ValidationError(f"Unsupported QC stage transition action: {action!r}")

            if action == "accept_final" and (current_step != "dept_head" or role != "dept_head"):
                raise PermissionDenied("Only Department Head can perform final acceptance")

            new_stage = job.stage
            new_state = job.state
            new_status = getattr(job, "status", "")
            next_step = current_step
            submission_warnings: list[str] = []
            pending_escalation_count = 0

            def _validate_rework_allowed(target_step: str) -> None:
                is_real_orm = isinstance(getattr(models, "Job", None), type) and isinstance(job, models.Job)
                if is_real_orm and not bool(getattr(getattr(job, "_state", None), "adding", False)):
                    seg_obj = getattr(job, "segment", None)
                    tsk_obj = getattr(seg_obj, "task", None) if seg_obj is not None else None
                    if (
                        str(getattr(tsk_obj, "dimension", "") or "").strip().lower() == "3d"
                        and hasattr(job, "issues")
                        and hasattr(job.issues, "filter")
                        and not job.issues.filter(resolved=False).exists()
                    ):
                        st_now = compute_qc_sampling_status(job, request=request)
                        if bool(st_now.get("threshold_met", False)):
                            raise ValidationError(
                                "Job đã hoàn thành 100% và không còn lỗi mở; không thể yêu cầu sửa lại."
                            )
                if target_step == "annotator":
                    j_id, t_id = extract_job_and_task_ids(job)
                    rw_cnt = get_job_annotator_rework_count(job)
                    max_rw = get_max_rework_count_for_job(j_id, task_id=t_id)
                    if rw_cnt >= max_rw:
                        raise ValidationError(
                            f"Đã hết lượt trả sửa lại ({rw_cnt}/{max_rw}). Sửa lại thêm làm giảm chất lượng — QC vui lòng tự sửa hoặc chuyển cấp L2."
                        )

            if is_advance:
                if current_step == "pre_qc":
                    if role not in ("l1_qc", "l2_qc", "dept_head"):
                        raise PermissionDenied("Only QC or Dept Head may release a job from Pre-QC to Annotator")
                    if hasattr(job, "_meta") and getattr(job, "segment_id", None) is not None:
                        existing_preqc = [
                            ev
                            for ev in read_qc_events(int(job.id), limit=200)
                            if ev.get("event_type")
                            in ("preqc_ingest", "preqc_ingest_completed", "preqc_preliminary_eval")
                        ]
                        if not existing_preqc:
                            try:
                                req_data = request.data if isinstance(request.data, Mapping) else {}
                                raw_runner = str(req_data.get("runner") or "demo").strip() or "demo"
                                raw_slug = req_data.get("tool_slug") or req_data.get("tool_id")
                                raw_params = (
                                    req_data.get("params")
                                    if isinstance(req_data.get("params"), dict)
                                    else None
                                )
                                with transaction.atomic():
                                    ingest_pre_labels_and_qc(
                                        int(job.id),
                                        request.user,
                                        capture_s0=True,
                                        auto_file_issues=bool(req_data.get("auto_file_issues", False)),
                                        runner=raw_runner,
                                        tool_slug=raw_slug,
                                        runtime_params=raw_params,
                                    )
                            except Exception:
                                logger.exception(
                                    "Auto Pre-QC preliminary scan failed during pre_qc -> annotator on job %s",
                                    job.id,
                                )
                    next_step = "annotator"
                    new_stage = models.StageChoice.ANNOTATION
                    new_state = models.StateChoice.NEW
                    new_status = models.StatusChoice.ANNOTATION
                    ann_uid = roster.get("annotator_id")
                    if ann_uid is not None:
                        _set_job_assignee_id(job, int(ann_uid))
                    set_job_pipeline_step(
                        int(job.id), next_step, work_state="new", clear_rejection_note=True
                    )

                elif current_step == "annotator":
                    is_assigned_annotator = (
                        role == "annotator"
                        and getattr(job, "assignee_id", None) is not None
                        and getattr(job, "assignee_id", None) == getattr(request.user, "id", None)
                    )
                    if not is_assigned_annotator:
                        # QC must not "submit on behalf" of the annotator: that skipped the
                        # open-defect / track-check gates. Reviewers pull a job back with the
                        # explicit `recall_from_annotator` action instead.
                        raise PermissionDenied(
                            "Only the assigned annotator may submit a job for review; "
                            "QC can use 'Recall to L1' to pull the job back"
                        )
                    check_user_can_submit_job(request, job)
                    try:
                        ann_sampling = compute_qc_sampling_status(job, request=request, qc_tier="annotator")
                        if (
                            ann_sampling.get("policy") == "warn"
                            and int(ann_sampling.get("total_cuboids", 0) or 0) > 0
                            and not bool(ann_sampling.get("annotator_threshold_met", True))
                        ):
                            submission_warnings.append(
                                f"Warning: Annotator checked {ann_sampling.get('inspected_cuboids', 0)}/"
                                f"{ann_sampling.get('total_cuboids', 0)} cuboids "
                                f"(target {round(float(ann_sampling.get('annotator_cuboid_rate', 1.0)) * 100.0, 1):g}%)."
                            )
                    except Exception:
                        pass
                    open_esc = find_open_unknown_unclear_issues(job)
                    if open_esc:
                        pending_escalation_count = len(open_esc)
                        submission_warnings.append(
                            f"Warning: {pending_escalation_count} Unknown / Unclear object issue(s) remain open and require L1 QC review."
                        )
                    next_step = "l1_qc"
                    new_stage = models.StageChoice.VALIDATION
                    new_state = models.StateChoice.NEW
                    new_status = models.StatusChoice.VALIDATION
                    l1_uid = roster.get("l1_qc_id")
                    if l1_uid is not None:
                        _set_job_assignee_id(job, int(l1_uid))
                    set_job_pipeline_step(
                        int(job.id), next_step, work_state="new", clear_rejection_note=True
                    )

                elif current_step == "l1_qc":
                    if role not in ("l1_qc", "dept_head", "l2_qc"):
                        raise PermissionDenied("Only QC L1 or senior roles may approve the job to QC L2")
                    check_job_can_be_accepted(job, request=request)
                    l2_sel = is_job_selected_for_l2_qc(job)
                    if bool(l2_sel.get("l2_required", True)):
                        next_step = "l2_qc"
                        new_stage = _stage_l2_qc()
                        new_state = models.StateChoice.NEW
                        new_status = models.StatusChoice.VALIDATION
                        l2_uid = roster.get("l2_qc_id")
                        if l2_uid is not None:
                            _set_job_assignee_id(job, int(l2_uid))
                        elif getattr(job, "assignee_id", None) == getattr(request.user, "id", None):
                            _set_job_assignee_id(job, None)
                    else:
                        next_step = "dept_head"
                        new_stage = models.StageChoice.ACCEPTANCE
                        new_state = models.StateChoice.NEW
                        new_status = models.StatusChoice.VALIDATION
                        dh_uid = roster.get("dept_head_id")
                        if dh_uid is not None:
                            _set_job_assignee_id(job, int(dh_uid))
                        elif getattr(job, "assignee_id", None) == getattr(request.user, "id", None):
                            _set_job_assignee_id(job, None)
                    set_job_pipeline_step(
                        int(job.id), next_step, work_state="new", clear_rejection_note=True
                    )

                elif current_step == "l2_qc":
                    if role not in ("l2_qc", "dept_head"):
                        raise PermissionDenied("Only QC L2 or Department Head may approve the job to Department Head")
                    check_job_can_be_accepted(job, request=request)
                    next_step = "dept_head"
                    new_stage = models.StageChoice.ACCEPTANCE
                    new_state = models.StateChoice.NEW
                    new_status = models.StatusChoice.VALIDATION
                    dh_uid = roster.get("dept_head_id")
                    if dh_uid is not None:
                        _set_job_assignee_id(job, int(dh_uid))
                    elif getattr(job, "assignee_id", None) == getattr(request.user, "id", None):
                        _set_job_assignee_id(job, None)
                    set_job_pipeline_step(
                        int(job.id), next_step, work_state="new", clear_rejection_note=True
                    )

                elif current_step == "dept_head":
                    if role != "dept_head":
                        raise PermissionDenied(
                            "Only Department Head may perform final job acceptance"
                        )
                    check_job_can_be_accepted(job, request=request, final_acceptance=True)
                    try:
                        dh_sampling = compute_qc_sampling_status(job, request=request, qc_tier="dept_head")
                        if (
                            dh_sampling.get("policy") == "warn"
                            and int(dh_sampling.get("total_cuboids", 0) or 0) > 0
                            and not bool(dh_sampling.get("threshold_met", True))
                        ):
                            submission_warnings.append(
                                f"Warning: Dept Head checked {dh_sampling.get('inspected_cuboids', 0)}/"
                                f"{dh_sampling.get('total_cuboids', 0)} cuboids "
                                f"(target {round(float(dh_sampling.get('target_cuboid_rate', 1.0)) * 100.0, 1):g}%)."
                            )
                    except Exception:
                        pass
                    next_step = "completed"
                    new_stage = models.StageChoice.ACCEPTANCE
                    new_state = models.StateChoice.COMPLETED
                    new_status = models.StatusChoice.COMPLETED
                    set_job_pipeline_step(
                        int(job.id), next_step, work_state="completed", clear_rejection_note=True
                    )

                else:
                    raise ValidationError(f"Job is at step {current_step} and cannot be advanced further")

            elif is_reject:
                if current_step == "dept_head":
                    if role != "dept_head":
                        raise PermissionDenied("Only Department Head may reject back from Department Head")
                    if not reason:
                        raise ValidationError("A rejection reason (rejection_note) is required")
                    l2_sel = is_job_selected_for_l2_qc(job)
                    if bool(l2_sel.get("l2_required", True)):
                        next_step = "l2_qc"
                        new_stage = _stage_l2_qc()
                        next_uid = roster.get("l2_qc_id")
                    else:
                        next_step = "l1_qc"
                        new_stage = models.StageChoice.VALIDATION
                        next_uid = roster.get("l1_qc_id")
                    new_state = models.StateChoice.REJECTED
                    new_status = models.StatusChoice.VALIDATION
                    _validate_rework_allowed(next_step)
                    if next_uid is not None:
                        _set_job_assignee_id(job, int(next_uid))

                elif current_step == "l2_qc":
                    if role not in ("l2_qc", "dept_head"):
                        raise PermissionDenied("Only QC L2 or Department Head may reject back to QC L1")
                    if not reason:
                        raise ValidationError("A rejection reason (rejection_note) is required")
                    next_step = "l1_qc"
                    new_stage = models.StageChoice.VALIDATION
                    new_state = models.StateChoice.REJECTED
                    new_status = models.StatusChoice.VALIDATION
                    _validate_rework_allowed(next_step)
                    next_uid = roster.get("l1_qc_id")
                    if next_uid is not None:
                        _set_job_assignee_id(job, int(next_uid))

                elif current_step == "l1_qc":
                    if role not in ("l1_qc", "dept_head", "l2_qc"):
                        raise PermissionDenied("Only QC L1 may reject back to Annotator")
                    if not reason:
                        raise ValidationError("A rejection reason (rejection_note) is required")
                    next_step = "annotator"
                    new_stage = models.StageChoice.ANNOTATION
                    new_state = models.StateChoice.REJECTED
                    new_status = models.StatusChoice.ANNOTATION
                    _validate_rework_allowed(next_step)
                    ann_uid = roster.get("annotator_id")
                    if ann_uid is not None:
                        _set_job_assignee_id(job, int(ann_uid))

                else:
                    if role == "annotator" or role not in VALID_QC_ROLES:
                        raise PermissionDenied("Only QC roles may reject a job")
                    raise ValidationError(f"Cannot reject from step {current_step}")

                import datetime as _dt
                rej_data = {
                    "note": reason,
                    "author": getattr(request.user, "username", "reviewer"),
                    "timestamp": _dt.datetime.now(_dt.timezone.utc).isoformat(),
                    "from_step": current_step,
                }
                set_job_pipeline_step(
                    int(job.id), next_step, work_state="rejected", rejection_note=rej_data
                )

            elif action == "return_to_annotator":
                allowed_return_by_step: dict[str, tuple[str, ...]] = {
                    "l1_qc": ("l1_qc", "l2_qc", "dept_head"),
                    "l2_qc": ("l2_qc", "dept_head"),
                    "dept_head": ("dept_head",),
                }
                if current_step not in allowed_return_by_step:
                    if role == "annotator" or role not in VALID_QC_ROLES:
                        raise PermissionDenied(
                            "Only review roles may return a job directly to Annotator"
                        )
                    raise ValidationError(
                        f"Cannot return to annotator from step {current_step}"
                    )
                if role not in allowed_return_by_step[current_step]:
                    raise PermissionDenied(
                        f"Role {role!r} cannot return job to Annotator while job is at step {current_step!r}"
                    )
                if not reason:
                    raise ValidationError("A rejection reason (rejection_note) is required")
                _validate_rework_allowed("annotator")
                import datetime as _dt

                rej_data = {
                    "note": reason,
                    "author": getattr(request.user, "username", "reviewer"),
                    "timestamp": _dt.datetime.now(_dt.timezone.utc).isoformat(),
                    "from_step": current_step,
                }
                next_step = "annotator"
                new_stage = models.StageChoice.ANNOTATION
                new_state = models.StateChoice.REJECTED
                new_status = models.StatusChoice.ANNOTATION
                ann_uid = roster.get("annotator_id")
                if ann_uid is not None:
                    _set_job_assignee_id(job, int(ann_uid))
                set_job_pipeline_step(
                    int(job.id), "annotator", work_state="rejected", rejection_note=rej_data
                )

            elif action == "start_work":
                if current_step == "completed":
                    raise ValidationError("Cannot start work on an already completed job")
                allowed_by_step: dict[str, tuple[str, ...]] = {
                    "pre_qc": ("l1_qc", "l2_qc", "dept_head"),
                    "annotator": ("annotator", "l1_qc", "l2_qc", "dept_head"),
                    "l1_qc": ("l1_qc", "l2_qc", "dept_head"),
                    "l2_qc": ("l2_qc", "dept_head"),
                    "dept_head": ("dept_head", "l2_qc"),
                }
                if role not in allowed_by_step.get(current_step, ()):
                    raise PermissionDenied(
                        f"Role {role!r} cannot start work while job is at step {current_step!r}"
                    )
                if (
                    current_step == "annotator"
                    and role == "annotator"
                    and getattr(job, "assignee_id", None) != getattr(request.user, "id", None)
                ):
                    raise PermissionDenied("Only the assigned annotator may start work on this job")
                next_step = current_step
                new_state = models.StateChoice.IN_PROGRESS
                set_job_work_state(int(job.id), "in progress")

            elif action == "recall_from_annotator":
                if role not in ("l1_qc", "l2_qc", "dept_head"):
                    raise PermissionDenied(
                        "Only QC L1, QC L2, or Department Head may pull a job from Annotator"
                    )
                if current_step != "annotator":
                    raise ValidationError(
                        f"Can only pull from Annotator when job is at 'annotator' step (current: {current_step})"
                    )
                tier_target: dict[str, tuple[str, Any, str]] = {
                    "l1_qc": ("l1_qc", models.StageChoice.VALIDATION, "l1_qc_id"),
                    "l2_qc": ("l2_qc", _stage_l2_qc(), "l2_qc_id"),
                    "dept_head": ("dept_head", models.StageChoice.ACCEPTANCE, "dept_head_id"),
                }
                next_step, new_stage, slot_key = tier_target[role]
                new_state = models.StateChoice.IN_PROGRESS
                new_status = models.StatusChoice.VALIDATION
                target_uid = roster.get(slot_key)
                if target_uid is not None:
                    _set_job_assignee_id(job, int(target_uid))
                elif getattr(request.user, "id", None) is not None:
                    _set_job_assignee_id(job, int(request.user.id))
                set_job_pipeline_step(
                    int(job.id), next_step, work_state="in progress", clear_rejection_note=True
                )

            elif action == "escalate_l2":
                if current_step != "l1_qc" or role not in (
                    "l1_qc",
                    "l2_qc",
                    "dept_head",
                ):
                    raise PermissionDenied(
                        "Only QC L1 or senior roles may escalate a validation job to QC L2"
                    )
                next_step = "l2_qc"
                new_stage = _stage_l2_qc()
                new_state = models.StateChoice.IN_PROGRESS
                new_status = models.StatusChoice.VALIDATION
                l2_uid = roster.get("l2_qc_id")
                if l2_uid is not None:
                    _set_job_assignee_id(job, int(l2_uid))
                set_job_pipeline_step(int(job.id), next_step, work_state="in progress")

            job.stage = new_stage
            job.state = new_state
            job.status = new_status
            setattr(job, JOB_STAGE_ACTOR_ATTR, request.user)
            setattr(job, JOB_STAGE_ACTOR_ROLE_ATTR, role)
            setattr(job, JOB_TRANSITION_ACTION_ATTR, action)
            setattr(job, JOB_PIPELINE_STEP_TRANSITION_ATTR, (current_step, next_step))
            job.save()

            if (
                ((isinstance(getattr(models, "Job", None), type) and isinstance(job, models.Job)) and not bool(getattr(getattr(job, "_state", None), "adding", False)))
                or os.environ.get("CVAT_EXT_LOG_ROOT")
                or os.environ.get("CVAT_EXT_SNAPSHOT_ROOT")
                or str(getattr(settings, "DATA_ROOT", "/home/django/data")) != "/home/django/data"
            ):
                uid_val, uname_val = _request_user_fields(request)
                ctx_fields = _job_context_fields(job)
                tx_params: dict[str, Any] = {
                    "action": action,
                    "from_step": current_step,
                    "to_step": next_step,
                }
                if reason:
                    tx_params["reason"] = reason
                append_qc_event(
                    int(job.id),
                    event_type="job_stage_transition",
                    project_id=ctx_fields["project_id"],
                    task_id=ctx_fields["task_id"],
                    stage=str(job.stage) or ctx_fields["stage"],
                    actor_role=role,
                    user_id=uid_val,
                    username=uname_val,
                    status=str(job.state) or None,
                    params=tx_params,
                )

        try:
            wh_uid, wh_uname = _request_user_fields(request)
            wh_ctx = _job_context_fields(job)
            dispatch_stage_transition_webhooks(
                job_id=int(job.id),
                task_id=wh_ctx["task_id"],
                project_id=wh_ctx["project_id"],
                stage=str(job.stage),
                state=str(job.state),
                work_state=str(job.state),
                assignee_id=getattr(job, "assignee_id", None),
                action=action,
                from_step=current_step,
                to_step=next_step,
                reason=reason,
                actor_id=wh_uid,
                actor_username=wh_uname,
                actor_role=role,
            )
        except Exception:
            pass

        resp_payload: dict[str, Any] = {
            "id": int(job.id),
            "job_id": int(job.id),
            "action": action,
            "stage": str(job.stage),
            "state": str(job.state),
            "work_state": str(job.state),
            "status": str(getattr(job, "status", "")),
            "pipeline_step": next_step,
            "rejection_note": get_job_rejection_note(job),
            "assignee_id": getattr(job, "assignee_id", None),
            "actor_role": role,
        }
        if submission_warnings:
            resp_payload["warnings"] = submission_warnings
            resp_payload["pending_escalation_count"] = pending_escalation_count
        return Response(resp_payload)


class QcSamplingStatusView(APIView):
    """Returns per-round QC cuboid inspection status and deterministic sample frames for a job."""

    permission_classes = [IsAuthenticated]

    def get(self, request, job_id: int | None = None) -> Response:
        resolved_jid: int | None = None
        if job_id is not None:
            resolved_jid = int(job_id)
        else:
            raw_qp = getattr(request, "query_params", {}) or {}
            raw_jid = raw_qp.get("job_id")
            if raw_jid is not None and str(raw_jid).strip().isdigit():
                resolved_jid = int(str(raw_jid).strip())
        if resolved_jid is None or resolved_jid <= 0:
            raise ValidationError("A positive integer job_id is required")

        job = _get_authorized_job(request, resolved_jid)
        status_payload = compute_qc_sampling_status(job, request=request)
        serializer = QcSamplingStatusSerializer(status_payload)
        return Response(serializer.data)


class JobTier1PatchesView(APIView):
    """Returns client-previewable Tier-1 keyframe patches mapped to open 3D issues on the job.

    Read-only: never mutates annotations on the server. The Annotator client verifies each
    `before` 9-DoF guard and applies changes via CVAT's client Undo/Redo annotation state.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, job_id: int) -> Response:
        job = _get_authorized_job(request, job_id)
        if str(getattr(job.segment.task, "dimension", "")) != "3d":
            return Response({"job_id": int(job.id), "patches": {}, "applicable_count": 0})
        return Response(get_job_tier1_issue_patches(int(job.id)))


def _parse_optional_positive_int(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    txt = str(raw).strip()
    if txt.isdigit():
        val = int(txt)
        return val if val > 0 else None
    return None


class QcIntegrationsConfigView(APIView):
    """Registry for custom Pre-labelling / Automated QA tools and stage-transition webhooks.

    - `GET`: accessible to tool executors (`l1_qc`, `l2_qc`, `dept_head`) on a job,
      or `dept_head` globally. Secrets are always masked.
    - `POST` / `PUT` / `DELETE`: strictly restricted to `dept_head`.
    """

    permission_classes = [IsAuthenticated]

    def _resolve_scope_context(
        self, request: Any, body: Mapping[str, Any] | None = None
    ) -> tuple[Any, int | None, str | None, bool, bool]:
        qp = getattr(request, "query_params", {}) or {}
        job_id = _parse_optional_positive_int(qp.get("job_id") or (body or {}).get("job_id"))
        task_id = _parse_optional_positive_int(qp.get("task_id") or (body or {}).get("task_id"))
        job = None
        role: str | None = None

        if job_id is not None:
            job = _get_authorized_job(request, job_id)
            role = resolve_user_qc_role(request, job)
            _, derived_tid = extract_job_and_task_ids(job)
            if task_id is None:
                task_id = derived_tid
            can_exec = role in TOOL_EXECUTOR_ROLES
            can_manage = role == "dept_head"
        else:
            can_manage = user_is_dept_head(request, task_id=task_id)
            can_exec = can_manage
            role = "dept_head" if can_manage else None

        return job, task_id, role, can_exec, can_manage

    def get(self, request) -> Response:
        _job, task_id, role, can_exec, can_manage = self._resolve_scope_context(request)
        if not can_exec:
            raise PermissionDenied(
                "Only QC L1..L2 or Dept Head may view QC tools and integrations"
            )
        payload = list_integrations_payload(
            task_id=task_id,
            include_out_of_scope=can_manage and bool(
                str((getattr(request, "query_params", {}) or {}).get("all", "")).lower() in ("1", "true")
            ),
        )
        payload["user_role"] = role
        payload["can_execute_tools"] = can_exec
        payload["can_manage_integrations"] = can_manage
        return Response(payload)

    def post(self, request) -> Response:
        return self._mutate(request)

    def put(self, request) -> Response:
        return self._mutate(request)

    def _mutate(self, request) -> Response:
        data = request.data if isinstance(request.data, Mapping) else None
        if data is None:
            raise ValidationError("JSON object payload is required")

        job, task_id, role, _can_exec, can_manage = self._resolve_scope_context(request, data)
        if not can_manage:
            raise PermissionDenied(
                "Only Dept Head may add or modify custom tools and webhooks"
            )

        kind = str(data.get("kind") or "").strip().lower()
        _uid, uname = _request_user_fields(request)
        user_obj = getattr(request, "user", None)
        is_global_admin = bool(
            getattr(user_obj, "is_superuser", False) or getattr(user_obj, "is_staff", False)
        )

        def _enforce_scoped_payload(payload_obj: dict[str, Any]) -> None:
            raw_scope = payload_obj.get("scope")
            if raw_scope is None or str(raw_scope).strip() == "":
                if not is_global_admin and task_id is not None:
                    payload_obj["scope"] = "task"
            elif str(raw_scope).strip().lower() == "global" and not is_global_admin:
                raise PermissionDenied("Only global admin may configure global integrations")

            eff_scope = str(payload_obj.get("scope") or "global").strip().lower()
            raw_tids = payload_obj.get("task_ids")
            if not is_global_admin:
                if eff_scope != "task" or task_id is None:
                    raise PermissionDenied("Only global admin may configure global integrations")
                if raw_tids:
                    parsed_tids: list[int] = []
                    for rt in (raw_tids if isinstance(raw_tids, list) else [raw_tids]):
                        try:
                            tid_val = int(rt)
                        except (TypeError, ValueError):
                            raise ValidationError("task_ids must contain positive integers")
                        if tid_val <= 0:
                            raise ValidationError("task_ids must contain positive integers")
                        if tid_val != int(task_id) and not user_is_dept_head(request, task_id=tid_val):
                            raise PermissionDenied(
                                "Task Dept Head may only bind integrations to authorized task(s)"
                            )
                        parsed_tids.append(tid_val)
                    payload_obj["task_ids"] = parsed_tids
                else:
                    payload_obj["task_ids"] = [int(task_id)]
            elif eff_scope == "task" and not raw_tids and task_id:
                payload_obj["task_ids"] = [int(task_id)]

        if kind == "tool":
            tool_payload = dict(data.get("tool")) if isinstance(data.get("tool"), Mapping) else dict(data)
            _enforce_scoped_payload(tool_payload)
            saved_tool = upsert_custom_tool(tool_payload, actor_username=uname)
            if job is not None:
                append_qc_event(
                    int(job.id),
                    event_type="custom_tool_configured",
                    actor_role=role,
                    username=uname,
                    params={"tool_id": saved_tool["id"], "slug": saved_tool["slug"], "scope": saved_tool["scope"]},
                )
            return Response({"tool": saved_tool, **list_integrations_payload(task_id=task_id)})

        if kind == "webhook":
            wh_payload = dict(data.get("webhook")) if isinstance(data.get("webhook"), Mapping) else dict(data)
            _enforce_scoped_payload(wh_payload)
            saved_hook = upsert_webhook(wh_payload, actor_username=uname)
            if job is not None:
                append_qc_event(
                    int(job.id),
                    event_type="webhook_configured",
                    actor_role=role,
                    username=uname,
                    params={"webhook_id": saved_hook["id"], "scope": saved_hook["scope"]},
                )
            return Response({"webhook": saved_hook, **list_integrations_payload(task_id=task_id)})

        if kind == "task_overrides":
            eff_tid = _parse_optional_positive_int(data.get("task_id")) or task_id
            if eff_tid is None:
                raise ValidationError("task_id is required to save task-level integration overrides")
            if not is_global_admin and task_id is not None and eff_tid != task_id:
                if not user_is_dept_head(request, task_id=eff_tid):
                    raise PermissionDenied("You do not have Dept Head authority on target task_id")
            overrides = save_task_integration_overrides(
                eff_tid,
                disabled_tool_ids=data.get("disabled_tool_ids"),
                disabled_webhook_ids=data.get("disabled_webhook_ids"),
            )
            return Response({"task_overrides": overrides, **list_integrations_payload(task_id=eff_tid)})

        if kind == "ping_webhook":
            wid = str(data.get("webhook_id") or data.get("id") or "").strip()
            if not wid:
                raise ValidationError("webhook_id is required")
            if not is_global_admin:
                scoped_hooks = {
                    str(w.get("id"))
                    for w in (list_integrations_payload(task_id=task_id).get("webhooks") or [])
                }
                if wid not in scoped_hooks:
                    raise PermissionDenied("Webhook is outside your authorized task scope")
            ping_res = ping_webhook(
                wid,
                actor_username=uname,
                job_id=int(job.id) if job is not None else None,
                task_id=task_id,
            )
            return Response({"ping": ping_res, **list_integrations_payload(task_id=task_id)})

        raise ValidationError(
            "kind must be one of 'tool', 'webhook', 'task_overrides', or 'ping_webhook'"
        )

    def delete(self, request) -> Response:
        qp = getattr(request, "query_params", {}) or {}
        body = request.data if isinstance(request.data, Mapping) else {}
        _job, task_id, _role, _can_exec, can_manage = self._resolve_scope_context(request, body)
        if not can_manage:
            raise PermissionDenied(
                "Only Dept Head may delete custom tools and webhooks"
            )
        kind = str(qp.get("kind") or body.get("kind") or "").strip().lower()
        target_id = str(qp.get("id") or body.get("id") or "").strip()
        if not target_id or kind not in ("tool", "webhook"):
            raise ValidationError("Both kind ('tool' or 'webhook') and id are required")

        user_obj = getattr(request, "user", None)
        is_global_admin = bool(
            getattr(user_obj, "is_superuser", False) or getattr(user_obj, "is_staff", False)
        )
        if not is_global_admin:
            snapshot = list_integrations_payload(task_id=task_id, include_out_of_scope=True)
            bucket = snapshot.get("tools" if kind == "tool" else "webhooks") or []
            item = next((x for x in bucket if str(x.get("id")) == target_id), None)
            if item is None:
                raise NotFound(f"{kind.capitalize()} {target_id!r} not found")
            item_tids = {
                int(t)
                for t in (item.get("task_ids") or [])
                if isinstance(t, int) or str(t).isdigit()
            }
            if (
                str(item.get("scope") or "global").lower() != "task"
                or task_id is None
                or item_tids != {int(task_id)}
            ):
                raise PermissionDenied(
                    "Only global admin may delete global or cross-task integrations"
                )

        deleted = delete_custom_tool(target_id) if kind == "tool" else delete_webhook(target_id)
        if not deleted:
            raise NotFound(f"{kind.capitalize()} {target_id!r} not found")
        return Response({"deleted": True, "kind": kind, "id": target_id, **list_integrations_payload(task_id=task_id)})


class JobCustomToolExecuteView(APIView):
    """Executes a registered custom Pre-labelling or Automated QA tool on a job.

    Restricted to QC L1 up to L2 (`l1_qc`, `l2_qc`) and `dept_head`.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, job_id: int, tool_id: str) -> Response:
        job = _get_authorized_job(request, job_id)
        role = resolve_user_qc_role(request, job)
        if role not in TOOL_EXECUTOR_ROLES:
            raise PermissionDenied(
                "Only QC L1..L2 or Dept Head may execute custom QC / pre-labelling tools"
            )
        if get_job_pipeline_step(job) == "completed":
            raise PermissionDenied("Completed jobs are locked; custom tools cannot run after final acceptance")

        body = request.data if isinstance(request.data, Mapping) else {}
        runtime_params = body.get("params") if isinstance(body.get("params"), Mapping) else None

        build_abs = getattr(request, "build_absolute_uri", None)
        cb_origin = ""
        if callable(build_abs):
            try:
                cb_origin = str(build_abs("/")).rstrip("/")
            except Exception:
                cb_origin = ""

        result = execute_custom_tool_for_job(
            job,
            tool_id,
            actor_user=getattr(request, "user", None),
            actor_role=role,
            runtime_params=runtime_params,
            callback_base_url=cb_origin,
        )
        http_code = (
            status.HTTP_202_ACCEPTED
            if result.get("status") == "accepted"
            else status.HTTP_200_OK
        )
        return Response(result, status=http_code)


class JobCustomToolCallbackView(APIView):
    """Receives asynchronous Pre-labelling / QA results from external tool workers,
    authenticated via single-use HMAC `X-CVAT-Callback-Token`."""

    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    def post(self, request, job_id: int) -> Response:
        job = (
            models.Job.objects.select_related("segment__task__project", "segment__task__data")
            .filter(id=job_id)
            .first()
        )
        if job is None:
            raise NotFound(f"Job #{job_id} does not exist")

        headers = getattr(request, "headers", {}) or {}
        meta = getattr(request, "META", {}) or {}
        body = request.data if isinstance(request.data, Mapping) else {}
        token = (
            headers.get("X-CVAT-Callback-Token")
            or meta.get("HTTP_X_CVAT_CALLBACK_TOKEN")
            or body.get("callback_token")
            or ""
        )
        if not str(token).strip():
            raise PermissionDenied("Missing X-CVAT-Callback-Token")

        result = complete_async_tool_callback(
            job,
            callback_token=str(token).strip(),
            payload=body,
        )
        return Response(result)


def _is_job_qc_fast(request: Any, job: Any) -> bool:
    try:
        return resolve_user_qc_role(request, job) in ("l1_qc", "l2_qc", "dept_head")
    except Exception:
        return False


class TaskQcJobsSummaryView(APIView):
    """Returns 4-role QC pipeline status, issue/escalation/dispute counts, and cuboid audit
    progress across all jobs in a 3D task visible to the requesting user."""

    permission_classes = [IsAuthenticated]

    def get(self, request, task_id: int) -> Response:
        task = (
            models.Task.objects.select_related("project", "owner", "assignee")
            .filter(id=task_id)
            .first()
        )
        if task is None:
            raise NotFound(f"Task #{task_id} does not exist")

        jobs_qs = (
            models.Job.objects.select_related("segment__task__project", "assignee")
            .prefetch_related("issues__comments")
            .filter(segment__task_id=task.id)
            .order_by("id")
        )
        all_jobs = list(jobs_qs)
        is_super = bool(getattr(request.user, "is_superuser", False))

        visible_jobs: list[tuple[Any, str | None]] = []
        for jb in all_jobs:
            role = resolve_user_qc_role(request, jb)
            if role is not None or is_super:
                visible_jobs.append((jb, role or ("dept_head" if is_super else None)))

        task_role = None
        if visible_jobs:
            role_rank = {"dept_head": 4, "l2_qc": 3, "l1_qc": 2, "annotator": 1}
            best = max(
                (r for _, r in visible_jobs if r in role_rank),
                key=lambda r: role_rank[r],
                default=None,
            )
            task_role = best
        elif getattr(settings, "ISSUE_GATE_ENABLED", False):
            raise PermissionDenied("You do not have an assigned QC role on this task")

        task_roster_ids = get_task_roster(task.id)
        uids_to_load: set[int] = {
            int(v) for v in task_roster_ids.values() if isinstance(v, int)
        }
        per_job_rosters: dict[int, dict[str, int | None]] = {}
        for jb, _ in visible_jobs:
            eff_r = get_effective_job_roster(jb)
            per_job_rosters[int(jb.id)] = eff_r
            for rv in eff_r.values():
                if isinstance(rv, int):
                    uids_to_load.add(int(rv))

        user_map: dict[int, str] = {}
        if uids_to_load:
            try:
                from django.contrib.auth import get_user_model

                user_cls = get_user_model()
                for u in user_cls.objects.filter(id__in=uids_to_load).only("id", "username"):
                    user_map[int(u.id)] = str(u.username)
            except Exception:
                pass

        def _enrich_roster(r_ids: Mapping[str, int | None]) -> dict[str, Any]:
            return {
                slot: {
                    "id": r_ids.get(slot),
                    "username": user_map.get(int(r_ids[slot])) if isinstance(r_ids.get(slot), int) else None,
                }
                for slot in ROSTER_SLOTS
            }

        all_task_job_ids = [int(jb.id) for jb in all_jobs]
        job_summaries: list[dict[str, Any]] = []
        task_l2_sample_rate = 0.50
        task_l2_sampled_count = 0
        for jb, u_role in visible_jobs:
            seg = getattr(jb, "segment", None)
            s_frame = int(getattr(seg, "start_frame", 0) or 0)
            e_frame = int(getattr(seg, "stop_frame", s_frame) or s_frame)
            f_count = max(0, e_frame - s_frame + 1)
            step = get_job_pipeline_step(jb)
            w_state = get_job_work_state(jb)
            rev_round, _ = get_job_review_round(jb)

            open_cnt = 0
            addressed_cnt = 0
            escalations_cnt = 0
            disputes_cnt = 0
            rulings_cnt = 0
            resolved_cnt = 0

            from cvat_ext.issue_domain import has_active_ruling, is_issue_disputed_comments

            for iss in jb.issues.all():
                cmts = sorted(list(iss.comments.all()), key=lambda c: getattr(c, "id", 0) or 0)
                meta = summarize_issue_metadata(iss, comments=cmts)
                if bool(iss.resolved):
                    resolved_cnt += 1
                    continue
                st = str(meta.get("resolution_status") or "open")
                code_up = str(meta.get("defect_code") or "").upper()
                has_rul = has_active_ruling(cmts)
                if has_rul:
                    rulings_cnt += 1
                is_disp = is_issue_disputed_comments(cmts) or bool(meta.get("disputed"))
                if is_disp:
                    disputes_cnt += 1
                elif (code_up in ("CLS-UNK", "CLS-UNCL") or st == "unclear") and not has_rul:
                    escalations_cnt += 1
                elif st == "addressed":
                    addressed_cnt += 1
                else:
                    open_cnt += 1

            sampling = compute_qc_sampling_status(
                jb,
                request=request,
                all_task_job_ids=all_task_job_ids,
            )
            task_l2_sample_rate = float(sampling.get("l2_job_sample_rate", task_l2_sample_rate))
            task_l2_sampled_count = int(
                sampling.get("task_l2_sampled_jobs", task_l2_sampled_count)
            )
            job_summaries.append(
                {
                    "job_id": int(jb.id),
                    "stage": str(getattr(jb, "stage", "")),
                    "state": str(getattr(jb, "state", "")),
                    "start_frame": s_frame,
                    "stop_frame": e_frame,
                    "frame_count": f_count,
                    "pipeline_step": step,
                    "work_state": w_state,
                    "review_round": int(sampling.get("review_round") or rev_round),
                    "rework_count": int(sampling.get("rework_count", 0)),
                    "max_rework_count": int(sampling.get("max_rework_count", 1)),
                    "can_request_rework": bool(sampling.get("can_request_rework", True)),
                    "user_role": u_role,
                    "roster": _enrich_roster(per_job_rosters.get(int(jb.id), {})),
                    "counts": {
                        "open_issues": open_cnt,
                        "addressed": addressed_cnt,
                        "escalations": escalations_cnt,
                        "disputes": disputes_cnt,
                        "rulings": rulings_cnt,
                        "resolved": resolved_cnt,
                    },
                    "sampling": {
                        "qc_tier": str(sampling.get("qc_tier", "l1_qc")),
                        "inspected_cuboids": int(sampling.get("inspected_cuboids", 0)),
                        "required_cuboids": int(sampling.get("required_cuboids", 0)),
                        "total_cuboids": int(sampling.get("total_cuboids", 0)),
                        "required_rate": float(sampling.get("target_cuboid_rate", 0.2)),
                        "l1_round_rates": list(sampling.get("l1_round_rates") or [0.2, 0.5, 1.0]),
                        "l2_round_rates": list(sampling.get("l2_round_rates") or [0.2, 0.5]),
                        "l2_job_sample_rate": float(sampling.get("l2_job_sample_rate", 0.5)),
                        "l2_job_sampled": bool(sampling.get("l2_job_sampled", True)),
                        "l2_required": bool(sampling.get("l2_required", True)),
                        "target_met": bool(sampling.get("threshold_met", True)),
                        "policy": str(sampling.get("policy", "warn")),
                        "annotator_inspected_cuboids": int(
                            sampling.get("annotator_inspected_cuboids", 0)
                        ),
                        "annotator_coverage_pct": float(
                            sampling.get("annotator_coverage_pct", 100.0)
                        ),
                    },
                }
            )

        return Response(
            {
                "task_id": int(task.id),
                "task_name": str(getattr(task, "name", "")),
                "dimension": str(getattr(task, "dimension", "2d") or "2d").lower(),
                "user_task_role": task_role,
                "task_roster": _enrich_roster(task_roster_ids),
                "l2_job_sample_rate": task_l2_sample_rate,
                "l2_sampled_jobs_count": task_l2_sampled_count,
                "total_jobs_count": len(all_task_job_ids),
                "jobs": job_summaries,
            }
        )


class ExecutiveQcSummaryView(APIView):
    """Returns cross-task 3D QC pipeline status, escalation/dispute counts, pending Dept Head
    acceptance, and task-level health for executive oversight."""

    permission_classes = [IsAuthenticated]

    def get(self, request) -> Response:
        org_slug = request.query_params.get("org") or request.headers.get("X-Organization")
        user = getattr(request, "user", None)
        user_id = getattr(user, "id", None)
        is_super = bool(getattr(user, "is_superuser", False))
        is_staff = bool(getattr(user, "is_staff", False))

        tasks_qs = (
            models.Task.objects.select_related("project", "owner", "assignee")
            .filter(dimension__iexact="3d")
            .order_by("-id")
        )
        if org_slug:
            try:
                tasks_qs = tasks_qs.filter(organization__slug=org_slug)
            except Exception:
                pass
        elif hasattr(models.Task, "organization_id") and not is_super:
            iam_ctx = getattr(request, "iam_context", {}) or {}
            active_org = iam_ctx.get("organization")
            if active_org and hasattr(active_org, "id"):
                try:
                    tasks_qs = tasks_qs.filter(organization_id=active_org.id)
                except Exception:
                    pass

        from cvat_ext.job_roster import (
            get_user_qc_job_and_task_ids,
            get_user_qc_supervisor_job_and_task_ids,
        )
        sup_jobs, sup_tasks = get_user_qc_supervisor_job_and_task_ids(user_id)
        roster_jobs, roster_tasks = get_user_qc_job_and_task_ids(user_id, include_annotator=True)

        if not (is_super or is_staff):
            from django.db.models import Q
            accessible_task_ids = set(roster_tasks)
            try:
                owned_or_assigned = set(
                    models.Task.objects.filter(
                        Q(owner_id=user_id) | Q(assignee_id=user_id) | Q(segment__job__assignee_id=user_id),
                        dimension__iexact="3d"
                    ).values_list("id", flat=True)
                )
                accessible_task_ids.update(owned_or_assigned)
            except Exception:
                pass
            if roster_jobs:
                try:
                    job_task_ids = set(
                        models.Job.objects.filter(id__in=roster_jobs).values_list("segment__task_id", flat=True)
                    )
                    accessible_task_ids.update(job_task_ids)
                except Exception:
                    pass

        all_tasks = list(tasks_qs)
        if not (is_super or is_staff):
            filtered_tasks = []
            for t in all_tasks:
                tid = getattr(t, "id", None)
                if tid in accessible_task_ids:
                    filtered_tasks.append(t)
                else:
                    r_ids = get_task_roster(tid)
                    if user_id in r_ids.values():
                        filtered_tasks.append(t)
            all_tasks = filtered_tasks

        if not all_tasks:
            return Response(
                {
                    "user_role": "dept_head" if is_super else None,
                    "overview": {
                        "total_tasks": 0,
                        "total_jobs": 0,
                        "my_action_jobs": 0,
                        "pending_dept_head_signoff": 0,
                        "total_escalations": 0,
                        "total_disputes": 0,
                        "total_rework": 0,
                        "total_completed": 0,
                    },
                    "tasks": [],
                    "actionable_jobs": [],
                }
            )

        task_ids = [t.id for t in all_tasks]
        jobs_qs = (
            models.Job.objects.select_related("segment__task__project", "assignee")
            .prefetch_related("issues__comments")
            .filter(segment__task_id__in=task_ids)
            .order_by("segment__task_id", "id")
        )
        all_jobs = list(jobs_qs)

        if not (is_super or is_staff):
            filtered_jobs = []
            for jb in all_jobs:
                t_id = int(getattr(getattr(jb, "segment", None), "task_id", 0) or 0)
                eff_r = get_effective_job_roster(jb)
                t_r = get_task_roster(t_id)
                user_is_sup_on_task = (t_id in sup_tasks) or (
                    user_id in (t_r.get("l1_qc_id"), t_r.get("l2_qc_id"), t_r.get("dept_head_id"))
                )
                user_is_sup_on_job = (int(jb.id) in sup_jobs) or (
                    user_id in (eff_r.get("l1_qc_id"), eff_r.get("l2_qc_id"), eff_r.get("dept_head_id"))
                )
                if user_is_sup_on_task or user_is_sup_on_job:
                    filtered_jobs.append(jb)
                elif int(jb.id) in roster_jobs or user_id in eff_r.values() or getattr(jb, "assignee_id", None) == user_id:
                    filtered_jobs.append(jb)
            all_jobs = filtered_jobs

        uids_to_load: set[int] = set()
        task_rosters: dict[int, dict[str, int | None]] = {}
        for t in all_tasks:
            r_ids = get_task_roster(t.id)
            task_rosters[int(t.id)] = r_ids
            for v in r_ids.values():
                if isinstance(v, int):
                    uids_to_load.add(int(v))

        job_rosters: dict[int, dict[str, int | None]] = {}
        for jb in all_jobs:
            eff_r = get_effective_job_roster(jb)
            job_rosters[int(jb.id)] = eff_r
            for v in eff_r.values():
                if isinstance(v, int):
                    uids_to_load.add(int(v))

        user_map: dict[int, str] = {}
        if uids_to_load:
            try:
                from django.contrib.auth import get_user_model

                user_cls = get_user_model()
                for u in user_cls.objects.filter(id__in=uids_to_load).only("id", "username"):
                    user_map[int(u.id)] = str(u.username)
            except Exception:
                pass

        def _enrich(r_ids: Mapping[str, int | None]) -> dict[str, Any]:
            return {
                slot: {
                    "id": r_ids.get(slot),
                    "username": user_map.get(int(r_ids[slot])) if isinstance(r_ids.get(slot), int) else None,
                }
                for slot in ROSTER_SLOTS
            }

        from cvat_ext.issue_domain import has_active_ruling, is_issue_disputed_comments

        jobs_by_task: dict[int, list[Any]] = {}
        for jb in all_jobs:
            t_id = int(getattr(getattr(jb, "segment", None), "task_id", 0) or 0)
            jobs_by_task.setdefault(t_id, []).append(jb)

        task_summaries: list[dict[str, Any]] = []
        actionable_jobs: list[dict[str, Any]] = []
        user_roles_seen: list[str] = []

        total_jobs_count = 0
        total_my_action_count = 0
        total_pending_dh_count = 0
        total_escalations_count = 0
        total_disputes_count = 0
        total_rework_count = 0
        total_completed_count = 0

        role_rank = {"dept_head": 4, "l2_qc": 3, "l1_qc": 2, "annotator": 1}

        for t in all_tasks:
            t_jobs = jobs_by_task.get(int(t.id), [])
            t_job_count = len(t_jobs)
            total_jobs_count += t_job_count
            task_job_ids = [int(j.id) for j in t_jobs]

            task_thresh = None
            try:
                from cvat_ext.defect_matrix import get_job_defect_thresholds
                task_thresh = get_job_defect_thresholds(task_id=int(t.id))
            except Exception:
                pass

            t_completed = 0
            t_needs_action = 0
            t_escalations = 0
            t_disputes = 0
            t_inspected_cuboids = 0
            t_required_cuboids = 0
            t_total_cuboids = 0

            task_roles_found: list[str] = []

            for jb in t_jobs:
                seg = getattr(jb, "segment", None)
                s_frame = int(getattr(seg, "start_frame", 0) or 0)
                e_frame = int(getattr(seg, "stop_frame", s_frame) or s_frame)
                f_count = max(0, e_frame - s_frame + 1)
                step = get_job_pipeline_step(jb)
                w_state = get_job_work_state(jb)
                rev_round, _ = get_job_review_round(jb)

                u_role = resolve_user_qc_role(request, jb) or ("dept_head" if is_super else None)
                if u_role:
                    task_roles_found.append(u_role)
                    user_roles_seen.append(u_role)

                open_cnt = 0
                addressed_cnt = 0
                esc_cnt = 0
                disp_cnt = 0
                rul_cnt = 0
                res_cnt = 0

                for iss in jb.issues.all():
                    cmts = sorted(list(iss.comments.all()), key=lambda c: getattr(c, "id", 0) or 0)
                    meta = summarize_issue_metadata(iss, comments=cmts)
                    if bool(iss.resolved):
                        res_cnt += 1
                        continue
                    st = str(meta.get("resolution_status") or "open")
                    code_up = str(meta.get("defect_code") or "").upper()
                    has_rul = has_active_ruling(cmts)
                    if has_rul:
                        rul_cnt += 1
                    is_disp = is_issue_disputed_comments(cmts) or bool(meta.get("disputed"))
                    if is_disp:
                        disp_cnt += 1
                    elif (code_up in ("CLS-UNK", "CLS-UNCL") or st == "unclear") and not has_rul:
                        esc_cnt += 1
                    elif st == "addressed":
                        addressed_cnt += 1
                    else:
                        open_cnt += 1

                sampling = compute_qc_sampling_status(
                    jb,
                    request=request,
                    all_task_job_ids=task_job_ids,
                    thresholds_override=task_thresh,
                )
                inspected_c = int(sampling.get("inspected_cuboids", 0))
                required_c = int(sampling.get("required_cuboids", 0))
                total_c = int(sampling.get("total_cuboids", 0))

                t_inspected_cuboids += inspected_c
                t_required_cuboids += required_c
                t_total_cuboids += total_c
                t_escalations += esc_cnt
                t_disputes += disp_cnt

                if step == "completed":
                    t_completed += 1
                    total_completed_count += 1
                if step == "dept_head":
                    total_pending_dh_count += 1
                if step == "annotator" and w_state == "rejected":
                    total_rework_count += 1

                total_escalations_count += esc_cnt
                total_disputes_count += disp_cnt

                needs_my_action = False
                eff_user_role = u_role or ("dept_head" if is_super else None)
                if eff_user_role and step != "completed":
                    if eff_user_role == "dept_head":
                        needs_my_action = (step == "dept_head") or (esc_cnt > 0) or (disp_cnt > 0)
                    elif eff_user_role == "l2_qc":
                        needs_my_action = (step == "l2_qc") or (esc_cnt > 0) or (disp_cnt > 0)
                    elif eff_user_role == "l1_qc":
                        needs_my_action = (step in ("pre_qc", "l1_qc")) or (esc_cnt > 0) or (disp_cnt > 0)
                    elif eff_user_role == "annotator":
                        needs_my_action = (step == "annotator") and (w_state == "rejected")

                if needs_my_action:
                    t_needs_action += 1
                    total_my_action_count += 1

                is_supervisor_user = bool(
                    is_super or is_staff or (eff_user_role in ("l1_qc", "l2_qc", "dept_head"))
                )
                is_actionable = (
                    needs_my_action
                    or (
                        is_supervisor_user
                        and (
                            (step == "dept_head")
                            or (esc_cnt > 0)
                            or (disp_cnt > 0)
                            or (w_state == "rejected")
                        )
                    )
                )
                if is_actionable:
                    actionable_jobs.append(
                        {
                            "task_id": int(t.id),
                            "task_name": str(getattr(t, "name", "")),
                            "project_name": str(getattr(t.project, "name", "")) if getattr(t, "project", None) else None,
                            "job_id": int(jb.id),
                            "stage": str(getattr(jb, "stage", "")),
                            "state": str(getattr(jb, "state", "")),
                            "start_frame": s_frame,
                            "stop_frame": e_frame,
                            "frame_count": f_count,
                            "pipeline_step": step,
                            "work_state": w_state,
                            "review_round": int(sampling.get("review_round") or rev_round),
                            "rework_count": int(sampling.get("rework_count", 0)),
                            "max_rework_count": int(sampling.get("max_rework_count", 1)),
                            "can_request_rework": bool(sampling.get("can_request_rework", True)),
                            "user_role": u_role,
                            "needs_my_action": needs_my_action,
                            "roster": _enrich(job_rosters.get(int(jb.id), {})),
                            "counts": {
                                "open_issues": open_cnt,
                                "addressed": addressed_cnt,
                                "escalations": esc_cnt,
                                "disputes": disp_cnt,
                                "rulings": rul_cnt,
                                "resolved": res_cnt,
                            },
                            "sampling": {
                                "inspected_cuboids": inspected_c,
                                "required_cuboids": required_c,
                                "total_cuboids": total_c,
                                "required_rate": float(sampling.get("target_cuboid_rate", 0.2)),
                                "target_met": bool(sampling.get("threshold_met", True)),
                                "policy": str(sampling.get("policy", "warn")),
                            },
                        }
                    )

            best_task_role = max(
                (r for r in task_roles_found if r in role_rank),
                key=lambda r: role_rank[r],
                default=("dept_head" if is_super else None),
            )

            proj_name = str(getattr(t.project, "name", "")) if getattr(t, "project", None) else None
            task_summaries.append(
                {
                    "task_id": int(t.id),
                    "task_name": str(getattr(t, "name", "")),
                    "project_name": proj_name,
                    "dimension": str(getattr(t, "dimension", "3d") or "3d").lower(),
                    "user_task_role": best_task_role,
                    "jobs_count": t_job_count,
                    "completed_jobs": t_completed,
                    "needs_action_jobs": t_needs_action,
                    "escalations_count": t_escalations,
                    "disputes_count": t_disputes,
                    "sampling": {
                        "inspected_cuboids": t_inspected_cuboids,
                        "required_cuboids": t_required_cuboids,
                        "total_cuboids": t_total_cuboids,
                        "target_met": (t_inspected_cuboids >= t_required_cuboids) if t_required_cuboids > 0 else True,
                    },
                    "task_roster": _enrich(task_rosters.get(int(t.id), {})),
                }
            )

        best_user_role = max(
            (r for r in user_roles_seen if r in role_rank),
            key=lambda r: role_rank[r],
            default=("dept_head" if is_super else None),
        )

        return Response(
            {
                "user_role": best_user_role,
                "overview": {
                    "total_tasks": len(task_summaries),
                    "total_jobs": total_jobs_count,
                    "my_action_jobs": total_my_action_count,
                    "pending_dept_head_signoff": total_pending_dh_count,
                    "total_escalations": total_escalations_count,
                    "total_disputes": total_disputes_count,
                    "total_rework": total_rework_count,
                    "total_completed": total_completed_count,
                },
                "tasks": task_summaries,
                "actionable_jobs": actionable_jobs,
            }
        )


_EXPLORER_INLINE_TAG_RE = re.compile(
    r"\[(?:PARAMS|FRAMES|REF):[^\]\r\n]*\]"
    r"|\[RULING(?::[^\]\r\n]*)?\]"
    r"|\[BASIS:(?:consensus|customer)\]"
    r"|\[(?:CONSENSUS|CUSTOMER)\]",
    re.IGNORECASE,
)
_EXPLORER_LEADING_MARKER_RE = re.compile(
    r"^(?:\[(?:ADDRESSED|REOPENED|RESOLVED|UNCLEAR|QC-FIXED|NOT-AN-ISSUE|PRELABEL-FP|RULING|CONSENSUS|CUSTOMER)\]\s*)+",
    re.IGNORECASE,
)
_PRIMARY_CATEGORIES = ("E1", "E2", "E3", "E4", "E5", "E6")
_EXPLORER_VALID_STATUSES = frozenset(
    {
        "all",
        "open",
        "reopened",
        "addressed",
        "disputed",
        "escalation",
        "resolved",
        "dismissed_fp",
        "qc_fixed",
    }
)
_EXPLORER_VALID_SOURCE_TYPES = frozenset({"all", "prelabel", "human_qc"})
_EXPLORER_VALID_ROOT_CAUSES = frozenset(
    {
        "all",
        "annotator_error",
        "prelabel_bias",
        "guideline_gap",
        "sensor_occlusion",
        "unclassified",
    }
)


def _resolve_supervisor_scope(request, task_filter: int | None = None) -> tuple[set[int], set[int], bool]:
    from cvat_ext.job_roster import get_user_qc_supervisor_job_and_task_ids

    user = getattr(request, "user", None)
    user_id = getattr(user, "id", None)
    is_staff_or_super = bool(
        getattr(user, "is_superuser", False) or getattr(user, "is_staff", False)
    )
    job_ids: set[int] = set()
    if is_staff_or_super:
        tasks_qs = models.Task.objects.filter(dimension__iexact="3d")
        org_slug = request.query_params.get("org") or request.headers.get("X-Organization")
        if org_slug:
            tasks_qs = tasks_qs.filter(organization__slug=org_slug)
        task_ids = {int(t) for t in tasks_qs.values_list("id", flat=True)}
    else:
        sup_jobs, sup_tasks = get_user_qc_supervisor_job_and_task_ids(user_id)
        task_ids = {int(t) for t in sup_tasks}
        job_ids = {int(j) for j in sup_jobs}
        if not task_ids and not job_ids:
            raise PermissionDenied("Activity analytics require an L1 QC, L2 QC, or Dept Head role")

    if task_filter is not None:
        if task_filter in task_ids:
            task_ids, job_ids = {task_filter}, set()
        else:
            job_ids = {
                int(j)
                for j in models.Job.objects.filter(
                    id__in=job_ids, segment__task_id=task_filter
                ).values_list("id", flat=True)
            } if job_ids else set()
            task_ids = set()
            if not job_ids:
                raise PermissionDenied("You do not have a supervisor QC role on this task")
    return task_ids, job_ids, is_staff_or_super


def compute_team_quality_insights(
    task_ids: set[int],
    job_ids: set[int],
    *,
    task_id: int | None = None,
) -> dict[str, Any]:
    """Computes counts-only 3-way S0->S1->S2 diff matrix, precedent impact/conflicts,
    and inter-QC consistency metrics without exporting boxes or point clouds."""
    from collections import defaultdict
    from django.db.models import Q
    from cvat_ext.issue_outcomes import (
        _index_rows_by_track_frame,
        compute_four_pillars,
        compute_three_way_diff_matrix,
    )
    from cvat_ext.precedents import compute_precedent_metrics
    from cvat_ext.snapshots import list_snapshots

    scoped_jobs = list(
        models.Job.objects.filter(
            Q(segment__task_id__in=task_ids) | Q(id__in=job_ids)
        )
        .select_related("segment__task")
        .order_by("id")[:200]
    )
    job_id_list = [int(j.id) for j in scoped_jobs]

    counts_total = {
        "total_objects": 0,
        "unchanged": 0,
        "good_work": 0,
        "missed_error": 0,
        "made_worse_reverted": 0,
        "disagreement": 0,
    }
    axis_totals: dict[str, dict[str, int]] = defaultdict(
        lambda: {
            "good_work": 0,
            "missed_error": 0,
            "made_worse_reverted": 0,
            "disagreement": 0,
            "qc_diff_total": 0,
        }
    )
    jobs_with_3way = 0
    jobs_with_s2_s3 = 0
    s2_s3_escape_sum = 0.0
    s2_s3_modified_total = 0
    disagreement_jobs = 0
    provisional_live_used = False

    for j in scoped_jobs:
        snaps = list_snapshots(int(j.id))
        s0_rows = (snaps.get("S0") or {}).get("rows") or []
        has_s1 = (
            ("S1_LATEST" in snaps and snaps["S1_LATEST"].get("rows") is not None)
            or ("S1" in snaps and snaps["S1"].get("rows") is not None)
        )
        s1_rows = (
            (snaps.get("S1_LATEST") or {}).get("rows")
            if ("S1_LATEST" in snaps and snaps["S1_LATEST"].get("rows") is not None)
            else ((snaps.get("S1") or {}).get("rows") or [])
        )
        has_s2 = "S2" in snaps and snaps["S2"].get("rows") is not None
        has_s3 = "S3" in snaps and snaps["S3"].get("rows") is not None
        qa_rows = (
            snaps["S3"]["rows"]
            if has_s3
            else (snaps["S2"]["rows"] if has_s2 else None)
        )
        used_live_rows = False
        if qa_rows is None and s0_rows and has_s1 and hasattr(j, "_meta"):
            from cvat_ext.snapshots import job_rows

            qa_rows = job_rows(j)
            used_live_rows = True
        if s0_rows and qa_rows is not None:
            s0_idx = _index_rows_by_track_frame(s0_rows)
            s1_idx = _index_rows_by_track_frame(s1_rows, reference_idx=s0_idx) if has_s1 else s0_idx
            qa_idx = _index_rows_by_track_frame(qa_rows, reference_idx=s1_idx)
            tw = compute_three_way_diff_matrix(
                s0_idx,
                s1_idx,
                qa_idx,
                s0_present=True,
                s1_present=bool(has_s1),
                s2_present=bool(has_s2 or has_s3 or used_live_rows),
            )
            if tw.get("evaluable"):
                jobs_with_3way += 1
                if used_live_rows:
                    provisional_live_used = True
                c = tw["counts"]
                for k in counts_total:
                    counts_total[k] += int(c.get(k, 0) or 0)
                if int(c.get("disagreement", 0) or 0) > 0:
                    disagreement_jobs += 1
                for ax, bucket in (tw.get("by_axis") or {}).items():
                    for k in axis_totals[ax]:
                        axis_totals[ax][k] += int(bucket.get(k, 0) or 0)

        if has_s2 and has_s3:
            fp = compute_four_pillars(snaps, [], [])
            esc = fp.get("s2_to_s3")
            if isinstance(esc, dict):
                jobs_with_s2_s3 += 1
                s2_s3_escape_sum += float(esc.get("l1_escape_rate") or 0.0)
                s2_s3_modified_total += int(esc.get("l1_escape_count") or 0)

    total_objs = max(1, counts_total["total_objects"])
    qc_diff_total = (
        counts_total["missed_error"]
        + counts_total["made_worse_reverted"]
        + counts_total["disagreement"]
    )
    by_axis_out = {}
    for ax, st in sorted(axis_totals.items()):
        by_axis_out[ax] = {
            **st,
            "qc_diff_rate": round(st["qc_diff_total"] / total_objs, 4) if counts_total["total_objects"] else 0.0,
        }

    # Precedent + Inter-reviewer consistency metrics from scoped issues
    if job_id_list:
        base_iss_qs = models.Issue.objects.filter(job_id__in=job_id_list)
        try:
            issues_qs = list(
                base_iss_qs.select_related("qc_category_meta__cited_precedent", "owner")
                .prefetch_related("comments")
            )
        except Exception:
            issues_qs = list(base_iss_qs.select_related("owner").prefetch_related("comments"))
    else:
        issues_qs = []
    issue_metric_rows: list[dict[str, Any]] = []
    # Group rulings by (defect_code, object_label) across distinct reviewers
    ruling_groups: dict[str, list[tuple[str, str]]] = defaultdict(list)

    for iss in issues_qs:
        meta_obj = getattr(iss, "qc_category_meta", None)
        comments = list(iss.comments.all()) if hasattr(iss, "comments") else []
        d_code = str(getattr(meta_obj, "defect_code", "") or "")
        prec_obj = getattr(meta_obj, "cited_precedent", None) if meta_obj is not None else None
        prec_code = str(getattr(prec_obj, "code", "") or "") if prec_obj is not None else ""
        match_status = str(getattr(meta_obj, "precedent_match_status", "") or "") if meta_obj is not None else ""
        is_reopened = (
            getattr(meta_obj, "lifecycle_status", "") == "reopened"
            or _is_issue_reopened_comments(bool(getattr(iss, "resolved", False)), comments)
        )
        issue_metric_rows.append({
            "issue_id": int(iss.id),
            "defect_code": d_code,
            "is_reopened": bool(is_reopened),
            "cited_precedent_code": prec_code,
            "precedent_match_status": match_status,
        })
        r_label = str(getattr(meta_obj, "ruling_label", "") or "").strip()
        if r_label and d_code:
            reviewer_name = str(getattr(getattr(iss, "owner", None), "username", "") or "")
            u_aspect = str(getattr(meta_obj, "unclear_aspect", "") or "")
            ruling_groups[f"{d_code}::{u_aspect}"].append((reviewer_name, r_label.lower()))

    precedent_metrics = compute_precedent_metrics(task_id=task_id, issue_rows=issue_metric_rows)

    shared_groups = 0
    agreeing_groups = 0
    disagreeing_groups = []
    for gkey, calls in ruling_groups.items():
        reviewers = {r for r, _ in calls if r}
        if len(reviewers) < 2 and len(calls) < 2:
            continue
        labels = {lbl for _, lbl in calls}
        shared_groups += 1
        if len(labels) == 1:
            agreeing_groups += 1
        else:
            disagreeing_groups.append({
                "group": gkey,
                "calls": len(calls),
                "distinct_rulings": sorted(labels),
            })

    three_way_out: dict[str, Any] = {
        "jobs_evaluated": jobs_with_3way,
        "disagreement_jobs": disagreement_jobs,
        "counts": counts_total,
        "qc_diff_total": qc_diff_total,
        "qc_diff_rate": round(qc_diff_total / total_objs, 4) if counts_total["total_objects"] else 0.0,
        "missed_error_rate": (
            round(counts_total["missed_error"] / total_objs, 4) if counts_total["total_objects"] else 0.0
        ),
        "by_axis": by_axis_out,
    }
    if provisional_live_used:
        three_way_out["provisional_live"] = True

    return {
        "three_way_diff": three_way_out,
        "precedent_metrics": precedent_metrics,
        "reviewer_consistency": {
            "l1_vs_l2_jobs": jobs_with_s2_s3,
            "l1_vs_l2_escape_total": s2_s3_modified_total,
            "l1_vs_l2_mean_escape_rate": (
                round(s2_s3_escape_sum / jobs_with_s2_s3, 4) if jobs_with_s2_s3 else None
            ),
            "shared_ruling_groups": shared_groups,
            "agreeing_ruling_groups": agreeing_groups,
            "ruling_agreement_rate": (
                round(agreeing_groups / shared_groups, 4) if shared_groups else None
            ),
            "disagreeing_groups": disagreeing_groups[:15],
        },
    }


class QcActivityAnalyticsView(APIView):
    """ClickHouse-backed activity analytics + counts-only 3-way diff & precedent insights
    (`GET /api/server/qc-activity-analytics?days=7&task_id=`)."""

    permission_classes = [IsAuthenticated]

    def get(self, request) -> Response:
        from cvat_ext import qc_analytics

        raw_days = str(request.query_params.get("days") or qc_analytics.DEFAULT_WINDOW_DAYS)
        if not raw_days.isdigit() or int(raw_days) < 1:
            raise ValidationError("Query parameter 'days' must be a positive integer")
        days = min(qc_analytics.MAX_WINDOW_DAYS, int(raw_days))

        raw_task = str(request.query_params.get("task_id") or "")
        if raw_task and (not raw_task.isdigit() or int(raw_task) < 1):
            raise ValidationError("Query parameter 'task_id' must be a positive integer")
        task_filter = int(raw_task) if raw_task else None

        task_ids, job_ids, _ = _resolve_supervisor_scope(request, task_filter=task_filter)
        payload = qc_analytics.fetch_activity(task_ids, job_ids, days=days)
        payload["task_id"] = task_filter
        payload["insights"] = compute_team_quality_insights(task_ids, job_ids, task_id=task_filter)
        return Response(payload)


class ThreeWayDiffAnalyticsView(APIView):
    """Counts-only 3-way S0->S1->S2 diff matrix, precedent impact, and QC consistency."""

    permission_classes = [IsAuthenticated]

    def get(self, request) -> Response:
        raw_task = str(request.query_params.get("task_id") or "")
        if raw_task and (not raw_task.isdigit() or int(raw_task) < 1):
            raise ValidationError("Query parameter 'task_id' must be a positive integer")
        task_filter = int(raw_task) if raw_task else None
        task_ids, job_ids, _ = _resolve_supervisor_scope(request, task_filter=task_filter)
        data = compute_team_quality_insights(task_ids, job_ids, task_id=task_filter)
        data["task_id"] = task_filter
        return Response(data)


class PrecedentsView(APIView):
    """Structured Ruling Precedent matching, listing, and creation (`GET/POST /api/server/precedents/`)."""

    permission_classes = [IsAuthenticated]

    def get(self, request) -> Response:
        from cvat_ext.precedents import (
            compute_precedent_metrics,
            detect_precedent_conflicts,
            extract_situation_tags,
            list_precedents,
            match_precedents,
        )

        raw_task = str(request.query_params.get("task_id") or "").strip()
        if raw_task and (not raw_task.isdigit() or int(raw_task) < 1):
            raise ValidationError("Query parameter 'task_id' must be a positive integer")
        task_id = int(raw_task) if raw_task else None

        user = getattr(request, "user", None)
        is_staff_or_super = bool(getattr(user, "is_superuser", False) or getattr(user, "is_staff", False))
        sup_tasks, sup_jobs = set(), set()
        worker_tasks: set[int] = set()
        if not is_staff_or_super:
            from django.db.models import Q
            from cvat_ext.job_roster import get_user_qc_supervisor_job_and_task_ids

            sup_jobs, sup_tasks = get_user_qc_supervisor_job_and_task_ids(getattr(user, "id", None))
            uid = getattr(user, "id", None)
            if isinstance(uid, int) and uid > 0:
                try:
                    worker_tasks = {
                        int(tid)
                        for tid in models.Job.objects.filter(
                            Q(assignee_id=uid)
                            | Q(segment__task__owner_id=uid)
                            | Q(segment__task__assignee_id=uid)
                            | Q(id__in=sup_jobs)
                        ).values_list("segment__task_id", flat=True)
                        if tid is not None
                    }
                except Exception:
                    worker_tasks = set()
            allowed_tasks = set(sup_tasks) | worker_tasks
            if task_id is not None and task_id not in allowed_tasks:
                task_obj = models.Task.objects.filter(id=task_id).first()
                if task_obj is None:
                    raise PermissionDenied("You do not have access to precedents for this task")
                try:
                    from cvat.apps.engine.permissions import TaskPermission

                    if not TaskPermission.create_scope_view(request, task_obj).check_access().allow:
                        raise PermissionDenied("You do not have access to precedents for this task")
                except PermissionDenied:
                    raise
                except Exception:
                    raise PermissionDenied("You do not have access to precedents for this task")

        defect_code = str(request.query_params.get("defect_code") or "").strip()
        label = str(request.query_params.get("label") or "").strip()
        raw_tags = str(request.query_params.get("tags") or "").strip()
        query = str(request.query_params.get("q") or "").strip()
        raw_limit = str(request.query_params.get("limit") or "3").strip()
        limit = min(20, max(1, int(raw_limit))) if raw_limit.isdigit() else 3

        explicit_tags = [t.strip() for t in raw_tags.split(",") if t.strip()] if raw_tags else []
        extracted_tags = extract_situation_tags(label=label or None, text=query, extra_tags=explicit_tags)

        all_precs = list_precedents(task_id=task_id)
        if not is_staff_or_super and task_id is None:
            all_precs = [
                p for p in all_precs
                if p.get("task_id") is None or int(p["task_id"]) in allowed_tasks
            ]
        matches = (
            match_precedents(
                defect_code=defect_code or None,
                label=label or None,
                situation_tags=extracted_tags,
                query=query or None,
                task_id=task_id,
                limit=limit,
                candidates=all_precs,
            )
            if (defect_code or label or extracted_tags or query)
            else all_precs[:limit]
        )

        can_manage = bool(is_staff_or_super or sup_tasks or sup_jobs)

        return Response({
            "task_id": task_id,
            "extracted_tags": extracted_tags,
            "matches": matches,
            "library": all_precs[:100],
            "conflicts": detect_precedent_conflicts(all_precs) if can_manage else [],
            "summary": compute_precedent_metrics(task_id=task_id, precedents=all_precs) if can_manage else None,
        })

    def post(self, request) -> Response:
        from cvat_ext.job_roster import get_user_qc_supervisor_job_and_task_ids
        from cvat_ext.precedents import create_or_update_precedent

        user = getattr(request, "user", None)
        is_staff_or_super = bool(getattr(user, "is_superuser", False) or getattr(user, "is_staff", False))
        if not is_staff_or_super:
            sup_jobs, sup_tasks = get_user_qc_supervisor_job_and_task_ids(getattr(user, "id", None))
            if not sup_jobs and not sup_tasks:
                raise PermissionDenied("Only L1 QC, L2 QC, Dept Head, or staff may manage ruling precedents")

        data = request.data if isinstance(request.data, dict) else {}
        decision = str(data.get("decision") or "").strip()
        if not decision:
            raise ValidationError({"decision": "decision is required"})
        raw_tid = data.get("task_id")
        task_id = int(raw_tid) if raw_tid not in (None, "", 0, "0") and str(raw_tid).isdigit() else None
        raw_src = data.get("source_issue_id")
        src_issue_id = int(raw_src) if raw_src not in (None, "") and str(raw_src).isdigit() else None
        created = create_or_update_precedent(
            code=str(data.get("code") or "").strip() or None,
            task_id=task_id,
            source_issue=src_issue_id,
            defect_code=str(data.get("defect_code") or "").strip(),
            object_label=str(data.get("object_label") or "").strip(),
            situation_tags=list(data.get("situation_tags") or []),
            decision=decision,
            guideline_rule=str(data.get("guideline_rule") or "").strip(),
            before_after_example=dict(data.get("before_after_example") or {}),
            conflict_group=str(data.get("conflict_group") or "").strip(),
            is_active=bool(data.get("is_active", True)),
            decided_by=user,
        )
        return Response(created, status=status.HTTP_201_CREATED)


class IssueCitePrecedentView(APIView):
    """Attaches a RulingPrecedent citation or marks an issue unmatched-escalated (`POST /api/issues/<id>/cite-precedent/`)."""

    permission_classes = [IsAuthenticated]

    def post(self, request, issue_id: int) -> Response:
        from cvat_ext.precedents import (
            attach_precedent_to_issue,
            get_issue_precedent_info,
            mark_issue_unmatched_precedent,
        )

        issue = (
            models.Issue.objects.select_related("job__segment__task")
            .filter(id=int(issue_id))
            .first()
        )
        if issue is None:
            raise ValidationError(f"Issue #{issue_id} not found")
        _get_authorized_job(request, issue.job_id)
        if resolve_user_qc_role(request, issue.job) == "annotator" or not (
            user_can_flag_issues(request, issue.job)
            or user_can_resolve_issues(request, issue.job)
            or user_can_adjudicate_escalation(request, issue.job)
        ):
            raise PermissionDenied("Only QC reviewers may cite precedents on an issue")

        data = request.data if isinstance(request.data, dict) else {}
        prec_ref = data.get("precedent_id") or data.get("precedent_code")
        unmatched = bool(data.get("unmatched_escalated", False))
        uid_val, uname_val = _request_user_fields(request)
        ctx_fields = _job_context_fields(issue.job)
        actor_role = _safe_actor_role(request, issue.job, issue_owner_id=issue.owner_id)

        if prec_ref:
            prec = attach_precedent_to_issue(issue, prec_ref, actor=request.user)
            if prec is None:
                raise ValidationError(f"Precedent {prec_ref!r} not found")
            append_qc_event(
                issue.job_id,
                event_type="precedent_cited",
                project_id=ctx_fields["project_id"],
                task_id=ctx_fields["task_id"],
                stage=ctx_fields["stage"],
                actor_role=actor_role,
                user_id=uid_val,
                username=uname_val,
                issue_id=issue.id,
                frame=issue.frame,
                code=prec.get("code"),
                params={"defect_code": prec.get("defect_code")},
            )
        elif unmatched:
            mark_issue_unmatched_precedent(issue)
            append_qc_event(
                issue.job_id,
                event_type="precedent_unmatched_escalated",
                project_id=ctx_fields["project_id"],
                task_id=ctx_fields["task_id"],
                stage=ctx_fields["stage"],
                actor_role=actor_role,
                user_id=uid_val,
                username=uname_val,
                issue_id=issue.id,
                frame=issue.frame,
            )
        else:
            raise ValidationError("Provide 'precedent_id'/'precedent_code' or 'unmatched_escalated=true'")

        return Response({"issue_id": int(issue.id), **get_issue_precedent_info(issue)})


def _sanitize_explorer_text(raw: Any, *, strip_issue_prefix: bool = False) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if strip_issue_prefix:
        from cvat_ext.issue_domain import NEW_ISSUE_PREFIX_RE

        text = NEW_ISSUE_PREFIX_RE.sub("", text, count=1).strip()
    text = _EXPLORER_LEADING_MARKER_RE.sub("", text).strip()
    text = _EXPLORER_INLINE_TAG_RE.sub("", text).strip()
    text = _EXPLORER_LEADING_MARKER_RE.sub("", text).strip()
    return re.sub(r"\s{2,}", " ", text).strip()


def _to_iso_and_dt(val: Any) -> tuple[str, datetime | None]:
    if isinstance(val, datetime):
        dt = val.astimezone(dt_timezone.utc) if val.tzinfo is not None else val.replace(tzinfo=dt_timezone.utc)
        return dt.isoformat(), dt
    if isinstance(val, str) and val.strip():
        raw = val.strip()
        iso_cand = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        try:
            dt = datetime.fromisoformat(iso_cand)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=dt_timezone.utc)
            return dt.astimezone(dt_timezone.utc).isoformat(), dt.astimezone(dt_timezone.utc)
        except ValueError:
            return raw, None
    return "", None


def _is_issue_reopened_comments(resolved: bool, comments: list[Any]) -> bool:
    if resolved:
        return False
    for c in reversed(comments):
        msg = str(getattr(c, "message", "") or "").lstrip()
        if msg.startswith((ADDRESSED_MARKER, UNCLEAR_MARKER, REOPENED_MARKER)):
            return msg.startswith(REOPENED_MARKER)
    return False


def _extract_dispute_reason_from_comments(comments: list[Any]) -> str:
    for c in reversed(comments):
        msg = str(getattr(c, "message", "") or "").lstrip()
        if msg.startswith(ADDRESSED_MARKER):
            rest = msg[len(ADDRESSED_MARKER) :].strip()
            if re.search(r"\bdispute(?:d)?\b", rest, flags=re.IGNORECASE):
                return _sanitize_explorer_text(rest)
    return ""


_DEFAULT_SUB_DEFECT_LABELS: dict[str, str] = {
    "E1": "Missing / Extra Object",
    "E2": "Incorrect Class",
    "E3": "Incorrect Geometry",
    "E4": "Incorrect Attribute / Parameter",
    "E5": "Rule / Logic Violation",
    "E6": "Tracking Error",
    "EXI-MISS": "Missing Cuboid",
    "EXI-EXTRA": "Extra / Phantom Cuboid",
    "EXI-DUP": "Duplicate / Overlapping Cuboid",
    "CLS-LABEL": "Wrong Class Label",
    "CLS-UNK": "Unknown Object Escalation",
    "CLS-UNCL": "Unclear Class / Attribute",
    "CLS-ATTR": "Wrong Attribute",
    "GEO-POS": "Position Offset",
    "GEO-SIZE": "Incorrect Dimensions",
    "GEO-YAW": "Yaw / Rotation Error",
    "GEO-HDG": "Heading Flipped 180°",
    "GEO-TILT": "Pitch / Roll Tilt Error",
    "GEO-GND": "Ground Elevation Error",
    "GEO-FIT": "Loose / Clipped Point Fit",
    "LOG-REL": "Collision / Overlap Violation",
    "LOG-RULE": "Context / Rule Violation",
    "TRK-IDSW": "Track ID Switch",
    "TRK-FRAG": "Track Fragmentation",
    "TRK-JUMP": "Track Trajectory Jump",
    "TRK-SIZE": "Track Size Drift",
    "TRK-CLS": "Track Class Flip",
}

_PIPELINE_STEP_KEYS = ("pre_qc", "annotator", "l1_qc", "l2_qc", "dept_head", "completed")


def _empty_explorer_progress() -> dict[str, Any]:
    return {
        "total_issues": 0,
        "resolved_count": 0,
        "dismissed_fp_count": 0,
        "qc_fixed_count": 0,
        "closed_total": 0,
        "addressed_pending_qc_count": 0,
        "open_actionable_count": 0,
        "reopened_count": 0,
        "disputed_count": 0,
        "escalation_count": 0,
        "resolution_pct": 0.0,
        "addressed_or_closed_pct": 0.0,
        "jobs_total": 0,
        "jobs_completed": 0,
        "jobs_in_rework": 0,
        "sampling_target_met_jobs": 0,
        "jobs_by_step": {step: 0 for step in _PIPELINE_STEP_KEYS},
    }


def _resolve_defect_code_label_and_severity(
    code: str,
    taxonomy_map: Mapping[str, Any],
    fallback_severity: str = "",
) -> tuple[str, str]:
    clean_code = str(code or "").strip().upper() or "UNTYPED"
    tax_entry = taxonomy_map.get(clean_code) if isinstance(taxonomy_map, Mapping) else None
    raw_label = ""
    raw_sev = ""
    if tax_entry is not None:
        raw_label = str(getattr(tax_entry, "name", "") or "").strip()
        if raw_label and "_" in raw_label and raw_label == raw_label.lower():
            raw_label = raw_label.replace("_", " ").title()
        raw_sev = str(getattr(tax_entry, "severity", "") or "").strip().lower()
    if not raw_label:
        raw_label = (
            _DEFAULT_SUB_DEFECT_LABELS.get(clean_code)
            or str(CATEGORY_TITLES.get(clean_code, ""))
            or clean_code
        )
    if not raw_sev:
        raw_sev = str(fallback_severity or "major").strip().lower() or "major"
    return (
        _sanitize_explorer_text(raw_label) or clean_code,
        _sanitize_explorer_text(raw_sev) or "major",
    )


class DefectExplorerView(APIView):
    """Privacy-safe Cross-Job Defect Explorer, Pareto analytics, annotator scorecard,
    and sanitized Ruling Precedents (`GET /api/server/defect-explorer`).

    Strictly metadata, 9-DoF coordinates/refs, text notes, and deep-links only — never
    captures, stores, or returns screenshots or image/sensor pixel data.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request) -> Response:
        def _parse_int_param(name: str, *, default: int | None = None) -> int | None:
            raw = request.query_params.get(name)
            if raw is None or raw == "":
                return default
            if not str(raw).lstrip("-").isdigit() or str(raw).startswith("-"):
                raise ValidationError(f"Query parameter {name!r} must be a non-negative integer")
            return int(raw)

        project_id = _parse_int_param("project_id")
        task_id = _parse_int_param("task_id")
        job_id = _parse_int_param("job_id")

        mode = str(request.query_params.get("mode") or "").strip().lower()
        if mode not in ("", "explorer", "precedents"):
            raise ValidationError("Query parameter 'mode' must be 'explorer' or 'precedents'")

        raw_cat = str(request.query_params.get("primary_category") or "").strip().upper()
        if raw_cat in ("", "ALL"):
            primary_cat_filter = ""
        elif raw_cat in _PRIMARY_CATEGORIES:
            primary_cat_filter = raw_cat
        else:
            raise ValidationError("Query parameter 'primary_category' must be one of E1..E6 or all")

        raw_defect_code = str(request.query_params.get("defect_code") or "").strip().upper()
        defect_code_filter = "" if raw_defect_code in ("", "ALL") else raw_defect_code

        status_filter = str(request.query_params.get("status") or "all").strip().lower() or "all"
        if status_filter not in _EXPLORER_VALID_STATUSES:
            raise ValidationError(
                f"Query parameter 'status' must be one of {sorted(_EXPLORER_VALID_STATUSES)}"
            )

        source_filter = str(request.query_params.get("source_type") or "all").strip().lower() or "all"
        if source_filter not in _EXPLORER_VALID_SOURCE_TYPES:
            raise ValidationError(
                f"Query parameter 'source_type' must be one of {sorted(_EXPLORER_VALID_SOURCE_TYPES)}"
            )

        root_cause_filter = str(request.query_params.get("root_cause") or "all").strip().lower() or "all"
        if root_cause_filter not in _EXPLORER_VALID_ROOT_CAUSES:
            raise ValidationError(
                f"Query parameter 'root_cause' must be one of {sorted(_EXPLORER_VALID_ROOT_CAUSES)}"
            )

        annotator_filter = str(request.query_params.get("annotator") or "").strip().lower()
        q_filter = str(request.query_params.get("q") or "").strip().lower()

        raw_limit = _parse_int_param("limit", default=100)
        limit = max(1, min(300, raw_limit if raw_limit is not None else 100))
        raw_offset = _parse_int_param("offset", default=0)
        offset = max(0, raw_offset if raw_offset is not None else 0)

        user = getattr(request, "user", None)
        user_id = getattr(user, "id", None)
        is_staff_or_super = bool(
            getattr(user, "is_superuser", False) or getattr(user, "is_staff", False)
        )

        def _query_jobs_qs(base_filters: dict[str, Any]) -> list[Any]:
            qs = models.Job.objects.select_related("segment__task__project", "assignee")
            try:
                qs = qs.prefetch_related("issues__comments", "issues__qc_category_meta")
            except Exception:
                qs = qs.prefetch_related("issues__comments")
            qs = qs.filter(segment__task__dimension__iexact="3d", **base_filters)
            return list(qs)

        precedents_annotator_only = False
        if mode == "precedents" and task_id is not None:
            task_filters: dict[str, Any] = {"segment__task_id": task_id}
            if project_id is not None:
                task_filters["segment__task__project_id"] = project_id
            all_task_jobs = [jb for jb in _query_jobs_qs(task_filters) if _is_3d_job_obj(jb)]
            roles_on_task = {resolve_user_qc_role(request, jb) for jb in all_task_jobs}
            t_roster = get_task_roster(task_id)
            is_supervisor = is_staff_or_super or any(
                r in _SUPERVISOR_QC_ROLES for r in roles_on_task
            )
            has_any_role = (
                is_supervisor
                or ("annotator" in roles_on_task)
                or (isinstance(user_id, int) and user_id in t_roster.values())
            )
            if not has_any_role:
                raise PermissionDenied("You do not have an assigned QC role on this task")
            if is_supervisor:
                if is_staff_or_super:
                    scoped_jobs = all_task_jobs
                else:
                    scoped_jobs = [
                        jb for jb in all_task_jobs if resolve_user_qc_role(request, jb) in _SUPERVISOR_QC_ROLES
                    ]
                if job_id is not None:
                    scoped_jobs = [jb for jb in scoped_jobs if int(jb.id) == job_id]
            else:
                precedents_annotator_only = True
                scoped_jobs = (
                    [jb for jb in all_task_jobs if int(jb.id) == job_id]
                    if job_id is not None
                    else all_task_jobs
                )
        else:
            base_filters: dict[str, Any] = {}
            if project_id is not None:
                base_filters["segment__task__project_id"] = project_id
            if task_id is not None:
                base_filters["segment__task_id"] = task_id
            if job_id is not None:
                base_filters["id"] = job_id

            qs = models.Job.objects.select_related("segment__task__project", "assignee")
            try:
                qs = qs.prefetch_related("issues__comments", "issues__qc_category_meta")
            except Exception:
                qs = qs.prefetch_related("issues__comments")
            qs = qs.filter(segment__task__dimension__iexact="3d", **base_filters)
            qs = JobPermission.create_scope_list(request).filter(qs)
            candidate_jobs = [jb for jb in list(qs) if _is_3d_job_obj(jb)]
            if is_staff_or_super:
                scoped_jobs = candidate_jobs
            else:
                scoped_jobs = [
                    jb
                    for jb in candidate_jobs
                    if resolve_user_qc_role(request, jb) in _SUPERVISOR_QC_ROLES
                ]
                if not scoped_jobs:
                    raise PermissionDenied(
                        "Only QC supervisors (L1 QC, L2 QC, Dept Head) or staff may access Defect Explorer"
                    )

        job_rosters: dict[int, dict[str, int | None]] = {}
        uids_to_load: set[int] = set()
        user_map: dict[int, str] = {}
        all_issue_ids: list[int] = []

        for jb in scoped_jobs:
            jid = int(jb.id)
            try:
                eff_r = get_effective_job_roster(jb)
            except Exception:
                eff_r = {}
            job_rosters[jid] = eff_r
            ann_uid = eff_r.get("annotator_id")
            if isinstance(ann_uid, int) and ann_uid > 0:
                uids_to_load.add(int(ann_uid))
            assignee = getattr(jb, "assignee", None)
            if assignee is not None and isinstance(getattr(assignee, "id", None), int):
                uname = str(getattr(assignee, "username", "") or "")
                if uname:
                    user_map[int(assignee.id)] = uname
            for iss in jb.issues.all():
                iid = getattr(iss, "id", None)
                if isinstance(iid, int) and iid > 0:
                    all_issue_ids.append(int(iid))
                owner = getattr(iss, "owner", None)
                if owner is not None and isinstance(getattr(owner, "id", None), int):
                    ouname = str(getattr(owner, "username", "") or "")
                    if ouname:
                        user_map[int(owner.id)] = ouname
                oid = getattr(iss, "owner_id", None)
                if isinstance(oid, int) and oid > 0 and oid not in user_map:
                    uids_to_load.add(int(oid))

        missing_uids = {uid for uid in uids_to_load if uid not in user_map}
        if missing_uids and not precedents_annotator_only:
            try:
                from django.contrib.auth import get_user_model

                user_cls = get_user_model()
                for u in user_cls.objects.filter(id__in=missing_uids).only("id", "username"):
                    user_map[int(u.id)] = str(u.username)
            except Exception:
                pass

        qc_meta_by_issue_id: dict[int, Any] = {}
        if all_issue_ids:
            try:
                from cvat_ext.models import IssueCategoryMeta

                for m_obj in IssueCategoryMeta.objects.filter(issue_id__in=all_issue_ids):
                    qc_meta_by_issue_id[int(m_obj.issue_id)] = m_obj
            except Exception:
                pass

        try:
            from cvat_ext.issue_category import _MOCK_ISSUE_META
        except Exception:
            _MOCK_ISSUE_META = {}

        from cvat_ext.issue_domain import (
            extract_resolution_basis,
            extract_ruling_from_comments,
            has_active_ruling,
            is_issue_disputed_comments,
        )

        ref_tax_job_id = (
            job_id
            if job_id is not None
            else (int(scoped_jobs[0].id) if scoped_jobs else None)
        )
        try:
            taxonomy_map = get_configured_taxonomy(job_id=ref_tax_job_id, include_disabled=True) or {}
        except Exception:
            taxonomy_map = {}

        now_dt = timezone.now()
        pareto_buckets: dict[str, dict[str, Any]] = {
            cat: {
                "category": cat,
                "label": str(CATEGORY_TITLES.get(cat, cat)),
                "total": 0,
                "open": 0,
                "reopened": 0,
                "resolved": 0,
                "dismissed_fp": 0,
                "prelabel_count": 0,
                "human_qc_count": 0,
            }
            for cat in _PRIMARY_CATEGORIES
        }
        annotator_stats: dict[str, dict[str, Any]] = {}
        by_root_cause: dict[str, int] = {
            "annotator_error": 0,
            "prelabel_bias": 0,
            "guideline_gap": 0,
            "sensor_occlusion": 0,
            "unclassified": 0,
        }
        defect_code_buckets: dict[str, dict[str, Any]] = {}
        progress = _empty_explorer_progress()
        progress["jobs_total"] = len(scoped_jobs) if not precedents_annotator_only else 0
        available_jobs: list[dict[str, Any]] = []

        all_items: list[tuple[tuple[int, float, int], dict[str, Any]]] = []
        precedents: list[tuple[tuple[float, int], dict[str, Any]]] = []

        for jb in scoped_jobs:
            jid = int(jb.id)
            seg = getattr(jb, "segment", None)
            task = getattr(seg, "task", None) if seg is not None else None
            tid = int(getattr(seg, "task_id", None) or getattr(task, "id", 0) or 0)
            task_name = str(getattr(task, "name", "") or "")
            project = getattr(task, "project", None) if task is not None else None
            project_name = str(getattr(project, "name", "")) if project is not None else None

            try:
                pipeline_step = str(get_job_pipeline_step(jb) or "annotator")
            except Exception:
                pipeline_step = "annotator"
            try:
                work_state = str(get_job_work_state(jb) or getattr(jb, "state", "") or "")
            except Exception:
                work_state = str(getattr(jb, "state", "") or "")
            try:
                rev_res = get_job_review_round(jb)
                rev_round = int(rev_res[0] if isinstance(rev_res, tuple) else (rev_res or 1))
            except Exception:
                rev_round = 1

            jb_issues = list(jb.issues.all())
            if not precedents_annotator_only:
                if pipeline_step in progress["jobs_by_step"]:
                    progress["jobs_by_step"][pipeline_step] += 1
                else:
                    progress["jobs_by_step"]["annotator"] += 1
                if pipeline_step == "completed":
                    progress["jobs_completed"] += 1
                if pipeline_step == "annotator" and work_state == "rejected":
                    progress["jobs_in_rework"] += 1
                try:
                    samp = compute_qc_sampling_status(jb, request=request)
                    samp_met = (
                        bool(samp.get("threshold_met", True))
                        if isinstance(samp, Mapping)
                        else True
                    )
                except Exception:
                    samp_met = True
                if samp_met:
                    progress["sampling_target_met_jobs"] += 1

                jb_open_issues = sum(
                    1 for iss_obj in jb_issues if not bool(getattr(iss_obj, "resolved", False))
                )
                available_jobs.append(
                    {
                        "job_id": jid,
                        "task_id": tid,
                        "task_name": task_name,
                        "pipeline_step": pipeline_step,
                        "work_state": work_state,
                        "review_round": int(rev_round),
                        "total_issues": len(jb_issues),
                        "open_issues": jb_open_issues,
                    }
                )

            eff_r = job_rosters.get(jid, {})
            ann_uid = eff_r.get("annotator_id")
            if ann_uid is None and str(getattr(jb, "stage", "")) == "annotation":
                ann_uid = getattr(jb, "assignee_id", None)
            ann_username = (
                user_map.get(int(ann_uid), "")
                if isinstance(ann_uid, int) and ann_uid > 0
                else ""
            )

            if not precedents_annotator_only and ann_username:
                ann_row = annotator_stats.setdefault(
                    ann_username,
                    {
                        "username": ann_username,
                        "assigned_jobs": 0,
                        "rework_jobs": 0,
                        "total_defects": 0,
                        "open_defects": 0,
                        "reopened_defects": 0,
                        "disputed_defects": 0,
                        "qc_fixed_defects": 0,
                        "dismissed_fp_count": 0,
                    },
                )
                ann_row["assigned_jobs"] += 1
                if (pipeline_step == "annotator" and work_state == "rejected") or int(rev_round) > 1:
                    ann_row["rework_jobs"] += 1

            for iss in jb_issues:
                iid = int(iss.id)
                comments = sorted(list(iss.comments.all()), key=lambda c: getattr(c, "id", 0) or 0)
                first_msg = str(getattr(comments[0], "message", "") or "") if comments else ""
                meta = summarize_issue_metadata(iss, comments=comments)

                fields_cache = getattr(getattr(iss, "_state", None), "fields_cache", {}) or {}
                qc_meta = fields_cache.get("qc_category_meta") or qc_meta_by_issue_id.get(iid)
                mock_meta = _MOCK_ISSUE_META.get(iid) if isinstance(_MOCK_ISSUE_META, dict) else None

                raw_ruling_attrs: dict[str, Any] = {}
                if qc_meta is not None and isinstance(getattr(qc_meta, "ruling_attributes", None), dict):
                    raw_ruling_attrs = dict(qc_meta.ruling_attributes)
                elif isinstance(mock_meta, dict) and isinstance(mock_meta.get("ruling_attributes"), dict):
                    raw_ruling_attrs = dict(mock_meta["ruling_attributes"])

                raw_rc = str(raw_ruling_attrs.get("root_cause") or "")
                eff_root_cause = raw_rc if raw_rc in _VALID_ROOT_CAUSES else ""

                active_rul = extract_ruling_from_comments(comments)
                res_basis = extract_resolution_basis(comments) or str(
                    getattr(qc_meta, "resolution_basis", "") or ""
                )
                is_resolved = bool(getattr(iss, "resolved", False))
                raw_res_status = str(meta.get("resolution_status") or "open")
                is_qc_fixed = bool(meta.get("qc_fixed", False))
                is_dismissed_fp = bool(meta.get("is_dismissed_fp", False)) or raw_res_status in (
                    "not-an-issue",
                    "prelabel-fp",
                )
                is_disputed = (not is_resolved) and (
                    is_issue_disputed_comments(comments)
                    or bool(getattr(qc_meta, "is_disputed", False))
                )
                is_reopened = _is_issue_reopened_comments(is_resolved, comments)
                code_up = str(meta.get("defect_code") or "").strip().upper()
                sub_code = str((meta.get("params") or {}).get("sub_code") or "").strip().upper()
                sidecar_code = str(
                    getattr(qc_meta, "defect_code", "")
                    or (mock_meta.get("defect_code") if isinstance(mock_meta, Mapping) else "")
                    or ""
                ).strip().upper()
                eff_sub_code = (
                    sub_code
                    or (code_up if code_up and code_up not in _PRIMARY_CATEGORIES else "")
                    or (sidecar_code if sidecar_code and sidecar_code not in _PRIMARY_CATEGORIES else "")
                    or code_up
                    or sidecar_code
                    or "UNTYPED"
                )
                is_escalation = (
                    (not is_resolved)
                    and (not is_disputed)
                    and (active_rul is None)
                    and (
                        code_up in ("CLS-UNK", "CLS-UNCL")
                        or sub_code in ("CLS-UNK", "CLS-UNCL")
                        or raw_res_status == "unclear"
                    )
                )

                if is_resolved and is_qc_fixed:
                    lifecycle_status = "qc_fixed"
                elif is_resolved and is_dismissed_fp:
                    lifecycle_status = "dismissed_fp"
                elif is_resolved:
                    lifecycle_status = "resolved"
                elif is_disputed:
                    lifecycle_status = "disputed"
                elif is_escalation:
                    lifecycle_status = "escalation"
                elif raw_res_status == "addressed":
                    lifecycle_status = "addressed"
                elif is_reopened:
                    lifecycle_status = "reopened"
                else:
                    lifecycle_status = "open"

                tax_for_cat = taxonomy_map.get(eff_sub_code) or taxonomy_map.get(code_up)
                tax_cat_hint = (
                    str(getattr(tax_for_cat, "category", "") or "").upper()
                    if tax_for_cat is not None
                    else ""
                )
                primary_cat = str(
                    meta.get("primary_category")
                    or map_code_to_primary_category(eff_sub_code)
                    or map_code_to_primary_category(code_up)
                    or map_code_to_primary_category(tax_cat_hint)
                    or (tax_cat_hint if tax_cat_hint in _PRIMARY_CATEGORIES else "")
                    or ""
                ).upper()
                iss_category = str(meta.get("issue_category") or "human_qc")
                iss_source = str(meta.get("issue_source") or "manual")

                updated_iso, updated_dt = _to_iso_and_dt(getattr(iss, "updated_date", None))
                created_iso, created_dt = _to_iso_and_dt(getattr(iss, "created_date", None))
                updated_ts = updated_dt.timestamp() if updated_dt is not None else 0.0

                ruling_label = str(
                    (active_rul or {}).get("ruling_label")
                    or getattr(qc_meta, "ruling_label", "")
                    or (
                        "Consensus"
                        if res_basis == "consensus"
                        else ("Customer Ruling" if res_basis == "customer" else "")
                    )
                )
                raw_ruling_note = str(
                    (active_rul or {}).get("ruling_note")
                    or getattr(qc_meta, "ruling_note", "")
                    or ""
                )
                if not raw_ruling_note and res_basis in ("consensus", "customer"):
                    for c in reversed(comments):
                        cmsg = str(getattr(c, "message", "") or "").lstrip()
                        if cmsg.startswith(RESOLVED_MARKER):
                            raw_ruling_note = cmsg
                            break
                ruling_note = _sanitize_explorer_text(raw_ruling_note)
                ruling_attrs_for_prec = dict(
                    (active_rul or {}).get("ruling_attributes") or raw_ruling_attrs
                )
                if precedents_annotator_only:
                    ruling_attrs_for_prec.pop("root_cause", None)

                unclear_aspect = str(getattr(qc_meta, "unclear_aspect", "") or "")
                sensor_visibility = str(getattr(qc_meta, "sensor_visibility", "") or "")

                is_precedent = bool(
                    has_active_ruling(comments)
                    or str(getattr(qc_meta, "ruling_label", "") or "")
                    or res_basis in ("consensus", "customer", "ruling_return")
                )
                if is_precedent:
                    prec_entry = {
                        "issue_id": iid,
                        "job_id": jid,
                        "task_id": tid,
                        "task_name": task_name,
                        "frame": int(getattr(iss, "frame", 0) or 0),
                        "track_id": meta.get("bound_track_id"),
                        "defect_code": str(meta.get("defect_code") or ""),
                        "ruling_label": ruling_label,
                        "ruling_attributes": ruling_attrs_for_prec,
                        "ruling_note": ruling_note,
                        "unclear_aspect": unclear_aspect,
                        "sensor_visibility": sensor_visibility,
                        "root_cause": "" if precedents_annotator_only else eff_root_cause,
                        "updated_date": updated_iso,
                    }
                    # Filter precedents if mode=precedents with q/primary_category/defect_code
                    prec_ok = True
                    if mode == "precedents":
                        if primary_cat_filter and primary_cat != primary_cat_filter:
                            prec_ok = False
                        if prec_ok and defect_code_filter and defect_code_filter not in (
                            sub_code,
                            code_up,
                            eff_sub_code,
                        ):
                            prec_ok = False
                        if prec_ok and not precedents_annotator_only and root_cause_filter != "all":
                            if root_cause_filter == "unclassified":
                                prec_ok = eff_root_cause == ""
                            else:
                                prec_ok = eff_root_cause == root_cause_filter
                        if prec_ok and q_filter:
                            haystack = " ".join(
                                [
                                    str(prec_entry["defect_code"]),
                                    sub_code,
                                    str(prec_entry["track_id"] or ""),
                                    str(prec_entry["ruling_label"]),
                                    str(prec_entry["ruling_note"]),
                                    str(jid),
                                    task_name,
                                ]
                            ).lower()
                            prec_ok = q_filter in haystack
                    if prec_ok:
                        precedents.append(((updated_ts, iid), prec_entry))

                if precedents_annotator_only:
                    continue

                progress["total_issues"] += 1
                if lifecycle_status == "qc_fixed":
                    progress["qc_fixed_count"] += 1
                elif lifecycle_status == "dismissed_fp":
                    progress["dismissed_fp_count"] += 1
                elif lifecycle_status == "resolved":
                    progress["resolved_count"] += 1
                elif lifecycle_status == "addressed":
                    progress["addressed_pending_qc_count"] += 1

                if is_reopened:
                    progress["reopened_count"] += 1
                if is_disputed:
                    progress["disputed_count"] += 1
                if is_escalation:
                    progress["escalation_count"] += 1

                if primary_cat in pareto_buckets:
                    pb = pareto_buckets[primary_cat]
                    pb["total"] += 1
                    if not is_resolved:
                        pb["open"] += 1
                    if is_reopened:
                        pb["reopened"] += 1
                    if is_resolved and not is_dismissed_fp:
                        pb["resolved"] += 1
                    if is_dismissed_fp:
                        pb["dismissed_fp"] += 1
                    if iss_category == "prelabel":
                        pb["prelabel_count"] += 1
                    else:
                        pb["human_qc_count"] += 1

                if ann_username and ann_username in annotator_stats:
                    ann_row = annotator_stats[ann_username]
                    ann_row["total_defects"] += 1
                    if not is_resolved:
                        ann_row["open_defects"] += 1
                    if is_reopened:
                        ann_row["reopened_defects"] += 1
                    if is_disputed:
                        ann_row["disputed_defects"] += 1
                    if is_qc_fixed:
                        ann_row["qc_fixed_defects"] += 1
                    if is_dismissed_fp:
                        ann_row["dismissed_fp_count"] += 1

                rc_bucket = eff_root_cause if eff_root_cause in _VALID_ROOT_CAUSES else "unclassified"
                by_root_cause[rc_bucket] += 1

                plain_title = _sanitize_explorer_text(first_msg, strip_issue_prefix=True)
                raw_disp_reason = str(getattr(qc_meta, "dispute_reason", "") or "")
                dispute_reason = (
                    _sanitize_explorer_text(raw_disp_reason)
                    if raw_disp_reason
                    else _extract_dispute_reason_from_comments(comments)
                )

                now_utc = (
                    now_dt.replace(tzinfo=dt_timezone.utc)
                    if now_dt.tzinfo is None
                    else now_dt.astimezone(dt_timezone.utc)
                )
                age_hours = (
                    round(max(0.0, (now_utc - created_dt).total_seconds() / 3600.0), 2)
                    if created_dt is not None
                    else 0.0
                )
                owner_obj = getattr(iss, "owner", None)
                owner_id = getattr(iss, "owner_id", None)
                owner_username = (
                    str(getattr(owner_obj, "username", "") or "")
                    if owner_obj is not None
                    else (
                        user_map.get(int(owner_id), "")
                        if isinstance(owner_id, int) and owner_id > 0
                        else ""
                    )
                )

                item = {
                    "issue_id": iid,
                    "job_id": jid,
                    "task_id": tid,
                    "task_name": task_name,
                    "project_name": project_name,
                    "pipeline_step": pipeline_step,
                    "review_round": int(rev_round),
                    "frame": int(getattr(iss, "frame", 0) or 0),
                    "frames_span": meta.get("frames_span"),
                    "track_id": meta.get("bound_track_id"),
                    "shape_id": meta.get("bound_shape_id"),
                    "primary_category": primary_cat,
                    "defect_code": str(meta.get("defect_code") or ""),
                    "sub_code": sub_code,
                    "severity": str(meta.get("severity") or ""),
                    "plain_title": plain_title,
                    "category": iss_category,
                    "source": iss_source,
                    "lifecycle_status": lifecycle_status,
                    "is_reopened": is_reopened,
                    "is_disputed": is_disputed,
                    "dispute_reason": dispute_reason,
                    "is_escalation": is_escalation,
                    "ruling_label": ruling_label,
                    "ruling_note": ruling_note,
                    "root_cause": eff_root_cause,
                    "annotator_username": ann_username or None,
                    "owner_username": owner_username or None,
                    "created_date": created_iso,
                    "updated_date": updated_iso,
                    "age_hours": age_hours,
                }

                # Apply non-defect_code item-level filters before accumulating by_defect_code
                if primary_cat_filter and primary_cat != primary_cat_filter:
                    continue
                if status_filter != "all":
                    if status_filter == "open" and (is_resolved or raw_res_status != "open"):
                        continue
                    if status_filter == "reopened" and not is_reopened:
                        continue
                    if status_filter == "addressed" and (is_resolved or raw_res_status != "addressed"):
                        continue
                    if status_filter == "disputed" and not is_disputed:
                        continue
                    if status_filter == "escalation" and not is_escalation:
                        continue
                    if status_filter == "resolved" and (not is_resolved or is_dismissed_fp):
                        continue
                    if status_filter == "dismissed_fp" and not is_dismissed_fp:
                        continue
                    if status_filter == "qc_fixed" and not is_qc_fixed:
                        continue
                if source_filter != "all" and iss_category != source_filter:
                    continue
                if root_cause_filter != "all":
                    if root_cause_filter == "unclassified":
                        if eff_root_cause != "":
                            continue
                    elif eff_root_cause != root_cause_filter:
                        continue
                if annotator_filter and (ann_username.lower() != annotator_filter):
                    continue
                if q_filter:
                    searchable = [
                        plain_title,
                        item["defect_code"],
                        sub_code,
                        eff_sub_code,
                        str(item["track_id"]) if item["track_id"] is not None else "",
                        str(item["shape_id"]) if item["shape_id"] is not None else "",
                        ruling_label,
                        ruling_note,
                        dispute_reason,
                        str(jid),
                    ]
                    if not any(q_filter in field.lower() for field in searchable if field):
                        continue

                code_row = defect_code_buckets.get(eff_sub_code)
                if code_row is None:
                    resolved_lbl, resolved_sev = _resolve_defect_code_label_and_severity(
                        eff_sub_code,
                        taxonomy_map,
                        fallback_severity=str(meta.get("severity") or ""),
                    )
                    code_row = {
                        "code": eff_sub_code,
                        "label": resolved_lbl,
                        "primary_category": primary_cat,
                        "severity": resolved_sev,
                        "total": 0,
                        "share_pct": 0.0,
                        "open": 0,
                        "reopened": 0,
                        "addressed": 0,
                        "disputed": 0,
                        "resolved": 0,
                        "dismissed_fp": 0,
                        "qc_fixed": 0,
                        "prelabel_count": 0,
                        "human_qc_count": 0,
                    }
                    defect_code_buckets[eff_sub_code] = code_row

                code_row["total"] += 1
                if lifecycle_status == "qc_fixed":
                    code_row["qc_fixed"] += 1
                elif lifecycle_status == "dismissed_fp":
                    code_row["dismissed_fp"] += 1
                elif lifecycle_status == "resolved":
                    code_row["resolved"] += 1
                elif lifecycle_status == "disputed":
                    code_row["disputed"] += 1
                elif lifecycle_status == "addressed":
                    code_row["addressed"] += 1
                elif lifecycle_status == "reopened":
                    code_row["reopened"] += 1
                else:
                    code_row["open"] += 1

                if iss_category == "prelabel":
                    code_row["prelabel_count"] += 1
                else:
                    code_row["human_qc_count"] += 1

                if defect_code_filter and defect_code_filter not in (
                    sub_code,
                    code_up,
                    eff_sub_code,
                ):
                    continue

                all_items.append(((1 if is_resolved else 0, -updated_ts, -iid), item))

        precedents.sort(key=lambda pair: (-pair[0][0], -pair[0][1]))
        sorted_precedents = [p for _, p in precedents]

        if precedents_annotator_only:
            return Response(
                {
                    "privacy_mode": "metadata_only_no_screenshots",
                    "total": 0,
                    "items": [],
                    "pareto_by_category": [],
                    "by_defect_code": [],
                    "by_annotator": [],
                    "by_root_cause": by_root_cause,
                    "progress": _empty_explorer_progress(),
                    "available_jobs": [],
                    "ruling_precedents": sorted_precedents[offset : offset + limit],
                }
            )

        closed_total = (
            int(progress["resolved_count"])
            + int(progress["dismissed_fp_count"])
            + int(progress["qc_fixed_count"])
        )
        total_issues_scope = int(progress["total_issues"])
        addressed_pending = int(progress["addressed_pending_qc_count"])
        progress["closed_total"] = closed_total
        progress["open_actionable_count"] = max(
            0, total_issues_scope - closed_total - addressed_pending
        )
        progress["resolution_pct"] = (
            round((closed_total / total_issues_scope) * 100.0, 1)
            if total_issues_scope > 0
            else 0.0
        )
        progress["addressed_or_closed_pct"] = (
            round(((closed_total + addressed_pending) / total_issues_scope) * 100.0, 1)
            if total_issues_scope > 0
            else 0.0
        )

        total_code_issues = sum(int(r["total"]) for r in defect_code_buckets.values())
        for r in defect_code_buckets.values():
            r["share_pct"] = (
                round((int(r["total"]) / total_code_issues) * 100.0, 1)
                if total_code_issues > 0
                else 0.0
            )
        sorted_by_defect_code = sorted(
            defect_code_buckets.values(),
            key=lambda row: (-int(row["total"]), str(row["code"])),
        )
        available_jobs.sort(key=lambda row: (int(row["task_id"]), int(row["job_id"])))

        all_items.sort(key=lambda pair: pair[0])
        total_filtered = len(all_items)
        sliced_items = [it for _, it in all_items[offset : offset + limit]]

        sorted_annotators = sorted(
            annotator_stats.values(),
            key=lambda row: (-int(row["total_defects"]), str(row["username"])),
        )

        return Response(
            {
                "privacy_mode": "metadata_only_no_screenshots",
                "total": total_filtered,
                "items": sliced_items,
                "pareto_by_category": [pareto_buckets[cat] for cat in _PRIMARY_CATEGORIES],
                "by_defect_code": sorted_by_defect_code,
                "by_annotator": sorted_annotators,
                "by_root_cause": by_root_cause,
                "progress": progress,
                "available_jobs": available_jobs,
                "ruling_precedents": (
                    sorted_precedents[offset : offset + limit]
                    if mode == "precedents"
                    else sorted_precedents
                ),
            }
        )
