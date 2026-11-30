"""Organization-level CVAT synchronization (organizations, projects, tasks, and jobs)."""

from __future__ import annotations

import math
import time
from contextlib import suppress
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from accounts.models import Role, RoleAssignment, User
from jobs.models import Job, JobStatus
from projects.models import ActivityLog, Batch, Dataset, DataStatus, Project
from quality.issues import CvatIssueSnapshot
from quality.models import seed_default_error_categories

from ..assignee import _close_quietly, pending_samples_prefetch, push_assignees
from ..client import CvatClient, CvatError, CvatNotFoundError
from .common import (
    _DEFAULT_SYNC_TIMEOUT_SECONDS,
    _SYNC_ORG_LOCK_NS,
    _SYNC_ORGS_LOCK_NS,
    PM_ORG_ROLES,
    _is_annotation_job,
    _linked_users,
    _mark_batch_source_missing,
    _maybe_notify_batch_ready_for_qc2,
    _parse_job,
    _RemoteJobEntry,
    _RemoteProjectEntry,
    _RemoteTaskEntry,
    _sync_pkg,
    _user_id,
)
from .objects import _count_job_objects_safe, _prefetch_job_issues, _should_prefetch_issues, _sync_checked_sample_counts
from .state import _sync_single_remote_job


def _assign_org_member_roles(
    *,
    project: Project,
    org_name: str,
    memberships: list[dict[str, Any]],
    linked: dict[int, User],
    auth_actor: User | None,
    pm_added: list[dict[str, Any]],
    pm_removed: list[dict[str, Any]],
    members_added: list[dict[str, Any]],
) -> None:
    """Reconcile PM/Annotator RoleAssignments with CVAT org memberships, revoking stale CVAT-managed PMs."""
    active_pm_user_ids: set[int] = set()
    for membership in memberships:
        uid = _user_id(membership.get("user"))
        user = linked.get(uid) if uid is not None else None
        if user is None:
            continue
        if membership.get("role") in PM_ORG_ROLES:
            active_pm_user_ids.add(user.pk)
            try:
                with transaction.atomic():
                    _, added = RoleAssignment.objects.get_or_create(
                        user=user,
                        role=Role.PROJECT_MANAGER,
                        project=project,
                        defaults={"granted_by": auth_actor, "is_cvat_managed": True},
                    )
            except IntegrityError:
                added = False
            if added:
                pm_added.append({"organization": org_name, "organization_id": project.pk, "user": user.username})
                ActivityLog.record(
                    project=project,
                    actor=auth_actor,
                    action="project.assign_pm",
                    target=user,
                    note=f"Theo vai trò {membership['role']} trong CVAT organization",
                )
        elif not RoleAssignment.objects.filter(user=user, project=project).exists():
            try:
                with transaction.atomic():
                    _, added = RoleAssignment.objects.get_or_create(
                        user=user,
                        role=Role.ANNOTATOR,
                        project=project,
                        defaults={"granted_by": auth_actor},
                    )
            except IntegrityError:
                added = False
            if added:
                members_added.append({"organization": org_name, "organization_id": project.pk, "user": user.username})

    stale_pms = list(
        RoleAssignment.objects.select_for_update(of=("self",))
        .select_related("user")
        .filter(project=project, role=Role.PROJECT_MANAGER, is_cvat_managed=True)
        .exclude(user_id__in=active_pm_user_ids)
        .order_by("id")
    )
    if stale_pms:
        revoked_user_ids = sorted({ra.user_id for ra in stale_pms})
        RoleAssignment.objects.filter(pk__in=[ra.pk for ra in stale_pms]).delete()
        User.objects.filter(pk__in=revoked_user_ids).update(token_version=F("token_version") + 1)
        for ra in stale_pms:
            pm_removed.append({"organization": org_name, "organization_id": project.pk, "user": ra.user.username})
            ActivityLog.record(
                project=project,
                actor=auth_actor,
                action="member.remove_role",
                target=ra.user,
                before={"role": Role.PROJECT_MANAGER},
                note="Thu hồi PM do không còn là Owner / Maintainer trên CVAT organization",
            )


