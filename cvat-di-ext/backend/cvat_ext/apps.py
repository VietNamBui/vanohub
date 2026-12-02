# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    post_save: Any
    pre_save: Any

    class ImproperlyConfigured(Exception): ...

    class AppConfig:
        name: str
        verbose_name: str
        def ready(self) -> None: ...

else:
    from django.apps import AppConfig
    from django.core.exceptions import ImproperlyConfigured
    from django.db.models.signals import post_save, pre_save


L2_QC_STAGE = "l2_qc"


def _extend_stage_choice_enum(stage_choice_cls: Any) -> None:
    """Idempotently registers `L2_QC = 'l2_qc'` on CVAT's `StageChoice(str, Enum)`."""
    if stage_choice_cls is None:
        return
    member_map = getattr(stage_choice_cls, "_member_map_", None)
    if isinstance(member_map, dict):
        if "L2_QC" in member_map:
            return
        member: Any = str.__new__(stage_choice_cls, L2_QC_STAGE)
        member._name_ = "L2_QC"
        member._value_ = L2_QC_STAGE
        member.__objclass__ = stage_choice_cls
        member_names = getattr(stage_choice_cls, "_member_names_", None)
        member._sort_order_ = len(member_names) if isinstance(member_names, list) else 2
        member_map["L2_QC"] = member
        if isinstance(member_names, list) and "L2_QC" not in member_names:
            idx = (
                member_names.index("ACCEPTANCE")
                if "ACCEPTANCE" in member_names
                else len(member_names)
            )
            member_names.insert(idx, "L2_QC")
        v2m = getattr(stage_choice_cls, "_value2member_map_", None)
        if isinstance(v2m, dict):
            v2m[L2_QC_STAGE] = member
        type.__setattr__(stage_choice_cls, "L2_QC", member)
    elif not hasattr(stage_choice_cls, "L2_QC"):
        setattr(stage_choice_cls, "L2_QC", L2_QC_STAGE)


def ensure_l2_qc_stage_installed(engine_models: Any | None = None) -> Any:
    """Extends upstream `StageChoice`, `Job.stage` choices, and `TaskQuerySet.with_job_summary`
    at Django startup so `l2_qc` works end-to-end without editing `cvat-base` or adding `engine` migrations.
    """
    if engine_models is None:
        from cvat.apps.engine import models as engine_models

    stage_choice_cls = getattr(engine_models, "StageChoice", None)
    _extend_stage_choice_enum(stage_choice_cls)

    job_cls = getattr(engine_models, "Job", None)
    job_meta = getattr(job_cls, "_meta", None)
    if job_meta is not None and callable(getattr(job_meta, "get_field", None)):
        try:
            stage_field = job_meta.get_field("stage")
            choices_fn = getattr(stage_choice_cls, "choices", None)
            if callable(choices_fn):
                stage_field.choices = list(choices_fn())
        except Exception:
            pass

    task_qs_cls = getattr(engine_models, "TaskQuerySet", None)
    orig_summary = getattr(task_qs_cls, "with_job_summary", None)
    if (
        task_qs_cls is not None
        and callable(orig_summary)
        and not bool(getattr(orig_summary, "_cvat_ext_l2_qc_patched", False))
    ):
        def _with_job_summary_including_l2_qc(self: Any) -> Any:
            from django.db import models as dj_models

            fields = self.JobSummaryFields
            state_completed = getattr(
                getattr(engine_models, "StateChoice", None), "COMPLETED", "completed"
            )
            stage_acceptance = getattr(stage_choice_cls, "ACCEPTANCE", "acceptance")
            stage_validation = getattr(stage_choice_cls, "VALIDATION", "validation")
            return self.annotate(
                **{
                    fields.total_jobs_count.value: dj_models.Count("segment__job", distinct=True),
                    fields.completed_jobs_count.value: dj_models.Count(
                        "segment__job",
                        filter=dj_models.Q(segment__job__state=str(state_completed))
                        & dj_models.Q(segment__job__stage=str(stage_acceptance)),
                        distinct=True,
                    ),
                    fields.validation_jobs_count.value: dj_models.Count(
                        "segment__job",
                        filter=dj_models.Q(
                            segment__job__stage__in=(str(stage_validation), L2_QC_STAGE)
                        ),
                        distinct=True,
                    ),
                }
            )

        setattr(_with_job_summary_including_l2_qc, "_cvat_ext_l2_qc_patched", True)
        task_qs_cls.with_job_summary = _with_job_summary_including_l2_qc

    return stage_choice_cls


