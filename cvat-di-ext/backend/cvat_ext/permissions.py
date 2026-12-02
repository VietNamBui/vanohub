# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING, Any, cast

from django.conf import settings

from cvat_ext.issue_gate import (
    can_creator_delete_fresh_escalation_pin,
    check_job_can_be_accepted,
    check_resource_can_be_exported,
    check_minor_defect_requires_annotator_fix,
    check_user_can_change_issue_resolution,
    check_user_can_create_issue,
    check_user_can_delete_comment,
    check_user_can_edit_comment,
    check_user_can_mutate_annotations,
    check_user_can_post_comment,
    check_user_can_submit_job,
    check_user_has_job_role,
    get_configured_taxonomy,
    is_job_acceptance,
    is_job_submission,
    normalize_new_issue_message,
    REOPEN_ACTOR_ATTR,
    validate_2d_issue_position,
    validate_3d_issue_position,
    validate_3d_issue_track_rebind,
)
from cvat_ext.snapshots import JOB_STAGE_ACTOR_ATTR, ensure_s0_before_write

if TYPE_CHECKING:
    models: Any
    PolicyEnforcer: Any

    class BasePermission:
        def has_permission(self, request: Any, view: Any) -> bool: ...
        def has_object_permission(self, request: Any, view: Any, obj: Any) -> bool: ...

else:
    from rest_framework.permissions import BasePermission

    from cvat.apps.engine import models
    from cvat.apps.iam.permissions import PolicyEnforcer


@lru_cache(maxsize=1)
def _engine_viewsets() -> tuple[type[Any], ...]:
    from cvat.apps.engine.views import (
        CommentViewSet,
        IssueViewSet,
        JobViewSet,
        ProjectViewSet,
        TaskViewSet,
    )

    return (
        cast(type[Any], IssueViewSet),
        cast(type[Any], CommentViewSet),
        cast(type[Any], JobViewSet),
        cast(type[Any], TaskViewSet),
        cast(type[Any], ProjectViewSet),
    )


def _parse_positive_int(raw: Any) -> int | None:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    s = str(raw).strip()
    if not s:
        return None
    try:
        val = int(s)
    except ValueError:
        return None
    return val if val > 0 else None


def _coerce_drf_bool(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int):
        if raw == 1:
            return True
        if raw == 0:
            return False
        return None
    if isinstance(raw, str):
        s = raw.strip().lower()
        if s in ("true", "1", "yes", "on", "t"):
            return True
        if s in ("false", "0", "no", "off", "f"):
            return False
    return None


def _extract_raw_position(data: Any) -> list[Any] | None:
    raw_pos: Any = None
    getlist_fn = getattr(data, "getlist", None)
    if callable(getlist_fn):
        listed = list(getlist_fn("position"))
        if listed:
            raw_pos = listed
    if raw_pos is None and hasattr(data, "get"):
        raw_pos = data.get("position")
    if isinstance(raw_pos, str):
        stripped = raw_pos.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            try:
                import json

                loaded = json.loads(stripped)
                if isinstance(loaded, list):
                    raw_pos = loaded
            except ValueError:
                pass
    return list(raw_pos) if isinstance(raw_pos, (list, tuple)) else None


def _try_parse_floats(values: list[Any]) -> list[float] | None:
    out: list[float] = []
    for x in values:
        if isinstance(x, bool):
            return None
        try:
            out.append(float(x))
        except (TypeError, ValueError):
            return None
    return out