def _ensure_self_annotator_on_existing_org(
    *,
    cvat_org_id: int,
    target_user: User | None,
    auth_actor: User | None,
    members_added: list[dict[str, Any]],
) -> None:
    """Ensure only target_user's own Role.ANNOTATOR on an existing VanoHub Project without mutating org state."""
    if target_user is None or not target_user.is_active:
        return
    with transaction.atomic():
        project = Project.objects.filter(cvat_org_id=cvat_org_id).first()
        if project is None or RoleAssignment.objects.filter(user=target_user, project=project).exists():
            return
        try:
            with transaction.atomic():
                _, added = RoleAssignment.objects.get_or_create(
                    user=target_user,
                    role=Role.ANNOTATOR,
                    project=project,
                    defaults={"granted_by": auth_actor},
                )
        except IntegrityError:
            added = False
        if added:
            members_added.append(
                {"organization": project.name, "organization_id": project.pk, "user": target_user.username}
            )


def sync_organizations(
    actor: Any = None,
    client: Any = None,
    *,
    only_cvat_user_id: int | None = None,
    require_pm_role: bool = False,
) -> dict[str, Any]:
    """Tạo / cập nhật "Organization" VanoHub từ CVAT organization + gán vai trò theo thành viên.

    Chỉ tạo khi organization có ít nhất một Owner / Maintainer đã liên kết VanoHub (để có PM).
    Khi đặt `only_cvat_user_id`:
    - `require_pm_role=True`: chỉ đồng bộ organization mà user đó giữ vai trò Owner / Maintainer.
    - `require_pm_role=False`: đồng bộ đầy đủ với org mà user là Owner / Maintainer; với org mà user
      chỉ là thành viên thường (worker/supervisor), chỉ cấp `Role.ANNOTATOR` cho chính họ trên Project đã tồn tại.
    """
    pkg = _sync_pkg()
    lock_key = only_cvat_user_id or 0
    if not pkg._try_advisory_lock(_SYNC_ORGS_LOCK_NS, lock_key):
        raise ValidationError({"detail": "Đang đồng bộ danh sách organization từ CVAT, vui lòng đợi giây lát."})

    owned_client: Any = None
    try:
        if client is None:
            owned_client = pkg.CvatClient()
            client = owned_client
        linked = _linked_users()
        auth_actor = actor if actor and getattr(actor, "is_authenticated", False) else None
        created: list[str] = []
        created_ids: list[int] = []
        updated: list[str] = []
        updated_ids: list[int] = []
        pm_added: list[dict[str, Any]] = []
        pm_removed: list[dict[str, Any]] = []
        members_added: list[dict[str, Any]] = []
        waiting: list[dict[str, Any]] = []

        for org in client.list_organizations():
            memberships = [m for m in client.list_memberships(org["id"]) if m.get("is_active", True)]
            if only_cvat_user_id is not None:
                user_memberships = [m for m in memberships if _user_id(m.get("user")) == only_cvat_user_id]
                if not user_memberships:
                    continue
                if not any(m.get("role") in PM_ORG_ROLES for m in user_memberships):
                    if not require_pm_role:
                        _ensure_self_annotator_on_existing_org(
                            cvat_org_id=org["id"],
                            target_user=linked.get(only_cvat_user_id),
                            auth_actor=auth_actor,
                            members_added=members_added,
                        )
                    continue
            pms = [
                linked[uid]
                for m in memberships
                if m.get("role") in PM_ORG_ROLES and (uid := _user_id(m.get("user"))) is not None and uid in linked
            ]
            name = org.get("name") or org.get("slug") or f"Org #{org['id']}"
            slug = org.get("slug", "")
            with transaction.atomic():
                project = Project.objects.select_for_update().filter(cvat_org_id=org["id"]).first()
                if project is None and not pms:
                    waiting.append(
                        {
                            "cvat_org_id": org["id"],
                            "name": name,
                            "reason": "Chưa có Owner / Maintainer nào liên kết VanoHub",
                        }
                    )
                    continue
                if project is None:
                    try:
                        with transaction.atomic():
                            project = Project.objects.create(
                                name=name,
                                cvat_org_id=org["id"],
                                cvat_org_slug=slug,
                                created_by=auth_actor,
                            )
                            created.append(name)
                            created_ids.append(project.pk)
                    except IntegrityError:
                        project = Project.objects.select_for_update().get(cvat_org_id=org["id"])
                if project.pk not in created_ids and (project.name != name or project.cvat_org_slug != slug):
                    project.name = name
                    project.cvat_org_slug = slug
                    project.save(update_fields=["name", "cvat_org_slug", "updated_at"])
                    updated.append(name)
                    updated_ids.append(project.pk)
                seed_default_error_categories(project)
                _assign_org_member_roles(
                    project=project,
                    org_name=name,
                    memberships=memberships,
                    linked=linked,
                    auth_actor=auth_actor,
                    pm_added=pm_added,
                    pm_removed=pm_removed,
                    members_added=members_added,
                )
            if project.cvat_synced_at is None:
                # Organization mới → kéo luôn project / task / job (mở client theo organization cho CvatClient thật).
                with suppress(CvatError, ValidationError):
                    sync_organization(
                        project,
                        actor,
                        client=None if isinstance(client, CvatClient) else client,
                        cooldown_seconds=0,
                    )
        return {
            "created": created,
            "created_ids": created_ids,
            "updated": updated,
            "updated_ids": updated_ids,
            "pm_added": pm_added,
            "pm_removed": pm_removed,
            "members_added": members_added,
            "waiting": waiting,
        }
    finally:
        if owned_client is not None:
            _close_quietly(owned_client)
        pkg._release_advisory_lock(_SYNC_ORGS_LOCK_NS, lock_key)