def verify_upstream_contracts() -> None:
    """Fails fast at Django startup if upstream CVAT renames or removes hooked ViewSets/Serializers."""
    from rest_framework.views import APIView  # type: ignore[import-not-found]

    api_view_cls = cast(type[Any], APIView)

    try:
        from cvat.apps.engine import serializers as engine_serializers
        from cvat.apps.engine import views as engine_views
        from cvat.apps.events import views as events_views
    except ImportError as exc:
        raise ImproperlyConfigured(
            f"cvat_ext: failed to import upstream CVAT views/serializers: {exc}"
        ) from exc

    expected_viewsets: list[tuple[Any, str, tuple[str, ...]]] = [
        (engine_views, "IssueViewSet", ("create", "list", "retrieve", "partial_update", "destroy")),
        (engine_views, "CommentViewSet", ("create", "partial_update")),
        (
            engine_views,
            "JobViewSet",
            (
                "partial_update",
                "annotations",
                "initiate_dataset_export",
                "download_dataset",
            ),
        ),
        (
            engine_views,
            "TaskViewSet",
            ("initiate_dataset_export", "download_dataset", "initiate_backup_export"),
        ),
        (
            engine_views,
            "ProjectViewSet",
            ("initiate_dataset_export", "download_dataset", "initiate_backup_export"),
        ),
        (events_views, "EventsViewSet", ("create",)),
    ]
    for module, cls_name, required_methods in expected_viewsets:
        cls: Any = getattr(module, cls_name, None)
        if not isinstance(cls, type) or not issubclass(cls, api_view_cls):
            raise ImproperlyConfigured(
                f"cvat_ext: upstream {module.__name__}.{cls_name} is missing or no longer an APIView"
            )
        for method_name in required_methods:
            if not callable(getattr(cls, method_name, None)):
                raise ImproperlyConfigured(
                    f"cvat_ext: upstream {cls_name}.{method_name} is missing; QC gate cannot safely attach"
                )

    for ser_name in ("CommentReadSerializer", "IssueReadSerializer", "IssueWriteSerializer"):
        if getattr(engine_serializers, ser_name, None) is None:
            raise ImproperlyConfigured(f"cvat_ext: upstream serializer {ser_name} is missing")

    issue_write_ser: Any = getattr(engine_serializers, "IssueWriteSerializer")
    meta_cls: Any = getattr(issue_write_ser, "Meta", None)
    write_fields = {str(f) for f in cast(tuple[Any, ...], getattr(meta_cls, "fields", ()))}
    required_issue_fields = {"frame", "position", "job", "assignee", "message", "resolved"}
    missing_fields = required_issue_fields - write_fields
    if missing_fields:
        raise ImproperlyConfigured(
            f"cvat_ext: IssueWriteSerializer.Meta.fields missing expected fields: {sorted(missing_fields)}"
        )


def _default_new_issue_assignee(sender: Any, instance: Any, **kwargs: Any) -> None:
    del sender, kwargs
    from cvat.apps.engine import models

    state_obj: Any = getattr(instance, "_state", None)
    if (
        not bool(getattr(state_obj, "adding", False))
        or getattr(instance, "assignee_id", None) is not None
        or not getattr(instance, "job_id", None)
    ):
        return
    job: Any = (
        models.Job.objects.filter(id=int(getattr(instance, "job_id")))
        .only("stage", "assignee_id")
        .first()
    )
    if (
        job is not None
        and getattr(job, "stage", None) == models.StageChoice.ANNOTATION
        and getattr(job, "assignee_id", None) is not None
        and getattr(job, "assignee_id", None) != getattr(instance, "owner_id", None)
    ):
        instance.assignee_id = getattr(job, "assignee_id")


def _normalize_first_issue_comment(sender: Any, instance: Any, **kwargs: Any) -> None:
    del sender, kwargs
    from cvat.apps.engine import models
    from cvat_ext.issue_gate import get_configured_taxonomy, normalize_new_issue_message

    state_obj: Any = getattr(instance, "_state", None)
    issue_id: Any = getattr(instance, "issue_id", None)
    raw_msg: Any = getattr(instance, "message", None)
    if not bool(getattr(state_obj, "adding", False)) or not issue_id:
        return
    if not isinstance(raw_msg, str) or not raw_msg.strip():
        return
    if bool(models.Comment.objects.filter(issue_id=int(issue_id)).exists()):
        return
    issue_obj: Any = (
        models.Issue.objects.filter(id=int(issue_id)).only("job_id").first()
    )
    job_id_val: Any = getattr(issue_obj, "job_id", None)
    if taxonomy := get_configured_taxonomy(
        job_id=int(job_id_val) if isinstance(job_id_val, int) else None
    ):
        instance.message = normalize_new_issue_message(raw_msg, taxonomy)


def _sync_open_issues_assignee(sender: Any, instance: Any, **kwargs: Any) -> None:
    del sender, kwargs
    from cvat.apps.engine import models
    from cvat_ext.job_roster import remember_stage_assignee, sync_job_work_state_from_job

    remember_stage_assignee(instance)
    sync_job_work_state_from_job(instance)

    assignee_id: Any = getattr(instance, "assignee_id", None)
    if getattr(instance, "stage", None) == models.StageChoice.ANNOTATION and assignee_id is not None:
        issues_rel: Any = getattr(instance, "issues", None)
        if issues_rel is not None:
            issues_rel.filter(resolved=False).exclude(assignee_id=assignee_id).update(
                assignee_id=assignee_id
            )


def _record_first_issue_comment_category(sender: Any, instance: Any, created: bool = False, **kwargs: Any) -> None:
    del sender, kwargs
    if not created:
        return
    issue_id: Any = getattr(instance, "issue_id", None)
    raw_msg: Any = getattr(instance, "message", None)
    if not isinstance(issue_id, int) or isinstance(issue_id, bool) or not isinstance(raw_msg, str):
        return
    try:
        from cvat.apps.engine import models
        from cvat_ext.issue_category import ensure_issue_category_meta

        first_id = (
            models.Comment.objects.filter(issue_id=int(issue_id))
            .order_by("id")
            .values_list("id", flat=True)
            .first()
        )
        if first_id == getattr(instance, "id", None):
            ensure_issue_category_meta(int(issue_id), first_message=raw_msg)
    except Exception:
        pass


_WAS_RESOLVED_ATTR = "_cvat_ext_was_resolved"
_OLD_JOB_STAGE_STATE_ATTR = "_cvat_ext_old_stage_state"


def _remember_job_stage_state(sender: Any, instance: Any, **kwargs: Any) -> None:
    """Records (old_stage, old_state) before an existing Job row is saved."""
    del sender, kwargs
    from cvat.apps.engine import models

    state_obj: Any = getattr(instance, "_state", None)
    if bool(getattr(state_obj, "adding", False)) or getattr(instance, "pk", None) is None:
        setattr(instance, _OLD_JOB_STAGE_STATE_ATTR, None)
        return
    prev = (
        models.Job.objects.filter(pk=instance.pk)
        .values_list("stage", "state")
        .first()
    )
    setattr(
        instance,
        _OLD_JOB_STAGE_STATE_ATTR,
        (str(prev[0]), str(prev[1])) if prev is not None else None,
    )


