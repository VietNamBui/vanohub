# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Persistent 4-role pipeline roster (`annotator`, `l1_qc`, `l2_qc`, `dept_head`)
and orthogonal `pipeline_step` / `work_state` state machine stored in Postgres
(`TaskRoster` and `JobPipelineState` in `cvat_ext.models`), with an in-memory fallback for
DB-less unit tests (`SimpleTestCase` / `SimpleNamespace` mocks).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from django.conf import settings
from django.db import models as django_models


def _is_orm_model(obj: Any) -> bool:
    return isinstance(obj, django_models.Model)

ROSTER_SLOTS: tuple[str, ...] = (
    "annotator_id",
    "l1_qc_id",
    "l2_qc_id",
    "dept_head_id",
)

PIPELINE_STEPS: tuple[str, ...] = (
    "pre_qc",
    "annotator",
    "l1_qc",
    "l2_qc",
    "dept_head",
    "completed",
)

WORK_STATES: tuple[str, ...] = (
    "new",
    "in progress",
    "rejected",
    "completed",
)

# Namespaced in-memory store used only by DB-less unit tests (`SimpleTestCase` / `SimpleNamespace`).
_MOCK_STORE: dict[str, dict[str, dict[str, Any]]] = {}


def _mock_ns() -> str:
    explicit = getattr(settings, "QC_ROLE_ROSTER_FILE", None)
    return str(explicit) if explicit else "__default__"


def _get_mock_bucket() -> dict[str, dict[str, Any]]:
    ns = _mock_ns()
    if ns not in _MOCK_STORE:
        _MOCK_STORE[ns] = {"tasks": {}, "jobs": {}}
    return _MOCK_STORE[ns]


def clear_roster_cache() -> None:
    _MOCK_STORE.clear()


def _coerce_optional_uid(val: Any) -> int | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if val > 0 else None
    raw = str(val).strip()
    if raw.isdigit():
        parsed = int(raw)
        return parsed if parsed > 0 else None
    return None


_ROSTER_KEY_ALIASES: tuple[tuple[str, str], ...] = (
    ("team_lead_id", "l1_qc_id"),
    ("team_lead", "l1_qc_id"),
    ("anno_id", "annotator_id"),
    ("anno", "annotator_id"),
    ("qc1_id", "l1_qc_id"),
    ("qc1", "l1_qc_id"),
    ("qc_lv1_id", "l1_qc_id"),
    ("qc_lv1", "l1_qc_id"),
    ("qc2_id", "l2_qc_id"),
    ("qc2", "l2_qc_id"),
    ("qc_lv2_id", "l2_qc_id"),
    ("qc_lv2", "l2_qc_id"),
    ("pm_id", "dept_head_id"),
    ("pm", "dept_head_id"),
    ("project_manager_id", "dept_head_id"),
    ("project_manager", "dept_head_id"),
)