def sync_organizations_quietly(
    actor: Any = None,
    *,
    only_cvat_user_id: int | None = None,
    require_pm_role: bool = False,
) -> dict[str, Any]:
    """Như sync_organizations nhưng không ném lỗi (dùng sau khi liên kết CVAT)."""
    try:
        return sync_organizations(
            actor,
            only_cvat_user_id=only_cvat_user_id,
            require_pm_role=require_pm_role,
        )
    except (CvatError, ValidationError) as exc:
        return {"error": str(exc)}


def _fetch_remote_org_tree(
    project: Project,
    client: Any,
    *,
    count_objects: bool = False,
    timeout_seconds: float | None = None,
    prefetched_contexts: dict[int, tuple[Any, Any]] | None = None,
) -> list[_RemoteProjectEntry]:
    """Kéo toàn bộ dữ liệu project/task/job (+ object_count) từ CVAT NGOÀI transaction DB.

    Lỗi 404 (`CvatNotFoundError`) ở từng project/task/job được ghi nhận cục bộ để đánh dấu
    `source_missing=True` mà không làm gián đoạn phần còn lại của organization.
    """
    sync_deadline = (
        float(timeout_seconds)
        if timeout_seconds is not None
        else float(getattr(settings, "CVAT_SYNC_TIMEOUT_SECONDS", _DEFAULT_SYNC_TIMEOUT_SECONDS))
    )
    started = time.monotonic()

    def _check_deadline() -> None:
        if sync_deadline > 0 and (time.monotonic() - started) >= sync_deadline:
            raise CvatError("Quá thời gian đồng bộ dữ liệu từ CVAT — thử lại sau hoặc tắt đếm object.")

    _check_deadline()
    cvat_projects = client.list_org_projects(project.cvat_org_id)
    issue_gate = bool(project.issue_gate_enabled)
    pending_count_cvat_ids = set(
        project.jobs.filter(count_sync_pending=True, cvat_job_id__isnull=False).values_list("cvat_job_id", flat=True)
    )
    existing_jobs_by_cvat = (
        {
            j.cvat_job_id: j
            for j in project.jobs.select_related("project", "batch", "dataset").filter(cvat_job_id__isnull=False)
            if j.cvat_job_id is not None
        }
        if issue_gate
        else {}
    )
    foreign_project_ids = set(
        Dataset.objects.filter(cvat_project_id__in=[p["id"] for p in cvat_projects])
        .exclude(project=project)
        .values_list("cvat_project_id", flat=True)
    )
    remote_projects: list[_RemoteProjectEntry] = []
    for cvat_project in cvat_projects:
        _check_deadline()
        if cvat_project["id"] in foreign_project_ids:
            remote_projects.append(_RemoteProjectEntry(raw=cvat_project, skipped_foreign=True))
            continue
        try:
            cvat_tasks = client.list_project_tasks(cvat_project["id"])
        except CvatNotFoundError:
            remote_projects.append(_RemoteProjectEntry(raw=cvat_project, missing=True))
            continue
        foreign_task_ids = set(
            Batch.objects.filter(cvat_task_id__in=[t["id"] for t in cvat_tasks])
            .exclude(project=project)
            .values_list("cvat_task_id", flat=True)
        )
        remote_tasks: list[_RemoteTaskEntry] = []
        for cvat_task in cvat_tasks:
            _check_deadline()
            if cvat_task["id"] in foreign_task_ids:
                remote_tasks.append(_RemoteTaskEntry(raw=cvat_task, skipped_foreign=True))
                continue
            try:
                raw_jobs = client.list_task_jobs(cvat_task["id"])
            except CvatNotFoundError as exc:
                remote_tasks.append(_RemoteTaskEntry(raw=cvat_task, missing_error=str(exc)))
                continue
            remote_jobs: list[_RemoteJobEntry] = []
            for raw_job in raw_jobs:
                cvat_job = _parse_job(raw_job)
                if not _is_annotation_job(cvat_job):
                    continue  # bỏ Ground Truth / consensus job
                obj_count: int | None = None
                if count_objects or cvat_job.id in pending_count_cvat_ids:
                    _check_deadline()
                    try:
                        obj_count = _count_job_objects_safe(
                            client,
                            cvat_job,
                            prefetched_contexts=prefetched_contexts,
                        )
                    except CvatNotFoundError:
                        remote_jobs.append(_RemoteJobEntry(payload=cvat_job, missing=True))
                        continue
                issue_snap: CvatIssueSnapshot | None = None
                issue_err: str | None = None
                if issue_gate and _should_prefetch_issues(cvat_job, existing_jobs_by_cvat.get(cvat_job.id)):
                    _check_deadline()
                    issue_snap, issue_err = _prefetch_job_issues(
                        cvat_job,
                        client,
                        started=started,
                        sync_deadline=sync_deadline,
                    )
                job_meta = (
                    prefetched_contexts.get(cvat_job.id, (None, None))[1]
                    if prefetched_contexts is not None
                    else None
                )
                remote_jobs.append(
                    _RemoteJobEntry(
                        payload=cvat_job,
                        object_count=obj_count,
                        job_meta=job_meta,
                        issue_snapshot=issue_snap,
                        issue_fetch_error=issue_err,
                    )
                )
            remote_tasks.append(_RemoteTaskEntry(raw=cvat_task, jobs=remote_jobs))
        remote_projects.append(_RemoteProjectEntry(raw=cvat_project, tasks=remote_tasks))
    return remote_projects