def _extract_cached_job_ids(instance: Any) -> tuple[int | None, int | None]:
    """Extracts (task_id, project_id) from already-loaded fields without triggering lazy ORM queries."""
    task_id: int | None = None
    project_id: int | None = None
    try:
        if hasattr(instance, "_meta"):
            fields_cache = getattr(getattr(instance, "_state", None), "fields_cache", {}) or {}
            seg = fields_cache.get("segment")
        else:
            seg = getattr(instance, "segment", None)
        if seg is not None:
            raw_tid = getattr(seg, "task_id", None)
            if not isinstance(raw_tid, int) or isinstance(raw_tid, bool):
                t_cand = (
                    (getattr(getattr(seg, "_state", None), "fields_cache", {}) or {}).get("task")
                    if hasattr(seg, "_meta")
                    else getattr(seg, "task", None)
                )
                raw_tid = getattr(t_cand, "id", None) if t_cand is not None else None
            if isinstance(raw_tid, int) and not isinstance(raw_tid, bool):
                task_id = int(raw_tid)
            t_obj = (
                (getattr(getattr(seg, "_state", None), "fields_cache", {}) or {}).get("task")
                if hasattr(seg, "_meta")
                else getattr(seg, "task", None)
            )
            if t_obj is not None:
                raw_pid = getattr(t_obj, "project_id", None)
                if isinstance(raw_pid, int) and not isinstance(raw_pid, bool):
                    project_id = int(raw_pid)
    except Exception:
        pass
    return task_id, project_id


def _resolve_signal_actor_role(
    actor: Any,
    instance: Any,
    *,
    old_stage: str,
    default_role: str | None,
) -> str | None:
    """Resolves the 5-role RBAC label for `actor` during a Job post_save signal without failing when offline/mocked."""
    raw_uid = getattr(actor, "id", None)
    if actor is None or not isinstance(raw_uid, int) or isinstance(raw_uid, bool):
        return default_role
    try:
        from types import SimpleNamespace
        from cvat_ext import issue_gate

        resolve_fn = getattr(issue_gate, "resolve_user_qc_role", None)
        if not callable(resolve_fn):
            return default_role

        privilege = "user"
        if bool(getattr(actor, "is_superuser", False)):
            privilege = "admin"
        else:
            groups_rel = getattr(actor, "groups", None)
            if groups_rel is not None and hasattr(groups_rel, "values_list"):
                group_names = {str(g) for g in groups_rel.values_list("name", flat=True)}
                for cand in ("admin", "user", "worker"):
                    if cand in group_names:
                        privilege = cand
                        break

        job_obj = instance
        if not hasattr(instance, "_meta") and not hasattr(instance, "segment"):
            return default_role
        if hasattr(instance, "_meta"):
            fields_cache = getattr(getattr(instance, "_state", None), "fields_cache", {}) or {}
            if "segment" not in fields_cache:
                from cvat.apps.engine import models as engine_models

                loaded = (
                    engine_models.Job.objects.select_related("segment__task__project")
                    .filter(id=int(getattr(instance, "id")))
                    .first()
                )
                if loaded is not None and hasattr(loaded, "segment"):
                    job_obj = loaded

        job_proxy = SimpleNamespace(
            id=getattr(job_obj, "id", None),
            stage=old_stage or str(getattr(job_obj, "stage", "")),
            assignee_id=getattr(job_obj, "assignee_id", None),
            segment=getattr(job_obj, "segment", None),
            organization_id=getattr(job_obj, "organization_id", None),
        )
        if hasattr(job_obj, "organization"):
            job_proxy.organization = getattr(job_obj, "organization")

        fake_req = SimpleNamespace(
            user=actor,
            iam_context={
                "privilege": privilege,
                "organization_specified": False,
                "organization": None,
            },
            parser_context={},
        )
        resolved = resolve_fn(fake_req, job_proxy)
        valid_roles = getattr(
            issue_gate,
            "VALID_QC_ROLES",
            ("annotator", "l1_qc", "l2_qc", "dept_head"),
        )
        if isinstance(resolved, str) and resolved in valid_roles:
            return resolved
    except Exception:
        pass
    return default_role