def _is_3d_job_for_gate(obj: Any) -> bool:
    if not getattr(settings, "ISSUE_GATE_ENABLED", False):
        return False
    try:
        state = getattr(obj, "_state", None)
        if state is None:
            seg_plain = getattr(obj, "segment", None)
            task_plain = getattr(seg_plain, "task", None) if seg_plain is not None else None
            if task_plain is not None:
                return str(getattr(task_plain, "dimension", "") or "") == "3d"
        fields_cache = getattr(state, "fields_cache", {}) or {}
        seg = fields_cache.get("segment")
        if seg is not None:
            seg_cache = getattr(getattr(seg, "_state", None), "fields_cache", {}) or {}
            task = seg_cache.get("task")
            if task is not None:
                return str(getattr(task, "dimension", "") or "") == "3d"
        raw_id = getattr(obj, "id", None)
        if isinstance(raw_id, int) and not isinstance(raw_id, bool) and raw_id > 0:
            dim = (
                models.Task.objects.filter(segment__job__id=int(raw_id))
                .values_list("dimension", flat=True)
                .first()
            )
            return str(dim or "") == "3d"
    except Exception:
        return False
    return False


def _resolve_issue_job_safely(issue_obj: Any) -> Any:
    if issue_obj is None:
        return None
    state = getattr(issue_obj, "_state", None)
    if state is not None:
        fields_cache = getattr(state, "fields_cache", None)
        if isinstance(fields_cache, dict) and "job" in fields_cache:
            return fields_cache.get("job")
        raw_job_id = getattr(issue_obj, "job_id", None)
        if isinstance(raw_job_id, int) and not isinstance(raw_job_id, bool) and raw_job_id > 0:
            try:
                return (
                    models.Job.objects.select_related("segment__task__project")
                    .filter(id=int(raw_job_id))
                    .first()
                )
            except Exception:
                return None
        return None
    return getattr(issue_obj, "job", None)


def _resolve_comment_job_safely(comment_obj: Any) -> Any:
    if comment_obj is None:
        return None
    state = getattr(comment_obj, "_state", None)
    if state is not None:
        fields_cache = getattr(state, "fields_cache", None)
        if isinstance(fields_cache, dict) and "issue" in fields_cache:
            return _resolve_issue_job_safely(fields_cache.get("issue"))
        raw_issue_id = getattr(comment_obj, "issue_id", None)
        if isinstance(raw_issue_id, int) and not isinstance(raw_issue_id, bool) and raw_issue_id > 0:
            try:
                issue = (
                    models.Issue.objects.select_related("job__segment__task__project")
                    .filter(id=int(raw_issue_id))
                    .first()
                )
                return _resolve_issue_job_safely(issue)
            except Exception:
                return None
        return None
    issue_attr = getattr(comment_obj, "issue", None)
    if issue_attr is not None:
        return _resolve_issue_job_safely(issue_attr)
    return getattr(comment_obj, "job", None)