def _upsert_org_dataset(
    project: Project,
    cvat_project: dict[str, Any],
    auth_actor: User | None,
) -> tuple[Dataset | None, bool]:
    """Get or create locked Dataset for remote CVAT project. Returns `(dataset, created)`."""
    dataset = Dataset.objects.select_for_update(of=("self",)).filter(cvat_project_id=cvat_project["id"]).first()
    name = (cvat_project.get("name") or f"Project {cvat_project['id']}")[:200]
    created = False
    if dataset is None:
        try:
            with transaction.atomic():
                dataset = Dataset.objects.create(
                    project=project,
                    name=name,
                    cvat_project_id=cvat_project["id"],
                    created_by=auth_actor,
                )
                created = True
        except IntegrityError:
            dataset = Dataset.objects.select_for_update(of=("self",)).filter(cvat_project_id=cvat_project["id"]).first()
            if dataset is None or dataset.project_id != project.id:
                return None, False
    elif dataset.project_id != project.id:
        return None, False

    if dataset.status == DataStatus.ACTIVE and not created and dataset.name != name:
        dataset.name = name
        dataset.save(update_fields=["name"])
    return dataset, created


def _upsert_org_batch(
    project: Project,
    dataset: Dataset,
    cvat_task: dict[str, Any],
    *,
    dataset_active: bool,
    auth_actor: User | None,
    now: Any,
) -> tuple[Batch | None, bool, bool, int]:
    """Get or create locked Batch for remote CVAT task.

    Returns `(batch, created, batch_frozen, prev_dataset_id)`.
    """
    cvat_task_id = cvat_task["id"]
    task = (
        Batch.objects.select_for_update(of=("self",))
        .select_related("dataset")
        .filter(project=project, cvat_task_id=cvat_task_id)
        .first()
    )
    task_name = (cvat_task.get("name") or f"Task {cvat_task_id}")[:200]
    created = False
    if task is None:
        if not dataset_active:
            return None, False, True, dataset.id
        try:
            with transaction.atomic():
                task = Batch.objects.create(
                    project=project,
                    dataset=dataset,
                    name=task_name,
                    cvat_task_id=cvat_task_id,
                    created_by=auth_actor,
                )
                created = True
        except IntegrityError:
            task = (
                Batch.objects.select_for_update(of=("self",))
                .select_related("dataset")
                .filter(cvat_task_id=cvat_task_id)
                .first()
            )
            if task is None or task.project_id != project.id:
                return None, False, True, dataset.id
    elif task.project_id != project.id:
        return None, False, True, dataset.id

    batch_frozen = (
        task.status != DataStatus.ACTIVE or not dataset_active or task.dataset.status != DataStatus.ACTIVE
    )
    prev_dataset_id = task.dataset_id
    if not batch_frozen:
        task.name = task_name
        task.dataset = dataset
        task.source_missing = False
        task.last_synced_at = now
        task.last_sync_status = Batch.SyncStatus.OK
        task.last_sync_error = ""
        task.save(
            update_fields=[
                "name",
                "dataset",
                "source_missing",
                "last_synced_at",
                "last_sync_status",
                "last_sync_error",
            ]
        )
    return task, created, batch_frozen, prev_dataset_id