def _capture_job_lifecycle_snapshot(sender: Any, instance: Any, **kwargs: Any) -> None:
    """Captures S1 (submission), S2 (L1 QC), or S3 (L2 final acceptance) snapshot after Job.save() succeeds,
    and emits authoritative server-side lifecycle telemetry into qc_events.jsonl.
    """
    del sender, kwargs
    from cvat_ext.issue_gate import is_job_submission
    from cvat_ext.snapshots import (
        JOB_PIPELINE_STEP_TRANSITION_ATTR,
        JOB_STAGE_ACTOR_ATTR,
        JOB_STAGE_ACTOR_ROLE_ATTR,
        JOB_TRANSITION_ACTION_ATTR,
        LATEST_SUBMISSION_STAGE,
        capture_safely,
        read_snapshot,
    )

    prev = getattr(instance, _OLD_JOB_STAGE_STATE_ATTR, None)
    setattr(instance, _OLD_JOB_STAGE_STATE_ATTR, None)
    if not isinstance(prev, tuple) or len(prev) != 2:
        return
    old_stage, old_state = prev
    new_stage = str(getattr(instance, "stage", ""))
    new_state = str(getattr(instance, "state", ""))
    actor = getattr(instance, JOB_STAGE_ACTOR_ATTR, None)
    actor_role_hint = getattr(instance, JOB_STAGE_ACTOR_ROLE_ATTR, None)
    transition_action = getattr(instance, JOB_TRANSITION_ACTION_ATTR, None)
    step_transition = getattr(instance, JOB_PIPELINE_STEP_TRANSITION_ATTR, None)
    setattr(instance, JOB_STAGE_ACTOR_ATTR, None)
    setattr(instance, JOB_STAGE_ACTOR_ROLE_ATTR, None)
    setattr(instance, JOB_TRANSITION_ACTION_ATTR, None)
    setattr(instance, JOB_PIPELINE_STEP_TRANSITION_ATTR, None)

    job_id = getattr(instance, "id", None)
    lifecycle_event: str | None = None
    default_role: str | None = None

    def _snapshot_exists(stage_name: str) -> bool:
        if isinstance(job_id, int) and not isinstance(job_id, bool):
            try:
                return read_snapshot(job_id, stage_name) is not None
            except Exception:
                return False
        return False

    if (
        isinstance(step_transition, tuple)
        and len(step_transition) == 2
        and step_transition[0] != step_transition[1]
    ):
        from_step, to_step = str(step_transition[0]), str(step_transition[1])
        if transition_action == "recall_from_annotator":
            if not _snapshot_exists("S1"):
                capture_safely(instance, "S1", trigger="recall_from_annotator", user=actor)
            else:
                capture_safely(instance, LATEST_SUBMISSION_STAGE, trigger="recall_from_annotator", user=actor)
            lifecycle_event = "job_recalled_from_annotator"
            default_role = str(actor_role_hint) if actor_role_hint else "l1_qc"
        elif transition_action == "escalate_l2":
            lifecycle_event = "job_escalated_to_l2"
            default_role = str(actor_role_hint) if actor_role_hint else "l1_qc"
        elif transition_action in ("reject", "return_for_rework", "return_to_annotator"):
            if job_id is not None and (to_step == "annotator" or from_step == "dept_head"):
                from cvat_ext.snapshots import delete_snapshot

                delete_snapshot(int(job_id), "S3")
            lifecycle_event = "job_returned_for_rework"
            default_role = str(actor_role_hint) if actor_role_hint else "l1_qc"
        elif from_step == "pre_qc" and to_step == "annotator":
            lifecycle_event = "job_released_pre_qc"
            default_role = str(actor_role_hint) if actor_role_hint else "l1_qc"
        elif from_step == "annotator" and to_step == "l1_qc":
            if not _snapshot_exists("S1"):
                capture_safely(instance, "S1", trigger="submission", user=actor)
            capture_safely(instance, LATEST_SUBMISSION_STAGE, trigger="submission", user=actor)
            lifecycle_event = "job_submitted"
            default_role = "annotator"
        elif from_step == "l1_qc" and to_step == "l2_qc":
            if not _snapshot_exists("S2"):
                capture_safely(instance, "S2", trigger="l1_acceptance", user=actor)
            lifecycle_event = "job_accepted_l1"
            default_role = "l1_qc"
        elif from_step == "l1_qc" and to_step == "dept_head":
            if not _snapshot_exists("S2"):
                capture_safely(instance, "S2", trigger="l1_acceptance_direct_dept_head", user=actor)
            lifecycle_event = "job_accepted_l1"
            default_role = "l1_qc"
        elif from_step == "l2_qc" and to_step == "dept_head":
            capture_safely(instance, "S3", trigger="l2_acceptance", user=actor)
            lifecycle_event = "job_accepted_l2"
            default_role = "l2_qc"
        elif from_step == "dept_head" and to_step == "completed":
            capture_safely(instance, "S3", trigger="dept_head_final_acceptance", user=actor)
            lifecycle_event = "job_completed_l2"
            default_role = "dept_head"
    elif transition_action == "submit_for_review":
        if not _snapshot_exists("S1"):
            capture_safely(instance, "S1", trigger="submission", user=actor)
        capture_safely(instance, LATEST_SUBMISSION_STAGE, trigger="submission", user=actor)
        lifecycle_event = "job_submitted"
        default_role = "annotator"
    elif transition_action == "recall_from_annotator":
        if not _snapshot_exists("S1"):
            capture_safely(instance, "S1", trigger="recall_from_annotator", user=actor)
        lifecycle_event = "job_recalled_from_annotator"
        default_role = str(actor_role_hint) if actor_role_hint else "l1_qc"
    elif transition_action == "escalate_l2":
        lifecycle_event = "job_escalated_to_l2"
        default_role = "l1_qc"
    elif transition_action in ("reject", "return_for_rework", "return_to_annotator"):
        if job_id is not None:
            from cvat_ext.snapshots import delete_snapshot

            delete_snapshot(int(job_id), "S3")
        lifecycle_event = "job_returned_for_rework"
        default_role = "l1_qc"
    elif old_stage != L2_QC_STAGE and new_stage == L2_QC_STAGE:
        if not _snapshot_exists("S2"):
            capture_safely(instance, "S2", trigger="l1_acceptance", user=actor)
        lifecycle_event = "job_accepted_l1"
        default_role = "l1_qc"
    elif old_stage != "acceptance" and new_stage == "acceptance":
        s2_exists = _snapshot_exists("S2")
        if old_stage == L2_QC_STAGE or s2_exists:
            capture_safely(instance, "S3", trigger="l2_acceptance", user=actor)
            if new_state == "completed":
                lifecycle_event = "job_completed_l2"
                default_role = "dept_head"
            else:
                lifecycle_event = "job_accepted_l2"
                default_role = "l2_qc"
        else:
            if not s2_exists:
                capture_safely(instance, "S2", trigger="acceptance", user=actor)
            if new_state == "completed":
                lifecycle_event = "job_completed_l2"
                default_role = "l2_qc"
            else:
                lifecycle_event = "job_accepted_l1"
                default_role = "l1_qc"
    elif (
        old_stage == "acceptance"
        and new_stage == "acceptance"
        and new_state == "completed"
        and old_state != "completed"
    ):
        trig = (
            "dept_head_final_acceptance"
            if actor_role_hint == "dept_head"
            else "l2_acceptance"
        )
        capture_safely(instance, "S3", trigger=trig, user=actor)
        lifecycle_event = "job_completed_l2"
        default_role = "dept_head"
    elif (
        new_stage == "validation"
        and old_stage != "validation"
        and new_state == "completed"
    ):
        if not _snapshot_exists("S2"):
            capture_safely(instance, "S2", trigger="l1_validation_completed", user=actor)
        lifecycle_event = "job_accepted_l1"
        default_role = "l1_qc"
    elif is_job_submission(
        old_stage=old_stage,
        old_state=old_state,
        new_stage=new_stage,
        new_state=new_state,
    ):
        if not _snapshot_exists("S1"):
            capture_safely(instance, "S1", trigger="submission", user=actor)
        capture_safely(instance, LATEST_SUBMISSION_STAGE, trigger="submission", user=actor)
        lifecycle_event = "job_submitted"
        default_role = "annotator"
    elif (old_stage != "annotation" and new_stage == "annotation") or (
        new_stage == "annotation"
        and new_state == "rejected"
        and (old_state != "rejected" or actor is not None)
    ):
        lifecycle_event = "job_returned_for_rework"
        default_role = "l1_qc"

    if lifecycle_event is not None and isinstance(job_id, int) and not isinstance(job_id, bool):
        try:
            from cvat_ext.qc_event_log import append_qc_event

            task_id, project_id = _extract_cached_job_ids(instance)
            raw_uid = getattr(actor, "id", None)
            uid_val = int(raw_uid) if isinstance(raw_uid, int) and not isinstance(raw_uid, bool) else None
            raw_uname = getattr(actor, "username", None)
            uname_val = (
                str(raw_uname)
                if isinstance(raw_uname, str) and raw_uname
                else (str(actor) if actor is not None else default_role)
            )
            eff_role = (
                str(actor_role_hint)
                if isinstance(actor_role_hint, str) and actor_role_hint
                else _resolve_signal_actor_role(
                    actor, instance, old_stage=old_stage, default_role=default_role
                )
            )
            append_qc_event(
                job_id,
                event_type=lifecycle_event,
                project_id=project_id,
                task_id=task_id,
                stage=new_stage or None,
                actor_role=eff_role,
                user_id=uid_val,
                username=uname_val,
                status=new_state or None,
            )
        except Exception:
            pass