class IssueGateEnforcer(BasePermission):
    """
    DRF permission class injected via REST_FRAMEWORK['DEFAULT_PERMISSION_CLASSES'] after
    IsAuthenticated and PolicyEnforcer. Enforces 3D QC defect gating, role-based issue/comment
    guards (including comment edits and deletes), and 3D position/taxonomy validation using
    concrete `isinstance` checks against startup-verified upstream ViewSets (never mutating
    `request.data`). Its only side effects are the write-once S0 snapshot and tagging an issue
    being reopened with the acting user (in memory, for the [REOPENED] signal).
    """

    def has_permission(self, request: Any, view: Any) -> bool:
        if bool(PolicyEnforcer.is_metadata_request(request, view)):
            return True

        vsets = _engine_viewsets()
        issue_viewset_cls, comment_viewset_cls, job_viewset_cls = vsets[0], vsets[1], vsets[2]
        task_viewset_cls = vsets[3] if len(vsets) > 3 else ()
        action: Any = getattr(view, "action", None)

        # Enforce 5-role annotation mutation rules before S0 snapshot capture or DB write.
        if (
            isinstance(view, job_viewset_cls)
            and action == "annotations"
            and str(getattr(request, "method", "")).upper() in ("PUT", "PATCH", "POST", "DELETE")
        ):
            job_pk = _parse_positive_int(getattr(view, "kwargs", {}).get("pk"))
            if job_pk is not None:
                if getattr(settings, "ISSUE_GATE_ENABLED", False):
                    job_for_mut: Any = (
                        models.Job.objects.select_related("segment__task__project")
                        .filter(id=job_pk)
                        .first()
                    )
                    if job_for_mut is not None:
                        check_user_can_mutate_annotations(request, job_for_mut)
                ensure_s0_before_write(job_pk, getattr(request, "user", None))

        if (
            isinstance(view, task_viewset_cls)
            and action == "annotations"
            and str(getattr(request, "method", "")).upper() in ("PUT", "PATCH", "POST", "DELETE")
        ):
            task_pk = _parse_positive_int(getattr(view, "kwargs", {}).get("pk"))
            if task_pk is not None:
                task_jobs = list(
                    models.Job.objects.select_related("segment__task__project").filter(
                        segment__task_id=task_pk
                    )
                )
                for task_job in task_jobs:
                    if getattr(settings, "ISSUE_GATE_ENABLED", False) and _is_3d_job_for_gate(task_job):
                        check_user_can_mutate_annotations(request, task_job)
                    ensure_s0_before_write(int(task_job.id), getattr(request, "user", None))

        if (
            isinstance(view, issue_viewset_cls)
            and action == "list"
            and getattr(settings, "ISSUE_GATE_ENABLED", False)
        ):
            qparams: Any = getattr(request, "query_params", None)
            list_jid = _parse_positive_int(
                (qparams.get("job_id") or qparams.get("job"))
                if qparams is not None and hasattr(qparams, "get")
                else None
            )
            if list_jid is not None:
                job_for_list: Any = (
                    models.Job.objects.select_related("segment__task__project")
                    .filter(id=list_jid)
                    .first()
                )
                if job_for_list is not None:
                    check_user_has_job_role(request, job_for_list)
            list_tid = _parse_positive_int(
                qparams.get("task_id") if qparams is not None and hasattr(qparams, "get") else None
            )
            if list_tid is not None and list_jid is None:
                for tj in models.Job.objects.select_related("segment__task__project").filter(
                    segment__task_id=list_tid
                )[:1]:
                    if _is_3d_job_for_gate(tj):
                        check_user_has_job_role(request, tj)

        raw_data: Any = getattr(request, "data", None)
        if not hasattr(raw_data, "get"):
            return True
        data = cast(dict[str, Any], raw_data)

        if isinstance(view, issue_viewset_cls) and action == "create":
            job_id_parsed = _parse_positive_int(data.get("job"))
            if job_id_parsed is None:
                return True
            job: Any = (
                models.Job.objects.select_related("segment__task__project", "assignee")
                .filter(id=job_id_parsed)
                .first()
            )
            if job is None:
                return True

            check_user_has_job_role(request, job)
            check_user_can_create_issue(request, job, message=str(data.get("message") or ""))

            raw_resolved_create = _coerce_drf_bool(data.get("resolved")) if "resolved" in data else None
            if raw_resolved_create is True:
                from types import SimpleNamespace

                tmp_iss = SimpleNamespace(
                    id=None,
                    job=job,
                    owner_id=getattr(getattr(request, "user", None), "id", None),
                    resolved=False,
                    comments=[SimpleNamespace(id=1, message=str(data.get("message") or ""))],
                )
                check_user_can_change_issue_resolution(request, tmp_iss)
                check_minor_defect_requires_annotator_fix(tmp_iss, "resolve")

            raw_pos = _extract_raw_position(data)
            if "position" in data and raw_pos is not None:
                pos_floats = _try_parse_floats(raw_pos)
                if pos_floats is None:
                    if _is_3d_job_for_gate(job):
                        from rest_framework.exceptions import ValidationError

                        raise ValidationError("3D issue position must be numeric floats")
                    if getattr(settings, "ISSUE_GATE_ENABLED", False):
                        from rest_framework.exceptions import ValidationError

                        raise ValidationError("2D issue position must be numeric floats")
                else:
                    if _is_3d_job_for_gate(job):
                        validate_3d_issue_position(pos_floats, job, check_object_exists=True)
                    elif getattr(settings, "ISSUE_GATE_ENABLED", False):
                        validate_2d_issue_position(pos_floats, job)
            elif "position" in data and _is_3d_job_for_gate(job):
                from rest_framework.exceptions import ValidationError

                raise ValidationError("3D issue position must be a list of floats")
            elif "position" in data and getattr(settings, "ISSUE_GATE_ENABLED", False):
                from rest_framework.exceptions import ValidationError

                raise ValidationError("2D issue position must be a list of floats")

            # Validate error code/prefix up front (actual normalization happens in Comment pre_save)
            raw_msg: Any = data.get("message")
            if isinstance(raw_msg, str) and raw_msg.strip():
                job_id_val: Any = getattr(job, "id", None)
                if taxonomy := get_configured_taxonomy(
                    job_id=int(job_id_val) if isinstance(job_id_val, int) else None
                ):
                    normalize_new_issue_message(raw_msg, taxonomy)

        elif isinstance(view, comment_viewset_cls) and action == "create":
            issue_id_parsed = _parse_positive_int(data.get("issue"))
            raw_msg = data.get("message")
            if issue_id_parsed is not None:
                issue: Any = (
                    models.Issue.objects.select_related("job__segment__task__project")
                    .filter(id=issue_id_parsed)
                    .first()
                )
                if issue is not None:
                    if getattr(settings, "ISSUE_GATE_ENABLED", False):
                        issue_job = _resolve_issue_job_safely(issue)
                        if issue_job is not None:
                            check_user_has_job_role(request, issue_job)
                    if isinstance(raw_msg, str):
                        check_user_can_post_comment(request, issue, raw_msg)

        return True

    def has_object_permission(self, request: Any, view: Any, obj: Any) -> bool:
        if bool(PolicyEnforcer.is_metadata_request(request, view)):
            return True

        action: Any = getattr(view, "action", None)
        vsets = _engine_viewsets()
        issue_viewset_cls, comment_viewset_cls, job_viewset_cls = vsets[0], vsets[1], vsets[2]
        task_viewset_cls = vsets[3] if len(vsets) > 3 else ()
        project_viewset_cls = vsets[4] if len(vsets) > 4 else ()

        if isinstance(view, job_viewset_cls) and isinstance(obj, models.Job):
            if (
                action
                in (
                    "retrieve",
                    "annotations",
                    "data",
                    "metadata",
                    "update",
                    "partial_update",
                    "initiate_dataset_export",
                    "download_dataset",
                    "initiate_backup_export",
                    "dataset_export",
                    "export_backup",
                )
                and _is_3d_job_for_gate(obj)
            ):
                check_user_has_job_role(request, obj)
        elif (
            isinstance(view, issue_viewset_cls)
            and isinstance(obj, models.Issue)
            and action in ("retrieve", "update", "partial_update", "destroy")
            and getattr(settings, "ISSUE_GATE_ENABLED", False)
        ):
            issue_job = _resolve_issue_job_safely(obj)
            if issue_job is not None:
                check_user_has_job_role(request, issue_job)
        elif (
            isinstance(view, comment_viewset_cls)
            and isinstance(obj, models.Comment)
            and action in ("retrieve", "update", "partial_update", "destroy")
            and getattr(settings, "ISSUE_GATE_ENABLED", False)
        ):
            comment_job = _resolve_comment_job_safely(obj)
            if comment_job is not None:
                check_user_has_job_role(request, comment_job)

        if action in (
            "initiate_dataset_export",
            "download_dataset",
            "initiate_backup_export",
            "dataset_export",
            "export_backup",
        ):
            if isinstance(view, (job_viewset_cls, task_viewset_cls, project_viewset_cls)):
                check_resource_can_be_exported(request, obj)
            return True

        if action == "destroy":
            if isinstance(view, issue_viewset_cls) and isinstance(obj, models.Issue):
                if not can_creator_delete_fresh_escalation_pin(request, obj):
                    check_user_can_change_issue_resolution(request, obj)
            elif isinstance(view, comment_viewset_cls) and isinstance(obj, models.Comment):
                check_user_can_delete_comment(request, obj)
            return True

        if action not in ("update", "partial_update"):
            return True

        raw_data: Any = getattr(request, "data", None)
        if not hasattr(raw_data, "get"):
            return True
        data = cast(dict[str, Any], raw_data)

        if isinstance(view, job_viewset_cls) and isinstance(obj, models.Job):
            old_stage = str(getattr(obj, "stage", ""))
            old_state = str(getattr(obj, "state", ""))
            new_stage = str(data.get("stage", old_stage))
            default_state = str(models.StateChoice.NEW) if new_stage != old_stage else old_state
            new_state = str(data.get("state", default_state))
            if _is_3d_job_for_gate(obj) and (
                new_stage != old_stage
                or (new_state == str(models.StateChoice.COMPLETED) and old_state != str(models.StateChoice.COMPLETED))
            ):
                from rest_framework.exceptions import ValidationError

                raise ValidationError(
                    "Direct stage transitions or job completion on 3D QC jobs are disabled; "
                    "use the QC pipeline stage transition controls instead."
                )
            if is_job_acceptance(
                old_stage=old_stage,
                old_state=old_state,
                new_stage=new_stage,
                new_state=new_state,
            ):
                is_final = new_stage == str(models.StageChoice.ACCEPTANCE) and new_state == str(
                    models.StateChoice.COMPLETED
                )
                check_job_can_be_accepted(obj, request=request, final_acceptance=is_final)
                setattr(obj, JOB_STAGE_ACTOR_ATTR, getattr(request, "user", None))
            elif is_job_submission(
                old_stage=old_stage,
                old_state=old_state,
                new_stage=new_stage,
                new_state=new_state,
            ):
                check_user_can_submit_job(request, obj)
                setattr(obj, JOB_STAGE_ACTOR_ATTR, getattr(request, "user", None))

        elif isinstance(view, issue_viewset_cls) and isinstance(obj, models.Issue):
            if "resolved" in data:
                coerced_resolved = _coerce_drf_bool(data.get("resolved"))
                if coerced_resolved is not None and coerced_resolved != bool(getattr(obj, "resolved", False)):
                    check_user_can_change_issue_resolution(request, obj)
                    if coerced_resolved:
                        check_minor_defect_requires_annotator_fix(obj, "resolve")
                    setattr(obj, REOPEN_ACTOR_ATTR, getattr(request, "user", None))
            if "position" in data:
                raw_pos = _extract_raw_position(data)
                if raw_pos is not None and raw_pos:
                    pos_floats = _try_parse_floats(raw_pos)
                    issue_job = getattr(obj, "job", None)
                    if pos_floats is None:
                        if _is_3d_job_for_gate(issue_job):
                            from rest_framework.exceptions import ValidationError

                            raise ValidationError("3D issue position must be numeric floats")
                        if getattr(settings, "ISSUE_GATE_ENABLED", False):
                            from rest_framework.exceptions import ValidationError

                            raise ValidationError("2D issue position must be numeric floats")
                    else:
                        check_user_can_post_comment(request, obj)
                        if _is_3d_job_for_gate(issue_job):
                            old_pos = [float(x) for x in cast(list[Any], getattr(obj, "position", []))]
                            validate_3d_issue_track_rebind(old_pos, pos_floats, issue_job)
                        elif getattr(settings, "ISSUE_GATE_ENABLED", False):
                            validate_2d_issue_position(pos_floats, issue_job)

        elif isinstance(view, comment_viewset_cls) and isinstance(obj, models.Comment):
            raw_msg: Any = data.get("message")
            if "message" in data and isinstance(raw_msg, str):
                check_user_can_edit_comment(request, obj, raw_msg)

        return True