def _sync_org_remote_task(
    *,
    project: Project,
    dataset: Dataset,
    dataset_active: bool,
    remote_task: _RemoteTaskEntry,
    actor: Any,
    auth_actor: User | None,
    linked: dict[int, User],
    annotator_ids: set[int],
    now: Any,
    summary: dict[str, Any],
    seen_task_ids: set[int],
    handled_missing_task_ids: set[int],
    assignee_ctx: Any = None,
) -> None:
    """Reconcile a single remote CVAT task and all of its jobs inside sync_organization transaction."""
    cvat_task = remote_task.raw
    cvat_task_id = cvat_task["id"]
    if remote_task.missing_error is not None:
        handled_missing_task_ids.add(cvat_task_id)
        missing_batch = (
            Batch.objects.select_for_update(of=("self",))
            .select_related("dataset")
            .filter(project=project, cvat_task_id=cvat_task_id)
            .first()
        )
        if missing_batch is not None:
            summary["jobs_updated"] += _mark_batch_source_missing(
                missing_batch, now=now, error_msg=remote_task.missing_error
            )
        return

    seen_task_ids.add(cvat_task_id)
    task, task_created, batch_frozen, prev_dataset_id = _upsert_org_batch(
        project, dataset, cvat_task, dataset_active=dataset_active, auth_actor=auth_actor, now=now
    )
    if task is None:
        return
    if task_created:
        summary["tasks_created"] += 1

    remote_cvat_job_ids = [rj.payload.id for rj in remote_task.jobs]
    # Khoá toàn bộ job của task (cả hiện diện lẫn không còn trên CVAT) theo thứ tự id tăng dần trước khi cập nhật.
    locked_task_jobs = list(
        Job.objects.select_for_update(of=("self",))
        .select_related("project", "batch", "dataset", "annotator", "qc1_reviewer")
        .filter(project=project)
        .filter(Q(batch=task) | Q(cvat_job_id__in=remote_cvat_job_ids))
        .order_by("id")
    )
    locked_jobs = {j.cvat_job_id: j for j in locked_task_jobs if j.cvat_job_id is not None}
    if not batch_frozen and prev_dataset_id != dataset.id:
        reparent_ids = [j.pk for j in locked_task_jobs if j.batch_id == task.id and j.dataset_id != dataset.id]
        if reparent_ids:
            Job.objects.filter(pk__in=reparent_ids).update(dataset=dataset)
            for j in locked_task_jobs:
                if j.pk in reparent_ids:
                    j.dataset = dataset

    seen_job_ids: set[int] = set()
    qc1_passed_entered = False
    for remote_job in remote_task.jobs:
        cvat_job = remote_job.payload
        if remote_job.missing:
            missing_job = locked_jobs.get(cvat_job.id)
            if (
                missing_job is not None
                and missing_job.batch_id == task.id
                and not missing_job.source_missing
                and not missing_job.is_locked
                and missing_job.status != JobStatus.DELIVERED
                and not batch_frozen
            ):
                missing_job.source_missing = True
                missing_job.save(update_fields=["source_missing", "updated_at"])
                summary["jobs_updated"] += 1
            continue

        seen_job_ids.add(cvat_job.id)
        created_one, updated_one, entered_qc1 = _sync_single_remote_job(
            project=project,
            dataset=dataset,
            batch=task,
            cvat_job=cvat_job,
            existing_job=locked_jobs.get(cvat_job.id),
            linked=linked,
            annotator_ids=annotator_ids,
            state_actor=actor,
            create_log_actor=None,
            create_note="Nhập từ CVAT (đồng bộ organization)",
            object_count=remote_job.object_count,
            job_meta=remote_job.job_meta,
            issue_snapshot=remote_job.issue_snapshot,
            issue_fetch_error=remote_job.issue_fetch_error,
            skip_create_if_frozen=batch_frozen,
            ensure_qc2_even_if_foreign=True,
            scope_retry_to_project=True,
            assignee_ctx=assignee_ctx,
        )
        if created_one:
            summary["jobs_created"] += 1
        if updated_one:
            summary["jobs_updated"] += 1
        if entered_qc1:
            qc1_passed_entered = True

    if qc1_passed_entered and not batch_frozen:
        _maybe_notify_batch_ready_for_qc2(project, task, actor=actor)

    if not batch_frozen:
        # Các job của task này không còn xuất hiện trên CVAT (đã khoá ở bước trên) → source_missing=True.
        for absent_job in locked_task_jobs:
            if (
                absent_job.batch_id == task.id
                and absent_job.cvat_job_id is not None
                and absent_job.cvat_job_id not in seen_job_ids
                and not absent_job.source_missing
                and not absent_job.is_locked
                and absent_job.status != JobStatus.DELIVERED
            ):
                absent_job.source_missing = True
                absent_job.save(update_fields=["source_missing", "updated_at"])
                summary["jobs_updated"] += 1