def _remember_issue_was_resolved(sender: Any, instance: Any, **kwargs: Any) -> None:
    """Records, before an existing issue is saved unresolved, whether it was resolved in the DB."""
    del sender, kwargs
    from django.conf import settings

    from cvat.apps.engine import models

    state_obj: Any = getattr(instance, "_state", None)
    if (
        not settings.ISSUE_GATE_ENABLED
        or bool(getattr(state_obj, "adding", False))
        or getattr(instance, "pk", None) is None
        or bool(getattr(instance, "resolved", False))
    ):
        setattr(instance, _WAS_RESOLVED_ATTR, False)
        return
    was_resolved = (
        models.Issue.objects.filter(pk=instance.pk).values_list("resolved", flat=True).first()
    )
    setattr(instance, _WAS_RESOLVED_ATTR, bool(was_resolved))


def _mark_reopened_issue(sender: Any, instance: Any, **kwargs: Any) -> None:
    """Every reopen ends as plain "open": a resolved -> unresolved save adds `[REOPENED]` when the
    latest lifecycle marker is `[ADDRESSED]`, `[UNCLEAR]` or `[NOT-AN-ISSUE]`.

    The plugin's reopen and the bulk transition write the marker themselves; this covers upstream's
    `PATCH /api/issues/<id> {"resolved": false}` (the stock 2D UI), which would otherwise bring an
    addressed issue back as "addressed" and let it pass the submission gate unfixed.
    """
    del sender, kwargs
    from cvat_ext.issue_gate import REOPEN_ACTOR_ATTR, add_reopen_marker_if_needed

    if not getattr(instance, _WAS_RESOLVED_ATTR, False):
        return
    setattr(instance, _WAS_RESOLVED_ATTR, False)
    add_reopen_marker_if_needed(instance, getattr(instance, REOPEN_ACTOR_ATTR, None))
    try:
        from cvat_ext.issue_category import revoke_issue_dismissed_fp_and_promote

        revoke_issue_dismissed_fp_and_promote(instance)
    except Exception:
        pass


class CvatExtConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "cvat_ext"
    verbose_name = "CVAT 3D QC & Defect Gating Extension"

    def ready(self) -> None:
        verify_upstream_contracts()
        ensure_l2_qc_stage_installed()

        from cvat.apps.engine import models

        pre_save.connect(
            _default_new_issue_assignee,
            sender=models.Issue,
            dispatch_uid="cvat_ext.default_new_issue_assignee",
        )
        pre_save.connect(
            _normalize_first_issue_comment,
            sender=models.Comment,
            dispatch_uid="cvat_ext.normalize_first_issue_comment",
        )
        post_save.connect(
            _record_first_issue_comment_category,
            sender=models.Comment,
            dispatch_uid="cvat_ext.record_first_issue_comment_category",
        )
        pre_save.connect(
            _remember_issue_was_resolved,
            sender=models.Issue,
            dispatch_uid="cvat_ext.remember_issue_was_resolved",
        )
        post_save.connect(
            _mark_reopened_issue,
            sender=models.Issue,
            dispatch_uid="cvat_ext.mark_reopened_issue",
        )
        pre_save.connect(
            _remember_job_stage_state,
            sender=models.Job,
            dispatch_uid="cvat_ext.remember_job_stage_state",
        )
        post_save.connect(
            _sync_open_issues_assignee,
            sender=models.Job,
            dispatch_uid="cvat_ext.sync_open_issues_assignee",
        )
        post_save.connect(
            _capture_job_lifecycle_snapshot,
            sender=models.Job,
            dispatch_uid="cvat_ext.capture_job_lifecycle_snapshot",
        )
        _install_job_list_rbac_filter()
        _install_qc_supervisor_iam_visibility()