def _coerce_legacy_roster_updates(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    out = dict(raw)
    for alias_key, canon_key in _ROSTER_KEY_ALIASES:
        if alias_key in out:
            alias_val = out.pop(alias_key)
            if canon_key not in out:
                out[canon_key] = alias_val
    return out


def _normalize_slot_dict(raw: Mapping[str, Any] | None) -> dict[str, int | None]:
    coerced = _coerce_legacy_roster_updates(raw)
    if not coerced:
        return {}
    out: dict[str, int | None] = {}
    for slot in ROSTER_SLOTS:
        if slot in coerced:
            out[slot] = _coerce_optional_uid(coerced.get(slot))
    return out


def _db_job_row(job_id: int | None) -> tuple[bool, str, str]:
    """Returns `(exists_in_db, stage, state)` when Postgres is accessible and no mock file override is active."""
    if job_id is None or getattr(settings, "QC_ROLE_ROSTER_FILE", None):
        return (False, "", "")
    try:
        from cvat.apps.engine import models as engine_models

        row = (
            engine_models.Job.objects.filter(id=int(job_id))
            .values_list("stage", "state")
            .first()
        )
        if row is not None:
            return (True, str(row[0] or ""), str(row[1] or ""))
    except Exception:
        return (False, "", "")
    return (False, "", "")


def _db_task_exists(task_id: int | None) -> bool:
    if task_id is None or getattr(settings, "QC_ROLE_ROSTER_FILE", None):
        return False
    try:
        from cvat.apps.engine import models as engine_models

        return bool(engine_models.Task.objects.filter(id=int(task_id)).exists())
    except Exception:
        return False


def _filter_existing_user_ids(uids: set[int]) -> set[int]:
    if not uids:
        return set()
    try:
        from django.contrib.auth import get_user_model

        return {int(u) for u in get_user_model().objects.filter(id__in=uids).values_list("id", flat=True)}
    except Exception:
        return set()


def _infer_step_from_stage_state(stage: str, state: str) -> str:
    if stage == "annotation":
        return "annotator"
    if stage == "validation":
        return "l1_qc"
    if stage == "l2_qc":
        return "l2_qc"
    if stage == "acceptance":
        return "completed" if state == "completed" else "dept_head"
    return "annotator"


def extract_job_and_task_ids(job: Any) -> tuple[int | None, int | None]:
    raw_jid = getattr(job, "id", None)
    job_id = int(raw_jid) if isinstance(raw_jid, int) and not isinstance(raw_jid, bool) and raw_jid > 0 else None
    task_id: int | None = None
    try:
        if _is_orm_model(job):
            fields_cache = getattr(getattr(job, "_state", None), "fields_cache", {}) or {}
            seg = fields_cache.get("segment")
        else:
            seg = getattr(job, "segment", None)
        if seg is not None:
            raw_tid = getattr(seg, "task_id", None)
            if not isinstance(raw_tid, int) or isinstance(raw_tid, bool):
                t_obj = (
                    (getattr(getattr(seg, "_state", None), "fields_cache", {}) or {}).get("task")
                    if _is_orm_model(seg)
                    else getattr(seg, "task", None)
                )
                raw_tid = getattr(t_obj, "id", None) if t_obj is not None else None
            if isinstance(raw_tid, int) and not isinstance(raw_tid, bool) and raw_tid > 0:
                task_id = int(raw_tid)
        elif _is_orm_model(job) and job_id is not None:
            # Segment not prefetched: resolve the task with one cheap query instead of silently
            # dropping it (which made role resolution ignore TaskRoster defaults depending on
            # whether the caller happened to `select_related("segment")`).
            from cvat.apps.engine import models as engine_models

            row = engine_models.Job.objects.filter(id=job_id).values_list("segment__task_id", flat=True).first()
            if isinstance(row, int) and row > 0:
                task_id = int(row)
    except Exception:
        task_id = None
    return job_id, task_id


def _read_db_roster(job_id: int | None, task_id: int | None) -> dict[str, int | None] | None:
    if getattr(settings, "QC_ROLE_ROSTER_FILE", None):
        return None
    try:
        from cvat_ext.models import JobPipelineState, TaskRoster

        merged: dict[str, int | None] = {}
        if task_id is not None:
            tr = TaskRoster.objects.filter(task_id=int(task_id)).first()
            if tr is not None:
                for slot in ROSTER_SLOTS:
                    val = getattr(tr, slot, None)
                    if isinstance(val, int) and val > 0:
                        merged[slot] = val
        if job_id is not None:
            jps = JobPipelineState.objects.filter(job_id=int(job_id)).first()
            if jps is not None:
                for slot in ROSTER_SLOTS:
                    val = getattr(jps, slot, None)
                    if isinstance(val, int) and val > 0:
                        merged[slot] = val
        return merged
    except Exception:
        return None


def get_effective_job_roster(job: Any) -> dict[str, int | None]:
    """Returns merged `{slot: user_id}` for `job` (`TaskRoster` defaults overlaid by `JobPipelineState`)."""
    job_id, task_id = extract_job_and_task_ids(job)
    if job_id is None and task_id is None:
        return {}

    if _is_orm_model(job) and not getattr(settings, "QC_ROLE_ROSTER_FILE", None):
        db_res = _read_db_roster(job_id, task_id)
        if db_res is not None:
            return db_res

    if not _is_orm_model(job) and not getattr(settings, "QC_ROLE_ROSTER_FILE", None):
        bucket = _MOCK_STORE.get("__default__")
        if not bucket:
            return {}

    store = _get_mock_bucket()
    merged: dict[str, int | None] = {}
    if task_id is not None:
        for slot, uid in (store["tasks"].get(str(task_id)) or {}).items():
            if uid is not None:
                merged[slot] = uid
    if job_id is not None:
        for slot, uid in (store["jobs"].get(str(job_id)) or {}).items():
            if slot in ROSTER_SLOTS and uid is not None:
                merged[slot] = uid
    return merged


def get_task_roster(task_id: int) -> dict[str, int | None]:
    """Returns task-level default `{slot: user_id}` for `task_id`."""
    if not getattr(settings, "QC_ROLE_ROSTER_FILE", None):
        try:
            from cvat_ext.models import TaskRoster

            tr = TaskRoster.objects.filter(task_id=int(task_id)).first()
            if tr is not None:
                res: dict[str, int | None] = {}
                for slot in ROSTER_SLOTS:
                    val = getattr(tr, slot, None)
                    if isinstance(val, int) and val > 0:
                        res[slot] = val
                return res
        except Exception:
            pass

    store = _get_mock_bucket()
    res: dict[str, int | None] = {}
    for slot, uid in (store["tasks"].get(str(int(task_id))) or {}).items():
        if slot in ROSTER_SLOTS and uid is not None:
            res[slot] = uid
    return res


SUPERVISOR_ROSTER_SLOTS: tuple[str, ...] = (
    "l1_qc",
    "l2_qc",
    "dept_head",
)


def get_user_qc_job_and_task_ids(user_id: Any, include_annotator: bool = True) -> tuple[set[int], set[int]]:
    """Returns `(job_ids, task_ids)` of 3D jobs/tasks where `user_id` holds a roster role.
    When `include_annotator` is False, only checks supervisor roles (`l1_qc`, `l2_qc`, `dept_head`).
    """
    uid = _coerce_optional_uid(user_id)
    if uid is None:
        return (set(), set())

    target_slots = ROSTER_SLOTS if include_annotator else SUPERVISOR_ROSTER_SLOTS
    user_jobs: set[int] = set()
    user_tasks: set[int] = set()

    if not getattr(settings, "QC_ROLE_ROSTER_FILE", None):
        try:
            from django.db.models import Q
            from cvat.apps.engine import models as engine_models
            from cvat_ext.models import JobPipelineState, TaskRoster

            q_filter = Q()
            for slot in target_slots:
                field_name = slot if slot.endswith("_id") else f"{slot}_id"
                q_filter |= Q(**{field_name: uid})

            task_defaults: dict[int, dict[str, int]] = {}
            for tr in TaskRoster.objects.filter(q_filter):
                tid = int(tr.task_id)
                t_slots: dict[str, int] = {}
                for slot in target_slots:
                    field_name = slot if slot.endswith("_id") else f"{slot}_id"
                    val = getattr(tr, field_name, None)
                    if isinstance(val, int) and val > 0:
                        t_slots[slot] = int(val)
                task_defaults[tid] = t_slots

            if task_defaults:
                valid_3d_tids = {
                    int(t)
                    for t in engine_models.Task.objects.filter(
                        id__in=task_defaults.keys(), dimension="3d"
                    ).values_list("id", flat=True)
                }
                task_jobs = list(
                    engine_models.Job.objects.filter(
                        segment__task_id__in=valid_3d_tids
                    ).values_list("id", "segment__task_id")
                )
                j_overrides: dict[int, dict[str, int]] = {}
                if task_jobs:
                    for jps in JobPipelineState.objects.filter(
                        job_id__in=[int(j[0]) for j in task_jobs]
                    ):
                        ov: dict[str, int] = {}
                        for slot in target_slots:
                            field_name = slot if slot.endswith("_id") else f"{slot}_id"
                            val = getattr(jps, field_name, None)
                            if isinstance(val, int) and val > 0:
                                ov[slot] = int(val)
                        j_overrides[int(jps.job_id)] = ov
                tasks_with_jobs: set[int] = set()
                for raw_jid, raw_tid in task_jobs:
                    jid, tid = int(raw_jid), int(raw_tid)
                    tasks_with_jobs.add(tid)
                    eff = dict(task_defaults.get(tid) or {})
                    eff.update(j_overrides.get(jid) or {})
                    if uid in eff.values():
                        user_jobs.add(jid)
                        user_tasks.add(tid)
                for tid in valid_3d_tids - tasks_with_jobs:
                    user_tasks.add(tid)

            direct_jids = list(
                JobPipelineState.objects.filter(q_filter).values_list("job_id", flat=True)
            )
            if direct_jids:
                for raw_jid, raw_tid in engine_models.Job.objects.filter(
                    id__in=[int(x) for x in direct_jids],
                    segment__task__dimension="3d",
                ).values_list("id", "segment__task_id"):
                    user_jobs.add(int(raw_jid))
                    if isinstance(raw_tid, int):
                        user_tasks.add(int(raw_tid))
        except Exception:
            pass

    bucket = (
        _get_mock_bucket()
        if getattr(settings, "QC_ROLE_ROSTER_FILE", None)
        else _MOCK_STORE.get("__default__")
    )
    if bucket:
        for tid_str, t_map in (bucket.get("tasks") or {}).items():
            if str(tid_str).isdigit() and any(
                (
                    (t_map or {}).get(slot[:-3] if slot.endswith("_id") else slot) == uid
                    or (t_map or {}).get(slot if slot.endswith("_id") else f"{slot}_id") == uid
                )
                for slot in target_slots
            ):
                user_tasks.add(int(tid_str))
        for jid_str, j_map in (bucket.get("jobs") or {}).items():
            if str(jid_str).isdigit() and any(
                (
                    (j_map or {}).get(slot[:-3] if slot.endswith("_id") else slot) == uid
                    or (j_map or {}).get(slot if slot.endswith("_id") else f"{slot}_id") == uid
                )
                for slot in target_slots
            ):
                user_jobs.add(int(jid_str))

    return (user_jobs, user_tasks)


def get_user_qc_supervisor_job_and_task_ids(user_id: Any) -> tuple[set[int], set[int]]:
    """Returns `(job_ids, task_ids)` of 3D jobs/tasks where `user_id` holds a rostered
    `l1_qc`, `l2_qc`, or `dept_head` supervisor role (`annotator` is intentionally excluded)."""
    return get_user_qc_job_and_task_ids(user_id, include_annotator=False)


def validate_roster_four_eyes(roster: Mapping[str, int | None]) -> None:
    """Raises ValueError if a roster violates four-eyes separation:
    - `annotator_id` cannot match any reviewer (`l1_qc_id`, `l2_qc_id`, `dept_head_id`);
    - `l1_qc_id` cannot match `l2_qc_id` (independent L2 audit).
    """
    ann = roster.get("annotator_id")
    l1 = roster.get("l1_qc_id")
    l2 = roster.get("l2_qc_id")
    dh = roster.get("dept_head_id")
    if ann is not None and ann in (l1, l2, dh):
        raise ValueError(
            "An annotator cannot be assigned as their own QC L1, QC L2, or Dept Head reviewer"
        )
    if l1 is not None and l2 is not None and l1 == l2:
        raise ValueError("Four-eyes violation: L1 QC and L2 QC must be different users")


def _roster_update_key(updates: Mapping[str, Any], slot: str) -> str | None:
    """Key in `updates` addressing roster `slot` (`l1_qc_id`), also accepting the short form (`l1_qc`).

    `ROSTER_SLOTS` entries are already the FK attnames (`<role>_id`), so they are used as-is as
    model attributes — never with a second `_id` suffix (which crashed every non-reset save).
    """
    if slot in updates:
        return slot
    short = slot[:-3] if slot.endswith("_id") else slot
    return short if short in updates else None


def save_job_roster(
    job_id: int,
    updates: Mapping[str, Any],
    *,
    task_id: int | None = None,
    apply_to_task: bool = False,
) -> dict[str, int | None]:
    """Persists explicit 4-role slot assignments in Postgres (`TaskRoster` / `JobPipelineState`),
    falling back to in-memory mock storage during DB-less unit tests."""
    updates = _coerce_legacy_roster_updates(updates)
    reset = bool(updates.get("reset", False))
    job_exists, job_stage, job_state = _db_job_row(job_id)
    task_exists = _db_task_exists(task_id) if task_id is not None else False

    if job_exists or (apply_to_task and task_exists):
        from cvat_ext.models import JobPipelineState, TaskRoster

        cand_uids = {
            uid
            for slot in ROSTER_SLOTS
            if (key := _roster_update_key(updates, slot)) is not None
            for uid in (_coerce_optional_uid(updates.get(key)),)
            if uid is not None
        }
        valid_uids = _filter_existing_user_ids(cand_uids)

        if not reset:
            cur_db = _read_db_roster(job_id if job_exists else None, task_id if task_exists else None) or {}
            cand_db: dict[str, int | None] = {s: cur_db.get(s) for s in ROSTER_SLOTS}
            for slot in ROSTER_SLOTS:
                slot_key = _roster_update_key(updates, slot)
                if slot_key is not None:
                    uid = _coerce_optional_uid(updates.get(slot_key))
                    cand_db[slot] = uid if (uid is not None and uid in valid_uids) else None
            validate_roster_four_eyes(cand_db)

        if apply_to_task and task_id is not None and task_exists:
            if reset:
                TaskRoster.objects.filter(task_id=int(task_id)).delete()
                if job_exists:
                    jps = JobPipelineState.objects.filter(job_id=int(job_id)).first()
                    if jps is not None:
                        for slot in ROSTER_SLOTS:
                            setattr(jps, slot, None)
                        jps.save(update_fields=[*ROSTER_SLOTS, "updated_at"])
            else:
                tr, _ = TaskRoster.objects.get_or_create(task_id=int(task_id))
                changed_fields: list[str] = []
                for slot in ROSTER_SLOTS:
                    slot_key = _roster_update_key(updates, slot)
                    if slot_key is not None:
                        uid = _coerce_optional_uid(updates.get(slot_key))
                        setattr(tr, slot, uid if (uid is not None and uid in valid_uids) else None)
                        changed_fields.append(slot)
                if changed_fields:
                    tr.save(update_fields=[*changed_fields, "updated_at"])

                if job_exists:
                    jps = JobPipelineState.objects.filter(job_id=int(job_id)).first()
                    if jps is not None:
                        cleared_job_fields: list[str] = []
                        for slot in ROSTER_SLOTS:
                            slot_key = _roster_update_key(updates, slot)
                            if slot_key is not None and slot != "annotator_id" and getattr(jps, slot, None) is not None:
                                setattr(jps, slot, None)
                                cleared_job_fields.append(slot)
                        if cleared_job_fields:
                            jps.save(update_fields=[*cleared_job_fields, "updated_at"])
        elif job_exists:
            jps, _ = JobPipelineState.objects.get_or_create(
                job_id=int(job_id),
                defaults={
                    "pipeline_step": _infer_step_from_stage_state(job_stage, job_state),
                    "work_state": job_state if job_state in WORK_STATES else "new",
                },
            )
            if reset:
                for slot in ROSTER_SLOTS:
                    setattr(jps, slot, None)
                jps.save(update_fields=[*ROSTER_SLOTS, "updated_at"])
            else:
                changed_fields = []
                for slot in ROSTER_SLOTS:
                    slot_key = _roster_update_key(updates, slot)
                    if slot_key is not None:
                        uid = _coerce_optional_uid(updates.get(slot_key))
                        setattr(jps, slot, uid if (uid is not None and uid in valid_uids) else None)
                        changed_fields.append(slot)
                if changed_fields:
                    jps.save(update_fields=[*changed_fields, "updated_at"])

        db_merged = _read_db_roster(job_id if job_exists else None, task_id if task_exists else None) or {}
        return {s: db_merged.get(s) for s in ROSTER_SLOTS}

    # In-memory fallback for DB-less unit tests
    store = _get_mock_bucket()
    tasks_map = store["tasks"]
    jobs_map = store["jobs"]
    target_key = str(int(task_id)) if (apply_to_task and task_id is not None) else str(int(job_id))
    target_bucket = tasks_map if (apply_to_task and task_id is not None) else jobs_map

    if reset:
        if target_bucket is tasks_map:
            tasks_map.pop(target_key, None)
            job_cur = dict(jobs_map.get(str(int(job_id))) or {})
            for slot in ROSTER_SLOTS:
                job_cur.pop(slot, None)
            if job_cur:
                jobs_map[str(int(job_id))] = job_cur
            else:
                jobs_map.pop(str(int(job_id)), None)
        else:
            job_cur = dict(jobs_map.get(target_key) or {})
            for slot in ROSTER_SLOTS:
                job_cur.pop(slot, None)
            if job_cur:
                jobs_map[target_key] = job_cur
            else:
                jobs_map.pop(target_key, None)
    else:
        cur = dict(target_bucket.get(target_key) or {})
        for slot in ROSTER_SLOTS:
            slot_key = _roster_update_key(updates, slot)
            if slot_key is not None:
                uid = _coerce_optional_uid(updates.get(slot_key))
                if uid is None:
                    cur.pop(slot, None)
                else:
                    cur[slot] = uid
        # Validate candidate merged roster before mutating store
        cand_merged: dict[str, int | None] = {s: None for s in ROSTER_SLOTS}
        if task_id is not None:
            t_src = cur if target_bucket is tasks_map else (tasks_map.get(str(int(task_id))) or {})
            for s, uid in t_src.items():
                if s in ROSTER_SLOTS:
                    cand_merged[s] = uid
        j_src = cur if target_bucket is jobs_map else dict(jobs_map.get(str(int(job_id))) or {})
        if apply_to_task and task_id is not None:
            for slot in ROSTER_SLOTS:
                if _roster_update_key(updates, slot) is not None and slot != "annotator_id":
                    j_src.pop(slot, None)
        for s, uid in j_src.items():
            if s in ROSTER_SLOTS:
                cand_merged[s] = uid
        validate_roster_four_eyes(cand_merged)

        if cur:
            target_bucket[target_key] = cur
        else:
            target_bucket.pop(target_key, None)

        if apply_to_task and task_id is not None:
            job_cur = dict(jobs_map.get(str(int(job_id))) or {})
            for slot in ROSTER_SLOTS:
                slot_key = _roster_update_key(updates, slot)
                if slot_key is not None and slot != "annotator_id":
                    job_cur.pop(slot, None)
            if job_cur:
                jobs_map[str(int(job_id))] = job_cur
            else:
                jobs_map.pop(str(int(job_id)), None)

    merged: dict[str, int | None] = {s: None for s in ROSTER_SLOTS}
    if task_id is not None:
        for s, uid in (tasks_map.get(str(int(task_id))) or {}).items():
            if s in ROSTER_SLOTS:
                merged[s] = uid
    for s, uid in (jobs_map.get(str(int(job_id))) or {}).items():
        if s in ROSTER_SLOTS:
            merged[s] = uid
    return merged


def remember_stage_assignee(job: Any) -> None:
    """Automatically records stage-appropriate assignee (`annotator_id`, `l1_qc_id`, `l2_qc_id`, `dept_head_id`)
    on real ORM `Job` saves so return/escalation handoffs never lose track of prior assignees."""
    if not _is_orm_model(job):
        return
    job_id, task_id = extract_job_and_task_ids(job)
    if job_id is None:
        return
    assignee_id = _coerce_optional_uid(getattr(job, "assignee_id", None))
    if assignee_id is None:
        return
    raw_stage = getattr(job, "stage", None)
    stage = str(getattr(raw_stage, "value", raw_stage) or "")
    if stage not in ("annotation", "validation", "l2_qc", "acceptance"):
        return

    eff = get_effective_job_roster(job)
    non_annotator_ids = {
        eff.get("l1_qc_id"),
        eff.get("l2_qc_id"),
        eff.get("dept_head_id"),
    } - {None}

    cur_step = get_job_pipeline_step(job)
    slot_to_set: str | None = None
    if stage == "annotation" and cur_step == "annotator":
        if assignee_id not in non_annotator_ids and eff.get("annotator_id") != assignee_id:
            slot_to_set = "annotator_id"
    elif stage == "validation" and cur_step == "l1_qc":
        if (
            assignee_id not in {eff.get("annotator_id"), eff.get("l2_qc_id"), eff.get("dept_head_id")}
            and eff.get("l1_qc_id") is None
        ):
            slot_to_set = "l1_qc_id"
    elif stage == "l2_qc" and cur_step == "l2_qc":
        if (
            assignee_id not in {eff.get("annotator_id"), eff.get("l1_qc_id"), eff.get("dept_head_id")}
            and eff.get("l2_qc_id") is None
        ):
            slot_to_set = "l2_qc_id"
    elif stage == "acceptance" and cur_step == "dept_head":
        if (
            assignee_id not in {eff.get("annotator_id"), eff.get("l1_qc_id"), eff.get("l2_qc_id")}
            and eff.get("dept_head_id") is None
        ):
            slot_to_set = "dept_head_id"

    if slot_to_set is not None:
        save_job_roster(job_id, {slot_to_set: assignee_id}, task_id=task_id, apply_to_task=False)


def is_user_rostered_senior_qc(
    user_id: int | None,
    *,
    task_ids: list[int] | set[int] | tuple[int, ...] = (),
    job_ids: list[int] | set[int] | tuple[int, ...] = (),
) -> bool:
    """Returns True when `user_id` is explicitly rostered as `l2_qc_id` or `dept_head_id`
    on any of the given `task_ids` or `job_ids`."""
    if user_id is None:
        return False

    if not getattr(settings, "QC_ROLE_ROSTER_FILE", None):
        try:
            from django.db.models import Q
            from cvat_ext.models import JobPipelineState, TaskRoster

            if task_ids and TaskRoster.objects.filter(
                Q(task_id__in=[int(t) for t in task_ids]) & (Q(l2_qc_id=user_id) | Q(dept_head_id=user_id))
            ).exists():
                return True
            if job_ids and JobPipelineState.objects.filter(
                Q(job_id__in=[int(j) for j in job_ids]) & (Q(l2_qc_id=user_id) | Q(dept_head_id=user_id))
            ).exists():
                return True
            return False
        except Exception:
            pass

    store = _get_mock_bucket()
    tasks_map = store["tasks"]
    jobs_map = store["jobs"]
    for tid in task_ids:
        entry = tasks_map.get(str(int(tid))) or {}
        if user_id in (entry.get("l2_qc_id"), entry.get("dept_head_id")):
            return True
    for jid in job_ids:
        entry = jobs_map.get(str(int(jid))) or {}
        if user_id in (entry.get("l2_qc_id"), entry.get("dept_head_id")):
            return True
    return False


def _read_job_state_dict(job: Any) -> dict[str, Any]:
    job_id, _ = extract_job_and_task_ids(job)
    if job_id is None:
        return {}
    if _is_orm_model(job) and not getattr(settings, "QC_ROLE_ROSTER_FILE", None):
        try:
            from cvat_ext.models import JobPipelineState

            jps = JobPipelineState.objects.filter(job_id=int(job_id)).first()
            if jps is not None:
                rs_at = getattr(jps, "round_started_at", None)
                out: dict[str, Any] = {
                    "pipeline_step": jps.pipeline_step,
                    "work_state": jps.work_state,
                    "review_round": max(1, int(getattr(jps, "review_round", 1) or 1)),
                    "round_started_at": rs_at.isoformat() if hasattr(rs_at, "isoformat") else None,
                }
                if jps.rejection_note:
                    out["rejection_note"] = {
                        "note": jps.rejection_note,
                        "author": jps.rejection_author,
                        "timestamp": jps.rejection_timestamp,
                        "from_step": jps.rejection_from_step,
                    }
                return out
            return {}
        except Exception:
            pass

    if not _is_orm_model(job) and not getattr(settings, "QC_ROLE_ROSTER_FILE", None):
        bucket = _MOCK_STORE.get("__default__")
        if not bucket:
            return {}

    store = _get_mock_bucket()
    return dict(store["jobs"].get(str(int(job_id))) or {})


def get_job_pipeline_step(job: Any) -> str:
    """Returns the current pipeline step (`pre_qc` | `annotator` | `l1_qc` | `l2_qc` | `dept_head` | `completed`)."""
    stage = str(getattr(job, "stage", "") or "")
    state = str(getattr(job, "state", "") or "")
    info = _read_job_state_dict(job)
    raw_stored_step = info.get("pipeline_step")
    if raw_stored_step == "team_lead":
        raw_stored_step = "l1_qc"
    stored_step = (
        raw_stored_step
        if isinstance(raw_stored_step, str) and raw_stored_step in PIPELINE_STEPS
        else None
    )

    if stage == "annotation":
        if stored_step in ("pre_qc", "annotator"):
            return stored_step
        return "annotator"
    if stage == "validation":
        return "l1_qc"
    if stage == "l2_qc":
        return "l2_qc"
    if stage == "acceptance":
        if state == "completed":
            return "completed"
        if stored_step in ("l2_qc", "dept_head", "completed"):
            return stored_step
        return "dept_head"
    return stored_step or "annotator"


def get_job_work_state(job: Any) -> str:
    """Returns orthogonal work status at the current pipeline tier (`new` | `in progress` | `rejected` | `completed`)."""
    raw_state = str(getattr(job, "state", "") or "")
    info = _read_job_state_dict(job)
    stored_ws = info.get("work_state")
    if raw_state == "completed" or info.get("pipeline_step") == "completed":
        return "completed"
    if isinstance(stored_ws, str) and stored_ws in WORK_STATES:
        return stored_ws
    if raw_state in WORK_STATES:
        return raw_state
    return "new"


def get_job_rejection_note(job: Any) -> dict[str, str] | None:
    """Returns the latest rejection note dict for the job, or None when completed."""
    if get_job_pipeline_step(job) == "completed":
        return None
    info = _read_job_state_dict(job)
    raw = info.get("rejection_note")
    return dict(raw) if isinstance(raw, Mapping) and raw.get("note") else None


def get_job_annotator_rework_count(
    job_or_id: Any,
    *,
    qc_events: list[dict[str, Any]] | None = None,
) -> int:
    """Counts how many times `job_or_id` has been returned to `annotator` for rework.

    Internal QC-tier returns (`l2_qc -> l1_qc`, `dept_head -> l2_qc`) do NOT increment
    annotator rework count, and paired (`job_returned_for_rework`, `job_stage_transition`)
    records for a single rejection are deduplicated via state-machine latching.
    """
    import os

    if isinstance(job_or_id, int) and not isinstance(job_or_id, bool):
        job_id: int | None = job_or_id if job_or_id > 0 else None
    else:
        job_id, _ = extract_job_and_task_ids(job_or_id)
    if job_id is None:
        return 0

    events = qc_events
    job_exists, _st, _ws = _db_job_row(job_id)
    if events is None and (
        job_exists
        or _is_orm_model(job_or_id)
        or os.environ.get("CVAT_EXT_LOG_ROOT")
    ):
        try:
            from cvat_ext.qc_event_log import read_qc_events

            events = read_qc_events(job_id, limit=1000)
        except Exception:
            events = None

    ev_count = 0
    in_annotator_rework = False
    for ev in events or ():
        if not isinstance(ev, Mapping):
            continue
        ev_type = str(ev.get("event_type") or "").strip().lower()
        stage_val = str(ev.get("stage") or "").strip().lower()
        params = ev.get("params") if isinstance(ev.get("params"), Mapping) else {}
        action_val = str(params.get("action") or "").strip().lower()
        from_step = str(params.get("from_step") or "").strip().lower()
        to_step = str(params.get("to_step") or "").strip().lower()

        is_return_to_annotator = (
            ev_type == "job_returned_for_rework"
            and (to_step == "annotator" or (not to_step and stage_val in ("", "annotation")))
        ) or (
            ev_type in ("job_stage_transition", "stage_transition")
            and to_step == "annotator"
            and (
                from_step in ("l1_qc", "l2_qc", "dept_head")
                or action_val in ("reject", "return_for_rework", "return_to_annotator")
            )
        )
        is_leave_annotator = (
            ev_type
            in (
                "job_submitted",
                "job_recalled_from_annotator",
                "job_accepted_l1",
                "job_escalated_to_l2",
                "job_accepted_l2",
                "job_completed_l2",
            )
            or (
                ev_type in ("job_stage_transition", "stage_transition")
                and to_step in ("l1_qc", "l2_qc", "dept_head", "completed")
            )
        )
        if is_return_to_annotator:
            if not in_annotator_rework:
                ev_count += 1
                in_annotator_rework = True
        elif is_leave_annotator:
            in_annotator_rework = False

    mock_count = 0
    bucket = (
        _get_mock_bucket()
        if getattr(settings, "QC_ROLE_ROSTER_FILE", None)
        else _MOCK_STORE.get("__default__")
    )
    if bucket:
        cur_mock = (bucket.get("jobs") or {}).get(str(int(job_id))) or {}
        mock_count = max(0, int(cur_mock.get("annotator_rework_count", 0) or 0))

    db_fallback = 0
    if ev_count == 0 and job_exists:
        try:
            from cvat_ext.models import JobPipelineState

            jps = JobPipelineState.objects.filter(job_id=int(job_id)).first()
            if (
                jps is not None
                and jps.pipeline_step == "annotator"
                and jps.work_state == "rejected"
            ):
                db_fallback = 1
        except Exception:
            pass

    return max(ev_count, mock_count, db_fallback)


def set_job_pipeline_step(
    job_id: int,
    step: str,
    *,
    work_state: str | None = None,
    rejection_note: Mapping[str, Any] | None = None,
    clear_rejection_note: bool = False,
) -> None:
    """Updates `pipeline_step`, orthogonal `work_state`, and optional `rejection_note` for `job_id`."""
    if step == "team_lead":
        step = "l1_qc"
    elif step == "acceptance":
        step = "dept_head"
    if step not in PIPELINE_STEPS:
        raise ValueError(f"Invalid pipeline step: {step!r}")
    eff_ws: str | None = None
    if work_state is not None:
        if work_state == "in_progress":
            work_state = "in progress"
        if work_state not in WORK_STATES:
            raise ValueError(f"Invalid work_state: {work_state!r}")
        eff_ws = work_state
    elif step == "completed":
        eff_ws = "completed"

    job_exists, _stage, db_state = _db_job_row(job_id)
    if job_exists:
        from django.utils import timezone
        from cvat_ext.models import JobPipelineState

        jps, _ = JobPipelineState.objects.get_or_create(
            job_id=int(job_id),
            defaults={
                "pipeline_step": step,
                "work_state": eff_ws or (db_state if db_state in WORK_STATES else "new"),
            },
        )
        prev_step = str(jps.pipeline_step or "")
        is_rework_return = prev_step in ("l1_qc", "l2_qc", "dept_head") and (
            step == "annotator" or (step in ("l1_qc", "l2_qc") and eff_ws == "rejected")
        )
        jps.pipeline_step = step
        update_fields = ["pipeline_step", "updated_at"]
        if is_rework_return:
            jps.review_round = max(1, int(getattr(jps, "review_round", 1) or 1)) + 1
            jps.round_started_at = timezone.now()
            update_fields.extend(["review_round", "round_started_at"])
        if eff_ws is not None:
            jps.work_state = eff_ws
            update_fields.append("work_state")
        if clear_rejection_note:
            jps.rejection_note = ""
            jps.rejection_author = ""
            jps.rejection_from_step = ""
            jps.rejection_timestamp = ""
            update_fields.extend(
                ["rejection_note", "rejection_author", "rejection_from_step", "rejection_timestamp"]
            )
        elif rejection_note is not None:
            jps.rejection_note = str(rejection_note.get("note", ""))
            jps.rejection_author = str(rejection_note.get("author", ""))
            jps.rejection_from_step = str(rejection_note.get("from_step", ""))
            jps.rejection_timestamp = str(rejection_note.get("timestamp", ""))
            update_fields.extend(
                ["rejection_note", "rejection_author", "rejection_from_step", "rejection_timestamp"]
            )
        jps.save(update_fields=update_fields)
        if prev_step == "pre_qc" and step == "annotator":
            try:
                from cvat_ext.snapshots import ensure_s0_before_write

                ensure_s0_before_write(int(job_id), allow_in_pre_qc=True)
            except Exception:
                pass
        return

    store = _get_mock_bucket()
    cur = dict(store["jobs"].get(str(int(job_id))) or {})
    prev_mock_step = str(cur.get("pipeline_step") or "")
    if prev_mock_step in ("l1_qc", "l2_qc", "dept_head") and (
        step == "annotator" or (step in ("l1_qc", "l2_qc") and eff_ws == "rejected")
    ):
        from datetime import datetime, timezone as dt_timezone

        cur["review_round"] = max(1, int(cur.get("review_round", 1) or 1)) + 1
        cur["round_started_at"] = datetime.now(dt_timezone.utc).isoformat()
        if step == "annotator":
            cur["annotator_rework_count"] = max(0, int(cur.get("annotator_rework_count", 0) or 0)) + 1
    cur["pipeline_step"] = step
    if eff_ws is not None:
        cur["work_state"] = eff_ws
    if clear_rejection_note:
        cur.pop("rejection_note", None)
    elif rejection_note is not None:
        cur["rejection_note"] = {
            "note": str(rejection_note.get("note", "")),
            "author": str(rejection_note.get("author", "")),
            "timestamp": str(rejection_note.get("timestamp", "")),
            "from_step": str(rejection_note.get("from_step", "")),
        }
    store["jobs"][str(int(job_id))] = cur


def get_job_review_round(job_or_id: Any) -> tuple[int, str | None]:
    """Returns `(review_round, round_started_at_iso)` from `JobPipelineState` (safe fallback `(1, None)`)."""
    if isinstance(job_or_id, int) and not isinstance(job_or_id, bool):
        job_exists, _st, _ws = _db_job_row(job_or_id)
        if job_exists:
            try:
                from cvat_ext.models import JobPipelineState

                jps = JobPipelineState.objects.filter(job_id=int(job_or_id)).first()
                if jps is not None:
                    rs = getattr(jps, "round_started_at", None)
                    return (
                        max(1, int(getattr(jps, "review_round", 1) or 1)),
                        rs.isoformat() if hasattr(rs, "isoformat") else None,
                    )
            except Exception:
                pass
        store = _get_mock_bucket()
        cur = store["jobs"].get(str(int(job_or_id))) or {}
        return (
            max(1, int(cur.get("review_round", 1) or 1)),
            str(cur["round_started_at"]) if cur.get("round_started_at") else None,
        )
    info = _read_job_state_dict(job_or_id)
    r_val = info.get("review_round", 1)
    rs_val = info.get("round_started_at")
    return (
        max(1, int(r_val) if isinstance(r_val, int) else 1),
        str(rs_val) if rs_val else None,
    )


def record_db_cuboid_inspection(
    job_id: int,
    review_round: int,
    role: str,
    cuboid_keys: Any = (),
    frames: Any = (),
    method: str = "cuboid_focus",
) -> dict[str, Any]:
    """Atomically merges validated `cuboid_keys` and `frames` into `JobQcInspectionState`."""
    clean_keys = sorted({str(k).strip() for k in (cuboid_keys or ()) if str(k).strip()})
    clean_frames = sorted(
        {int(f) for f in (frames or ()) if isinstance(f, int) and not isinstance(f, bool) and f >= 0}
    )
    if clean_frames:
        per_frame_keys: list[str] = []
        for ck in clean_keys:
            if ck.startswith("t:") and ck[2:].isdigit():
                tid_v = ck[2:]
                for cf in clean_frames:
                    per_frame_keys.append(f"tf:{tid_v}:{cf}")
        if per_frame_keys:
            clean_keys = sorted(set(clean_keys) | set(per_frame_keys))
    norm_role = str(role or "l1_qc").strip().lower()[:24] or "l1_qc"
    norm_round = max(1, int(review_round or 1))

    job_exists, _st, _ws = _db_job_row(job_id)
    if job_exists:
        try:
            from django.db import transaction
            from django.utils import timezone
            from cvat_ext.models import JobQcInspectionState

            now_str = timezone.now().isoformat()
            with transaction.atomic():
                row, _ = JobQcInspectionState.objects.select_for_update().get_or_create(
                    job_id=int(job_id),
                    review_round=norm_round,
                    role=norm_role,
                )
                merged_cuboids = sorted(set(row.inspected_cuboids or []) | set(clean_keys))
                merged_frames = sorted(
                    {int(x) for x in (row.inspected_frames or []) if isinstance(x, int)}
                    | set(clean_frames)
                )
                evidence = dict(row.cuboid_evidence or {})
                for ck in clean_keys:
                    evidence[ck] = {"method": method, "updated_at": now_str}
                row.inspected_cuboids = merged_cuboids
                row.inspected_frames = merged_frames
                row.cuboid_evidence = evidence
                row.save(
                    update_fields=[
                        "inspected_cuboids",
                        "inspected_frames",
                        "cuboid_evidence",
                        "updated_at",
                    ]
                )
                return {
                    "inspected_cuboids": set(merged_cuboids),
                    "inspected_frames": set(merged_frames),
                }
        except Exception:
            pass

    store = _get_mock_bucket()
    insp_bucket = store.setdefault("inspections", {})
    slot_key = f"{int(job_id)}:{norm_round}:{norm_role}"
    cur = dict(insp_bucket.get(slot_key) or {})
    merged_c = sorted(set(cur.get("inspected_cuboids") or []) | set(clean_keys))
    merged_f = sorted(set(cur.get("inspected_frames") or []) | set(clean_frames))
    cur["inspected_cuboids"] = merged_c
    cur["inspected_frames"] = merged_f
    insp_bucket[slot_key] = cur
    return {"inspected_cuboids": set(merged_c), "inspected_frames": set(merged_f)}


def get_db_inspection_state(
    job_id: int,
    review_round: int,
    role: str | None = None,
) -> dict[str, Any]:
    """Reads `JobQcInspectionState` for `(job_id, review_round)`.
    When `role is None`, unions all reviewer roles (`l1_qc`, `l2_qc`, `dept_head`).
    """
    norm_round = max(1, int(review_round or 1))
    target_roles = (
        (str(role).strip().lower(),)
        if isinstance(role, str) and role.strip()
        else ("l1_qc", "l2_qc", "dept_head")
    )
    cuboids: set[str] = set()
    frames: set[int] = set()
    by_role: dict[str, set[str]] = {}
    track_frames: dict[int, set[int]] = {}

    def _collect_track_frames(keys: Iterable[str]) -> None:
        for k in keys:
            if isinstance(k, str) and k.startswith("tf:"):
                parts = k.split(":")
                if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
                    track_frames.setdefault(int(parts[1]), set()).add(int(parts[2]))

    job_exists, _st, _ws = _db_job_row(job_id)
    if job_exists:
        try:
            from cvat_ext.models import JobQcInspectionState

            rows = list(
                JobQcInspectionState.objects.filter(
                    job_id=int(job_id),
                    review_round=norm_round,
                    role__in=target_roles,
                )
            )
            for row in rows:
                rc = {str(k) for k in (row.inspected_cuboids or []) if str(k)}
                rf = {int(f) for f in (row.inspected_frames or []) if isinstance(f, int)}
                _collect_track_frames(rc)
                cuboids |= rc
                frames |= rf
                by_role[str(row.role)] = rc
            return {
                "inspected_cuboids": cuboids,
                "inspected_frames": frames,
                "by_role": by_role,
                "track_frames": track_frames,
            }
        except Exception:
            pass

    store = _get_mock_bucket()
    insp_bucket = store.get("inspections") or {}
    for r in target_roles:
        cur = insp_bucket.get(f"{int(job_id)}:{norm_round}:{r}") or {}
        rc = {str(k) for k in (cur.get("inspected_cuboids") or []) if str(k)}
        rf = {int(f) for f in (cur.get("inspected_frames") or []) if isinstance(f, int)}
        _collect_track_frames(rc)
        cuboids |= rc
        frames |= rf
        if rc:
            by_role[r] = rc
    return {
        "inspected_cuboids": cuboids,
        "inspected_frames": frames,
        "by_role": by_role,
        "track_frames": track_frames,
    }


def set_job_work_state(job_id: int, work_state: str) -> None:
    """Updates `work_state` (`new` | `in progress` | `rejected` | `completed`) at the current `pipeline_step`."""
    if work_state not in WORK_STATES:
        raise ValueError(f"Invalid work_state: {work_state!r}")
    job_exists, db_stage, _db_state = _db_job_row(job_id)
    if job_exists:
        from cvat_ext.models import JobPipelineState

        jps, created = JobPipelineState.objects.get_or_create(
            job_id=int(job_id),
            defaults={
                "pipeline_step": _infer_step_from_stage_state(db_stage, work_state),
                "work_state": work_state,
            },
        )
        if not created and jps.work_state != work_state:
            jps.work_state = work_state
            jps.save(update_fields=["work_state", "updated_at"])
        return

    store = _get_mock_bucket()
    cur = dict(store["jobs"].get(str(int(job_id))) or {})
    cur["work_state"] = work_state
    store["jobs"][str(int(job_id))] = cur


def sync_job_work_state_from_job(job: Any) -> None:
    """Synchronizes `JobPipelineState` when `Job.stage` or `Job.state` is saved via upstream CVAT."""
    if not _is_orm_model(job) or getattr(settings, "QC_ROLE_ROSTER_FILE", None):
        return
    job_id, _ = extract_job_and_task_ids(job)
    if job_id is None:
        return
    raw_stage = str(getattr(job, "stage", "") or "")
    raw_state = str(getattr(job, "state", "") or "")
    if raw_state not in WORK_STATES:
        return
    try:
        from cvat_ext.models import JobPipelineState

        jps = JobPipelineState.objects.filter(job_id=int(job_id)).first()
        if jps is None:
            return
        update_fields: list[str] = []
        if jps.work_state != raw_state:
            jps.work_state = raw_state
            update_fields.append("work_state")
        if raw_stage == "annotation" and jps.pipeline_step not in ("pre_qc", "annotator"):
            jps.pipeline_step = "annotator"
            update_fields.append("pipeline_step")
        elif raw_stage == "validation" and jps.pipeline_step != "l1_qc":
            jps.pipeline_step = "l1_qc"
            update_fields.append("pipeline_step")
        elif raw_stage == "l2_qc" and jps.pipeline_step != "l2_qc":
            jps.pipeline_step = "l2_qc"
            update_fields.append("pipeline_step")
        elif raw_stage == "acceptance":
            if raw_state == "completed" and jps.pipeline_step != "completed":
                jps.pipeline_step = "completed"
                update_fields.append("pipeline_step")
            elif raw_state != "completed" and jps.pipeline_step != "dept_head":
                jps.pipeline_step = "dept_head"
                update_fields.append("pipeline_step")
        if update_fields:
            jps.save(update_fields=[*update_fields, "updated_at"])
    except Exception:
        return