def sync_organization(
    project: Project,
    actor: Any,
    client: Any = None,
    count_objects: bool = False,
    *,
    cooldown_seconds: int | None = None,
    timeout_seconds: float | None = None,
) -> dict[str, Any]:
    """Đồng bộ một organization: CVAT project → Dataset, task → Batch, job → Job."""
    if not project.cvat_org_id:
        raise CvatError("Organization này chưa gắn với CVAT organization.")
    pkg = _sync_pkg()
    if not pkg._try_advisory_lock(_SYNC_ORG_LOCK_NS, project.pk):
        raise ValidationError({"detail": "Organization này đang được đồng bộ từ CVAT, vui lòng đợi giây lát."})

    owned_client: Any = None
    try:
        cooldown = (
            int(getattr(settings, "CVAT_SYNC_COOLDOWN_SECONDS", 10))
            if cooldown_seconds is None
            else cooldown_seconds
        )
        if cooldown > 0:
            last_synced = Project.objects.filter(pk=project.pk).values_list("cvat_synced_at", flat=True).first()
            if last_synced is not None:
                elapsed = (timezone.now() - last_synced).total_seconds()
                if elapsed < cooldown:
                    wait_secs = max(1, math.ceil(cooldown - elapsed))
                    raise ValidationError(
                        {"detail": f"Vui lòng đợi {wait_secs} giây trước khi đồng bộ lại organization này."}
                    )

        if client is None:
            owned_client = pkg.CvatClient(organization=project.cvat_org_slug or None)
            client = owned_client
        prefetched_contexts: dict[int, tuple[Any, Any]] = {}
        remote_projects = _fetch_remote_org_tree(
            project,
            client,
            count_objects=count_objects,
            timeout_seconds=timeout_seconds,
            prefetched_contexts=prefetched_contexts,
        )
        linked = _linked_users()
        from .assignment import build_assignee_sync_context

        assignee_ctx = build_assignee_sync_context(project)
        annotator_ids = set(
            RoleAssignment.objects.filter(project=project, role=Role.ANNOTATOR).values_list("user_id", flat=True)
        )
        auth_actor = actor if actor and getattr(actor, "is_authenticated", False) else None
        now = timezone.now()
        summary: dict[str, Any] = {
            "projects": 0,
            "projects_created": 0,
            "tasks": 0,
            "tasks_created": 0,
            "jobs_created": 0,
            "jobs_updated": 0,
        }
        seen_task_ids: set[int] = set()
        handled_missing_task_ids: set[int] = set()

        for remote_project in sorted(remote_projects, key=lambda p: p.raw["id"]):
            summary["projects"] += 1
            if remote_project.skipped_foreign or remote_project.missing:
                continue
            with transaction.atomic():
                dataset, ds_created = _upsert_org_dataset(project, remote_project.raw, auth_actor)
            if dataset is None:
                continue
            if ds_created:
                summary["projects_created"] += 1

            for remote_task in sorted(remote_project.tasks, key=lambda t: t.raw["id"]):
                summary["tasks"] += 1
                if remote_task.skipped_foreign:
                    continue
                with transaction.atomic():
                    locked_dataset = Dataset.objects.select_for_update(of=("self",)).filter(pk=dataset.pk).first()
                    if locked_dataset is None:
                        continue
                    _sync_org_remote_task(
                        project=project,
                        dataset=locked_dataset,
                        dataset_active=locked_dataset.status == DataStatus.ACTIVE,
                        remote_task=remote_task,
                        actor=actor,
                        auth_actor=auth_actor,
                        linked=linked,
                        annotator_ids=annotator_ids,
                        now=now,
                        summary=summary,
                        seen_task_ids=seen_task_ids,
                        handled_missing_task_ids=handled_missing_task_ids,
                        assignee_ctx=assignee_ctx,
                    )

            with transaction.atomic():
                locked_dataset = Dataset.objects.select_for_update(of=("self",)).filter(pk=dataset.pk).first()
                if locked_dataset is not None and locked_dataset.status == DataStatus.ACTIVE:
                    locked_dataset.last_synced_at = now
                    locked_dataset.save(update_fields=["last_synced_at"])

        with transaction.atomic():
            # Các task đã gắn CVAT của organization này nhưng không còn tồn tại trên CVAT → đánh dấu source_missing=True.
            absent_batches = (
                project.batches.select_for_update(of=("self",))
                .select_related("dataset")
                .filter(cvat_task_id__isnull=False)
                .exclude(status=DataStatus.DELIVERED)
                .exclude(cvat_task_id__in=seen_task_ids | handled_missing_task_ids)
                .order_by("id")
            )
            for absent_batch in absent_batches:
                summary["jobs_updated"] += _mark_batch_source_missing(
                    absent_batch,
                    now=now,
                    error_msg="CVAT task không còn tồn tại ở lần đồng bộ gần nhất.",
                )

            project.cvat_synced_at = now
            project.save(update_fields=["cvat_synced_at", "updated_at"])

        from ..workflow import lock_overdue_jobs

        summary["jobs_locked"] = len(lock_overdue_jobs(project, actor))
        summary["assignees_adopted"] = assignee_ctx.adopted_count
        summary["preserved_unlinked_assignees"] = len(assignee_ctx.preserved_unlinked_job_ids)
        summary["assignee_conflicts"] = assignee_ctx.conflicts

        if project.auto_assign_on_sync:
            from jobs.auto_assign import smart_auto_assign

            ann_auto = smart_auto_assign(
                project,
                stage="annotation",
                actor=None,
                note="Tự động phân bổ sau đồng bộ organization CVAT",
                push_cvat=False,
            )
            qc1_auto = smart_auto_assign(
                project,
                stage="qc1",
                actor=None,
                note="Tự động phân bổ QC1 sau đồng bộ organization CVAT",
                push_cvat=False,
            )
            summary["auto_assigned_annotation"] = ann_auto["assigned_count"]
            summary["auto_assigned_qc1"] = qc1_auto["assigned_count"]

        if count_objects:
            org_cvat_jobs = {
                rj.payload.id: rj.payload
                for rp in remote_projects
                for rt in rp.tasks
                for rj in rt.jobs
                if not rj.missing
            }
            _sync_checked_sample_counts(
                client,
                org_cvat_jobs,
                project=project,
                prefetched_contexts=prefetched_contexts,
            )

        jobs = (
            project.jobs.filter(cvat_job_id__isnull=False)
            .exclude(pk__in=assignee_ctx.preserved_unlinked_job_ids)
            .select_related("project", "annotator__cvat_account", "qc1_reviewer__cvat_account")
            .prefetch_related(pending_samples_prefetch())
        )
        pushed = push_assignees(jobs, client, raise_on_error=False)
        summary.update(
            assignees_pushed=pushed["pushed"],
            waiting_link=pushed["waiting"],
            membership_warnings=pushed["warnings"],
        )
        if pushed.get("errors"):
            summary["assignee_error"] = "; ".join(pushed["errors"])
        return summary
    finally:
        if owned_client is not None:
            _close_quietly(owned_client)
        pkg._release_advisory_lock(_SYNC_ORG_LOCK_NS, project.pk)