def _install_job_list_rbac_filter() -> None:
    """Filters unauthorized 3D jobs out of `JobViewSet.list` and `TaskViewSet.retrieve` (`jobs` summary)
    so unassigned users do not see 3D jobs they cannot open, while keeping direct `retrieve` returning 403."""
    from django.conf import settings

    from cvat.apps.engine import models as engine_models
    from cvat.apps.engine import views as engine_views
    from cvat_ext.issue_gate import resolve_user_qc_role

    orig_job_list = getattr(engine_views.JobViewSet, "list", None)
    if callable(orig_job_list) and not getattr(orig_job_list, "_cvat_ext_list_rbac", False):
        def _wrapped_job_list(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
            resp = orig_job_list(self, request, *args, **kwargs)
            if (
                not getattr(settings, "ISSUE_GATE_ENABLED", False)
                or bool(getattr(getattr(request, "user", None), "is_superuser", False))
                or not isinstance(getattr(resp, "data", None), dict)
                or not isinstance(resp.data.get("results"), list)
            ):
                return resp
            results = resp.data["results"]
            jids = [int(r["id"]) for r in results if isinstance(r, dict) and str(r.get("id", "")).isdigit()]
            if not jids:
                return resp
            jobs_by_id = {
                int(j.id): j
                for j in engine_models.Job.objects.select_related("segment__task__project").filter(id__in=jids)
            }
            filtered = []
            removed = 0
            for item in results:
                jid = int(item["id"]) if isinstance(item, dict) and str(item.get("id", "")).isdigit() else None
                jb = jobs_by_id.get(jid) if jid is not None else None
                dim = str(getattr(getattr(getattr(jb, "segment", None), "task", None), "dimension", "")).lower()
                if jb is not None and dim == "3d" and resolve_user_qc_role(request, jb) is None:
                    removed += 1
                    continue
                filtered.append(item)
            if removed:
                resp.data["results"] = filtered
                if isinstance(resp.data.get("count"), int):
                    resp.data["count"] = max(0, int(resp.data["count"]) - removed)
            return resp

        setattr(_wrapped_job_list, "_cvat_ext_list_rbac", True)
        engine_views.JobViewSet.list = _wrapped_job_list


def _install_qc_supervisor_iam_visibility() -> None:
    """Grants rostered `l1_qc`, `l2_qc`, and `dept_head` users read/status visibility on their
    supervised 3D jobs and parent tasks across CVAT's `/api/jobs`, `/api/tasks`, `/api/issues`,
    `/api/comments`, and `/api/labels` endpoints even when `job.assignee_id` points to another tier."""
    from django.conf import settings
    from django.db.models import Q

    from cvat.apps.engine import models as engine_models
    from cvat.apps.engine import permissions as engine_perms
    from cvat.apps.iam import permissions as iam_perms
    from cvat_ext.job_roster import (
        ROSTER_SLOTS,
        get_effective_job_roster,
        get_task_roster,
        get_user_qc_job_and_task_ids,
        get_user_qc_supervisor_job_and_task_ids,
    )

    opa_cls = iam_perms.OpenPolicyAgentPermission
    orig_filter = getattr(opa_cls, "filter", None)
    orig_check = getattr(opa_cls, "check_access", None)

    def _task_org_id(task_obj: Any) -> int | None:
        if task_obj is None:
            return None
        proj = getattr(task_obj, "project", None)
        if proj is not None and getattr(proj, "organization_id", None) is not None:
            return int(proj.organization_id)
        raw = getattr(task_obj, "organization_id", None)
        return int(raw) if isinstance(raw, int) else None

    def _matches_org_context(perm_self: Any, resource_org_id: int | None) -> bool:
        perm_org_id = getattr(perm_self, "org_id", None)
        org_specified = bool(getattr(perm_self, "org_specified", False))
        if perm_org_id is not None:
            if resource_org_id != int(perm_org_id):
                return False
            if org_specified and getattr(perm_self, "org_role", None) is None:
                return False
            return True
        if org_specified:
            return resource_org_id is None
        return True

    def _org_q_for_task(perm_self: Any, prefix: str = "") -> Q:
        perm_org_id = getattr(perm_self, "org_id", None)
        org_specified = bool(getattr(perm_self, "org_specified", False))
        org_f = f"{prefix}organization_id"
        proj_org_f = f"{prefix}project__organization_id"
        if perm_org_id is not None:
            if org_specified and getattr(perm_self, "org_role", None) is None:
                return Q(pk__in=[])
            return Q(**{org_f: int(perm_org_id)}) | Q(**{proj_org_f: int(perm_org_id)})
        if org_specified:
            return Q(**{f"{org_f}__isnull": True, f"{proj_org_f}__isnull": True})
        return ~Q(pk__in=[])

    if callable(orig_filter) and not getattr(orig_filter, "_cvat_ext_qc_sup_filter", False):
        def _wrapped_opa_filter(self: Any, queryset: Any) -> Any:
            if not getattr(settings, "ISSUE_GATE_ENABLED", False):
                return orig_filter(self, queryset)
            uid = getattr(self, "user_id", None)
            all_jobs, all_tasks = get_user_qc_job_and_task_ids(uid, include_annotator=True)
            if not all_jobs and not all_tasks:
                return orig_filter(self, queryset)
            sup_jobs, sup_tasks = get_user_qc_supervisor_job_and_task_ids(uid)

            model_cls = getattr(queryset, "model", None)
            extra_q: Q | None = None
            if model_cls is engine_models.Job and all_jobs:
                extra_q = (
                    Q(id__in=all_jobs, segment__task__dimension="3d")
                    & _org_q_for_task(self, "segment__task__")
                )
            elif model_cls is engine_models.Task and sup_tasks:
                extra_q = (
                    Q(id__in=sup_tasks, dimension="3d")
                    & _org_q_for_task(self, "")
                )
            elif model_cls is engine_models.Project and sup_tasks:
                perm_org_id = getattr(self, "org_id", None)
                org_specified = bool(getattr(self, "org_specified", False))
                if perm_org_id is not None:
                    proj_org_q = (
                        Q(pk__in=[])
                        if (org_specified and getattr(self, "org_role", None) is None)
                        else Q(organization_id=int(perm_org_id))
                    )
                elif org_specified:
                    proj_org_q = Q(organization_id__isnull=True)
                else:
                    proj_org_q = ~Q(pk__in=[])
                extra_q = Q(task__id__in=sup_tasks, task__dimension="3d") & proj_org_q
            elif model_cls is engine_models.Issue and all_jobs:
                extra_q = (
                    Q(job_id__in=all_jobs, job__segment__task__dimension="3d")
                    & _org_q_for_task(self, "job__segment__task__")
                )
            elif model_cls is engine_models.Comment and all_jobs:
                extra_q = (
                    Q(issue__job_id__in=all_jobs, issue__job__segment__task__dimension="3d")
                    & _org_q_for_task(self, "issue__job__segment__task__")
                )
            elif model_cls is engine_models.Label and all_tasks:
                extra_q = (
                    Q(task_id__in=all_tasks, task__dimension="3d")
                    & _org_q_for_task(self, "task__")
                ) | (
                    Q(project__task__id__in=all_tasks, project__task__dimension="3d")
                    & _org_q_for_task(self, "project__task__")
                )

            if extra_q is None:
                return orig_filter(self, queryset)

            allowed_base = orig_filter(self, model_cls.objects.all())
            needs_proof = "org_filter_proof" in getattr(
                getattr(allowed_base, "query", None), "annotations", {}
            )
            extra_pks = model_cls.objects.filter(extra_q).values("pk")
            merged = queryset.filter(Q(pk__in=allowed_base.values("pk")) | Q(pk__in=extra_pks))
            if needs_proof:
                merged = self.add_org_filter_proof(merged)
            return merged

        setattr(_wrapped_opa_filter, "_cvat_ext_qc_sup_filter", True)
        opa_cls.filter = _wrapped_opa_filter

    if callable(orig_check) and not getattr(orig_check, "_cvat_ext_qc_sup_check", False):
        job_read_scopes = {
            "list",
            "view",
            "view:annotations",
            "view:data",
            "view:metadata",
            "view:validation_layout",
        }
        job_annotation_write_scopes = {
            "update:annotations",
            "delete:annotations",
            "import:annotations",
        }
        task_read_scopes = {
            "list",
            "view",
            "view:annotations",
            "view:data",
            "view:metadata",
            "view:validation_layout",
        }
        issue_read_scopes = {"list", "view"}
        issue_qc_scopes = {"list", "view", "create", "create@job", "update", "delete"}
        comment_read_scopes = {"list", "view"}
        comment_qc_scopes = {"list", "view", "create", "create@issue", "update", "delete"}

        def _wrapped_opa_check_access(self: Any) -> Any:
            res = orig_check(self)
            if bool(getattr(res, "allow", False)) or not getattr(settings, "ISSUE_GATE_ENABLED", False):
                return res

            uid = getattr(self, "user_id", None)
            all_jobs, all_tasks = get_user_qc_job_and_task_ids(uid, include_annotator=True)
            if not all_jobs and not all_tasks:
                return res
            sup_jobs, sup_tasks = get_user_qc_supervisor_job_and_task_ids(uid)

            scope_str = str(getattr(self, "scope", "") or "")
            obj = getattr(self, "obj", None)

            if isinstance(self, engine_perms.JobPermission) and scope_str in job_read_scopes:
                if scope_str == "list":
                    return iam_perms.PermissionResult(allow=True, reasons=[])
                raw_jid = getattr(obj, "id", None) if obj is not None else None
                if isinstance(raw_jid, int) and int(raw_jid) in all_jobs:
                    seg = getattr(obj, "segment", None)
                    tsk = getattr(seg, "task", None) if seg is not None else None
                    if tsk is None:
                        tsk = engine_models.Task.objects.select_related("project").filter(
                            segment__job__id=int(raw_jid)
                        ).first()
                    if (
                        tsk is not None
                        and str(getattr(tsk, "dimension", "")).lower() == "3d"
                        and _matches_org_context(self, _task_org_id(tsk))
                    ):
                        return iam_perms.PermissionResult(allow=True, reasons=[])

            elif isinstance(self, engine_perms.JobPermission) and scope_str in job_annotation_write_scopes and sup_jobs:
                raw_jid = (
                    getattr(obj, "id", None)
                    if obj is not None
                    else getattr(self, "obj_id", None)
                )
                jid_int: int | None = None
                if isinstance(raw_jid, int) and not isinstance(raw_jid, bool):
                    jid_int = int(raw_jid)
                elif isinstance(raw_jid, str) and raw_jid.strip().isdigit():
                    jid_int = int(raw_jid.strip())
                if jid_int is not None and jid_int in sup_jobs:
                    job_obj = (
                        obj
                        if obj is not None and hasattr(obj, "segment")
                        else engine_models.Job.objects.select_related("segment__task__project")
                        .filter(id=jid_int)
                        .first()
                    )
                    seg = getattr(job_obj, "segment", None) if job_obj is not None else None
                    tsk = getattr(seg, "task", None) if seg is not None else None
                    if (
                        job_obj is not None
                        and tsk is not None
                        and str(getattr(tsk, "dimension", "")).lower() == "3d"
                        and _matches_org_context(self, _task_org_id(tsk))
                    ):
                        from types import SimpleNamespace
                        from cvat_ext.issue_gate import user_can_mutate_annotations

                        if user_can_mutate_annotations(
                            SimpleNamespace(user=SimpleNamespace(id=uid, is_superuser=False)),
                            job_obj,
                        ):
                            return iam_perms.PermissionResult(allow=True, reasons=[])

            elif isinstance(self, engine_perms.TaskPermission) and scope_str in task_read_scopes and sup_tasks:
                if scope_str == "list":
                    return iam_perms.PermissionResult(allow=True, reasons=[])
                raw_tid = getattr(obj, "id", None) if obj is not None else None
                if (
                    isinstance(raw_tid, int)
                    and int(raw_tid) in sup_tasks
                    and str(getattr(obj, "dimension", "")).lower() == "3d"
                    and _matches_org_context(self, _task_org_id(obj))
                ):
                    return iam_perms.PermissionResult(allow=True, reasons=[])

            elif isinstance(self, engine_perms.ProjectPermission) and scope_str in ("list", "view") and sup_tasks:
                if scope_str == "list":
                    return iam_perms.PermissionResult(allow=True, reasons=[])
                raw_pid = getattr(obj, "id", None) if obj is not None else None
                if (
                    isinstance(raw_pid, int)
                    and engine_models.Task.objects.filter(
                        id__in=sup_tasks, project_id=int(raw_pid), dimension="3d"
                    ).exists()
                    and _matches_org_context(
                        self,
                        int(obj.organization_id)
                        if getattr(obj, "organization_id", None) is not None
                        else None,
                    )
                ):
                    return iam_perms.PermissionResult(allow=True, reasons=[])

            elif isinstance(self, engine_perms.LabelPermission) and scope_str in ("list", "view") and all_tasks:
                if scope_str == "list":
                    return iam_perms.PermissionResult(allow=True, reasons=[])
                if obj is not None:
                    l_tid = getattr(obj, "task_id", None)
                    l_pid = getattr(obj, "project_id", None)
                    if isinstance(l_tid, int) and l_tid in all_tasks:
                        return iam_perms.PermissionResult(allow=True, reasons=[])
                    if isinstance(l_pid, int) and engine_models.Task.objects.filter(
                        id__in=all_tasks, project_id=l_pid
                    ).exists():
                        return iam_perms.PermissionResult(allow=True, reasons=[])

            elif isinstance(self, engine_perms.IssuePermission) and scope_str in issue_qc_scopes:
                allowed_jobs = all_jobs if scope_str in issue_read_scopes else sup_jobs
                if not allowed_jobs:
                    return res
                if scope_str == "list":
                    return iam_perms.PermissionResult(allow=True, reasons=[])
                target_jid: int | None = None
                if obj is not None and isinstance(getattr(obj, "job_id", None), int):
                    target_jid = int(obj.job_id)
                else:
                    raw_j = getattr(self, "job_id", None)
                    if raw_j is not None and str(raw_j).isdigit():
                        target_jid = int(raw_j)
                if target_jid is not None and target_jid in allowed_jobs:
                    tsk = engine_models.Task.objects.select_related("project").filter(
                        segment__job__id=target_jid
                    ).first()
                    if tsk is not None and _matches_org_context(self, _task_org_id(tsk)):
                        return iam_perms.PermissionResult(allow=True, reasons=[])

            elif isinstance(self, engine_perms.CommentPermission) and scope_str in comment_qc_scopes:
                allowed_jobs = all_jobs if scope_str in comment_read_scopes else sup_jobs
                if not allowed_jobs:
                    return res
                if scope_str == "list":
                    return iam_perms.PermissionResult(allow=True, reasons=[])
                target_jid = None
                if obj is not None:
                    iss_obj = getattr(obj, "issue", None)
                    if iss_obj is not None and isinstance(getattr(iss_obj, "job_id", None), int):
                        target_jid = int(iss_obj.job_id)
                    elif isinstance(getattr(obj, "issue_id", None), int):
                        target_jid = engine_models.Issue.objects.filter(
                            id=int(obj.issue_id)
                        ).values_list("job_id", flat=True).first()
                else:
                    raw_i = getattr(self, "issue_id", None)
                    if raw_i is not None and str(raw_i).isdigit():
                        target_jid = engine_models.Issue.objects.filter(
                            id=int(raw_i)
                        ).values_list("job_id", flat=True).first()
                if isinstance(target_jid, int) and target_jid in allowed_jobs:
                    tsk = engine_models.Task.objects.select_related("project").filter(
                        segment__job__id=int(target_jid)
                    ).first()
                    if tsk is not None and _matches_org_context(self, _task_org_id(tsk)):
                        return iam_perms.PermissionResult(allow=True, reasons=[])

            elif isinstance(self, engine_perms.UserPermission) and scope_str in ("list", "view"):
                if scope_str == "list":
                    return iam_perms.PermissionResult(allow=True, reasons=[])
                target_uid = (
                    getattr(obj, "id", None)
                    if obj is not None
                    else getattr(self, "obj_id", None)
                )
                if target_uid is not None and str(target_uid).isdigit():
                    t_uid = int(target_uid)
                    rostered_uids: set[int] = set()
                    for tid in all_tasks:
                        for v in get_task_roster(tid).values():
                            if isinstance(v, int):
                                rostered_uids.add(v)
                    for jb in engine_models.Job.objects.filter(id__in=all_jobs):
                        for slot in ROSTER_SLOTS:
                            v = get_effective_job_roster(jb).get(slot)
                            if isinstance(v, int):
                                rostered_uids.add(v)
                        if isinstance(getattr(jb, "assignee_id", None), int):
                            rostered_uids.add(int(jb.assignee_id))
                    if t_uid in rostered_uids:
                        return iam_perms.PermissionResult(allow=True, reasons=[])

            return res

        setattr(_wrapped_opa_check_access, "_cvat_ext_qc_sup_check", True)
        opa_cls.check_access = _wrapped_opa_check_access
