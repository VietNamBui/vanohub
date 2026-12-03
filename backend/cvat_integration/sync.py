"""Đồng bộ cấu trúc và trạng thái từ CVAT về VanoHub.

ÁNH XẠ (chốt 2026-11-25) — xem thêm docstring của projects.models.Project:
    CVAT Organization → Project (model)   — "Organization" trên giao diện
    CVAT Project      → Dataset (model)   — "Project"
    CVAT Task         → Batch (model)     — "Task"
    CVAT Job          → Job               (chỉ job loại "annotation"; bỏ Ground Truth / consensus)
Project CVAT ngoài organization (Personal workspace) không đưa lên VanoHub.

Thành viên organization (đã liên kết VanoHub): Owner / Maintainer → PM; người khác → Annotator
(nếu chưa có vai trò nào). ĐỀ XUẤT: rời organization trên CVAT KHÔNG tự gỡ vai trò trên VanoHub.

Trạng thái job đi theo stage/state của CVAT và VanoHub tự chuyển stage khi một bước xong
(xem workflow.py). QC2 không còn tự tạo: job vào "Chờ QC2" chờ PM bấm Giao QC2.
"""

import contextlib
import threading
from datetime import datetime
from typing import Any

from django.db import transaction
from django.utils import timezone

from accounts.models import Role, RoleAssignment
from jobs.models import Job, JobStatus
from jobs.submissions import cvat_time, track_progress
from projects.models import ActivityLog, Batch, Dataset, Project

from . import auto_qc
from .assignee import push_assignees
from .client import CvatClient, CvatError
from .issues import sync_issues
from .membership import ensure_org_members
from .models import CvatAccount
from .workflow import apply_cvat_job, frame_count_of, lock_overdue_jobs

PM_ORG_ROLES = {"owner", "maintainer"}


def _user_id(obj):
    """ID user CVAT trong trường assignee/owner (CVAT trả object {"id", "username"} hoặc null)."""
    return (obj or {}).get("id")


def _cvat_assignee_id(cvat_job):
    return _user_id(cvat_job.get("assignee"))


def _linked_users():
    return {a.cvat_user_id: a.user for a in CvatAccount.objects.select_related("user")}


# ---------------------------------------------------------------- Organization


def sync_organizations(actor=None, client=None):
    """Tạo / cập nhật "Organization" VanoHub từ CVAT organization + gán vai trò theo thành viên.

    Chỉ tạo khi organization có ít nhất một Owner / Maintainer đã liên kết VanoHub (để có PM).
    """
    client = client or CvatClient()
    linked = _linked_users()
    created, updated, pm_added, members_added, waiting = [], [], [], [], []
    for org in client.list_organizations():
        memberships = [m for m in client.list_memberships(org["id"]) if m.get("is_active", True)]
        pms = [
            linked[_user_id(m.get("user"))]
            for m in memberships
            if m.get("role") in PM_ORG_ROLES and _user_id(m.get("user")) in linked
        ]
        project = Project.objects.filter(cvat_org_id=org["id"]).first()
        name = org.get("name") or org.get("slug")
        if project is None and not pms:
            waiting.append(
                {"cvat_org_id": org["id"], "name": name, "reason": "Chưa có Owner / Maintainer nào liên kết VanoHub"}
            )
            continue
        with transaction.atomic():
            if project is None:
                project = Project.objects.create(
                    name=name, cvat_org_id=org["id"], cvat_org_slug=org.get("slug", ""), created_by=actor
                )
                created.append(name)
            elif project.name != name or project.cvat_org_slug != org.get("slug", ""):
                project.name, project.cvat_org_slug = name, org.get("slug", "")
                project.save(update_fields=["name", "cvat_org_slug", "updated_at"])
                updated.append(name)
            for membership in memberships:
                user = linked.get(_user_id(membership.get("user")))
                if user is None:
                    continue
                if membership.get("role") in PM_ORG_ROLES:
                    _, added = RoleAssignment.objects.get_or_create(
                        user=user, role=Role.PROJECT_MANAGER, project=project, defaults={"granted_by": actor}
                    )
                    if added:
                        pm_added.append({"organization": name, "user": user.username})
                        ActivityLog.record(
                            project=project,
                            actor=actor,
                            action="project.assign_pm",
                            target=user,
                            note=f"Theo vai trò {membership['role']} trong CVAT organization",
                        )
                elif not RoleAssignment.objects.filter(user=user, project=project).exists():
                    RoleAssignment.objects.create(user=user, role=Role.ANNOTATOR, project=project, granted_by=actor)
                    members_added.append({"organization": name, "user": user.username})
        if project.cvat_synced_at is None:
            # Organization mới → kéo luôn project / task / job, PM không phải bấm thêm.
            with contextlib.suppress(CvatError):  # PM bấm "Đồng bộ CVAT" để thử lại
                sync_organization(project, actor, client=client)
    return {
        "created": created,
        "updated": updated,
        "pm_added": pm_added,
        "members_added": members_added,
        "waiting": waiting,
    }


def sync_organizations_quietly(actor=None):
    """Như sync_organizations nhưng không ném lỗi (dùng sau khi liên kết CVAT)."""
    try:
        return sync_organizations(actor)
    except CvatError as exc:
        return {"error": str(exc)}


# ---------------------------------------------------------------- Project / Task / Job


def _new_job(project, dataset, task, cvat_job, linked):
    return Job(
        project=project,
        dataset=dataset,
        batch=task,
        name=f"{task.name} · job {cvat_job['id']}",
        cvat_job_id=cvat_job["id"],
        cvat_task_id=task.cvat_task_id,
        cvat_start_frame=cvat_job.get("start_frame") or 0,
        annotator=linked.get(_cvat_assignee_id(cvat_job)),
        deadline=task.deadline,
        cvat_stage=cvat_job.get("stage", ""),
        cvat_state=cvat_job.get("state", ""),
        cvat_assignee_id=_cvat_assignee_id(cvat_job),
        frame_count=frame_count_of(cvat_job),
        status=JobStatus.PENDING_ANNOTATION,
        assigned_at=timezone.now() if linked.get(_cvat_assignee_id(cvat_job)) else None,
    )


def _sync_task_jobs(task, cvat_jobs, actor, client, linked, summary, count_objects=False, fetched_at=None):
    """fetched_at = lúc đọc danh sách job từ CVAT. Job VanoHub vừa đổi SAU lúc đó (vd. Anno bấm "Mở CVAT" / Nộp
    trong khi đồng bộ đang chạy) thì bỏ qua — dữ liệu CVAT vừa đọc đã cũ, ghi vào sẽ đè mất thay đổi mới."""
    project, dataset = task.project, task.dataset
    for cvat_job in cvat_jobs:
        if cvat_job.get("type", "annotation") != "annotation":
            continue  # bỏ Ground Truth / consensus job
        with transaction.atomic():  # khoá dòng job: chờ thao tác đang ghi job (nếu có) xong rồi mới xét
            _sync_one_job(task, project, dataset, cvat_job, actor, client, linked, summary, count_objects, fetched_at)


def _sync_one_job(task, project, dataset, cvat_job, actor, client, linked, summary, count_objects, fetched_at):
    job = (
        Job.objects.select_for_update(of=("self",)).filter(cvat_job_id=cvat_job["id"]).select_related("project").first()
    )
    if job is not None and fetched_at and job.updated_at > fetched_at:
        return  # VanoHub vừa đổi job này sau khi đọc CVAT → lần đồng bộ sau sẽ khớp lại
    if job is None:
        job = _new_job(project, dataset, task, cvat_job, linked)
        job.project = project
        job.save()
        apply_cvat_job(job, cvat_job, actor, client)
        track_progress(job, cvat_job, client)
        job.save()
        summary["jobs_created"] += 1
    elif job.batch_id == task.id:
        changed = apply_cvat_job(job, cvat_job, actor, client)
        changed |= track_progress(job, cvat_job, client)  # Anno vừa lưu trên CVAT → cập nhật sản lượng ngay
        if count_objects:
            count = client.count_job_objects(job.cvat_job_id)
            changed |= count != job.object_count
            job.object_count = count
        if changed:
            job.save()
            summary["jobs_updated"] += 1


def _push(jobs, client, summary):
    try:
        pushed = push_assignees(jobs, client)
        summary.update(
            assignees_pushed=pushed["pushed"], waiting_link=pushed["waiting"], membership_warnings=pushed["warnings"]
        )
    except CvatError as exc:  # đẩy assignee lỗi không làm hỏng kết quả đồng bộ
        summary.update(assignees_pushed=0, waiting_link=0, assignee_error=str(exc))


def sync_organization(project, actor, client=None, count_objects=False):
    """Đồng bộ một organization: CVAT project → Dataset, task → Batch, job → Job.

    Không bọc cả lượt trong một transaction: lượt đồng bộ có gọi CVAT để chuyển stage, lỗi giữa chừng
    thì phần đã lưu vẫn khớp với CVAT; lần sau đồng bộ tiếp phần còn lại.
    """
    if not project.cvat_org_id:
        raise CvatError("Organization này chưa gắn với CVAT organization.")
    client = client or CvatClient()
    linked = _linked_users()
    now = timezone.now()
    summary: dict[str, Any] = {
        "projects": 0,
        "projects_created": 0,
        "tasks": 0,
        "tasks_created": 0,
        "jobs_created": 0,
        "jobs_updated": 0,
    }

    for cvat_project in client.list_org_projects(project.cvat_org_id):
        summary["projects"] += 1
        dataset = Dataset.objects.filter(cvat_project_id=cvat_project["id"]).first()
        name = cvat_project.get("name") or f"Project {cvat_project['id']}"
        if dataset is None:
            dataset = Dataset.objects.create(
                project=project, name=name, cvat_project_id=cvat_project["id"], created_by=actor
            )
            summary["projects_created"] += 1
        elif dataset.project_id != project.id:
            continue  # project đã thuộc organization khác trên VanoHub → không động vào
        dataset.name = name

        for cvat_task in client.list_project_tasks(cvat_project["id"]):
            summary["tasks"] += 1
            task = Batch.objects.filter(cvat_task_id=cvat_task["id"]).first()
            task_name = cvat_task.get("name") or f"Task {cvat_task['id']}"
            if task is None:
                task = Batch.objects.create(
                    project=project, dataset=dataset, name=task_name, cvat_task_id=cvat_task["id"], created_by=actor
                )
                summary["tasks_created"] += 1
            elif task.project_id != project.id:
                continue
            task.name, task.dataset, task.last_synced_at = task_name, dataset, now
            task.project = project
            task.save()
            fetched_at = timezone.now()
            _sync_task_jobs(
                task, client.list_task_jobs(cvat_task["id"]), actor, client, linked, summary, count_objects, fetched_at
            )
        dataset.last_synced_at = now
        dataset.save()
    project.cvat_synced_at = now
    project.save(update_fields=["cvat_synced_at", "updated_at"])
    summary["jobs_locked"] = len(lock_overdue_jobs(project, actor))

    _push(
        project.jobs.filter(cvat_job_id__isnull=False).select_related(
            "project", "annotator__cvat_account", "qc1_reviewer__cvat_account"
        ),
        client,
        summary,
    )
    # Lưới an toàn: ai là thành viên organization trên VanoHub (đã liên kết CVAT) thì cũng là thành viên bên CVAT.
    members = ensure_org_members(project, client=client)
    summary.update(members_added=members["added"], member_warnings=members["warnings"])
    try:  # issue QC ghi trên CVAT → "Số lỗi sai" của Anno
        summary.update(sync_issues(project, client))
    except CvatError as exc:
        summary["issue_error"] = str(exc)
    summary["auto_qc_finished"] = auto_qc.poll(project, client, actor)
    return summary


def sync_batch(batch, actor, client=None, count_objects=False):
    """Đồng bộ toàn bộ annotation job của một Task (Batch) từ CVAT."""
    if not batch.cvat_task_id:
        return {"updated": 0, "total": 0}
    owned_client = None
    if client is None:
        owned_client = CvatClient()
        client = owned_client
    try:
        fetched_at = timezone.now()
        cvat_jobs = client.list_task_jobs(batch.cvat_task_id)
        annotation_jobs = [j for j in cvat_jobs if j.get("type", "annotation") == "annotation"]
        linked = _linked_users()
        summary: dict[str, Any] = {"jobs_created": 0, "jobs_updated": 0}
        _sync_task_jobs(
            batch, annotation_jobs, actor, client, linked, summary, count_objects=count_objects, fetched_at=fetched_at
        )
        batch.last_synced_at = timezone.now()
        batch.save(update_fields=["last_synced_at"])
        updated = summary["jobs_updated"] + summary["jobs_created"]
        if updated:
            _push(
                batch.jobs.filter(cvat_job_id__isnull=False).select_related(
                    "project", "annotator__cvat_account", "qc1_reviewer__cvat_account"
                ),
                client,
                summary,
            )
        auto_qc.poll(batch.project, client, actor)
        return {"updated": updated, "total": len(annotation_jobs)}
    finally:
        if owned_client is not None:
            owned_client.close()


def dataset_labels(dataset, client=None):
    """Bộ nhãn của một CVAT project (Dataset) — chỉ đọc."""
    client = client or CvatClient()
    return [
        {"id": label["id"], "name": label["name"], "color": label.get("color"), "type": label.get("type")}
        for label in client.list_project_labels(dataset.cvat_project_id)
    ]


# Đồng bộ đầy đủ (project / task / job + đẩy assignee) chậm (~4 giây) → giãn ra; trạng thái job thì đồng bộ
# nhanh bằng MỘT lệnh lấy mọi job của organization (~1 giây) mỗi lần mở trang, cách nhau tối thiểu vài giây.
SYNC_MIN_INTERVAL_SECONDS = 120
QUICK_SYNC_MIN_INTERVAL_SECONDS = 3


_sync_locks: dict[int, threading.Lock] = {}
_sync_locks_guard = threading.Lock()
_quick_synced_at: dict[int, datetime] = {}  # project.pk → lần đồng bộ nhanh gần nhất (trong tiến trình)


def sync_job_states(project, actor=None, client=None):
    """Đồng bộ nhanh: stage / state / assignee của mọi job trong organization bằng một lệnh CVAT.

    Chỉ cập nhật job đã có trên VanoHub; gặp job CVAT chưa biết (task / job mới) → trả về None để nơi gọi
    chạy đồng bộ đầy đủ. Job vừa đổi (Anno nộp xong…) được chuyển stage (workflow) và đẩy assignee ngay.
    """
    client = client or CvatClient()
    fetched_at = timezone.now()
    cvat_jobs = [
        j
        for j in client._get_all("jobs", {"org": project.cvat_org_slug})
        if j.get("type", "annotation") == "annotation"
    ]
    rows = Job.objects.filter(project=project, cvat_job_id__in=[j["id"] for j in cvat_jobs]).values_list(
        "cvat_job_id", "batch_id", "cvat_stage", "cvat_state", "cvat_assignee_id", "frame_count", "cvat_updated_at"
    )
    known = {r[0]: r[1] for r in rows}
    current = {r[0]: r[2:] for r in rows}
    if any(j["id"] not in known for j in cvat_jobs):
        return None
    # Chỉ xử lý job khác CVAT (so nhanh stage / state / assignee / số frame / lần lưu cuối) — phần lớn job không đổi.
    # updated_date đổi = vừa có người lưu annotation → đếm lại object để sản lượng cập nhật trong lúc làm.
    cvat_jobs = [
        j
        for j in cvat_jobs
        if current[j["id"]]
        != (
            j.get("stage", ""),
            j.get("state", ""),
            _cvat_assignee_id(j),
            frame_count_of(j),
            cvat_time(j) if "updated_date" in j else current[j["id"]][-1],
        )
    ]
    tasks = {
        t.pk: t for t in Batch.objects.filter(pk__in=list(set(known.values()))).select_related("project", "dataset")
    }
    linked = _linked_users()
    summary: dict[str, Any] = {"jobs_created": 0, "jobs_updated": 0}
    changed = []
    for cvat_job in cvat_jobs:
        task = tasks[known[cvat_job["id"]]]
        before = summary["jobs_updated"]
        with transaction.atomic():
            _sync_one_job(task, project, task.dataset, cvat_job, actor, client, linked, summary, False, fetched_at)
        if summary["jobs_updated"] > before:
            changed.append(cvat_job["id"])
    summary["auto_qc_finished"] = auto_qc.poll(project, client, actor)  # Auto QC xong → trả Anno / giao QC1
    if changed:  # người giữ job đổi theo bước mới (vd. Anno xong → QC1) + đồng bộ issue mới nhất
        _push(
            Job.objects.filter(cvat_job_id__in=changed).select_related(
                "project", "annotator__cvat_account", "qc1_reviewer__cvat_account"
            ),
            client,
            summary,
        )
        try:
            summary.update(sync_issues(project, client))
        except CvatError as exc:
            summary["issue_error"] = str(exc)
    return summary


def sync_if_stale(project, actor=None):
    """Gọi trước khi trả danh sách job/task để trạng thái khớp CVAT mà không gọi CVAT ở mọi request:
    - đồng bộ đầy đủ nếu lần trước đã cũ (> 2 phút) hoặc CVAT có job / task mới;
    - còn lại đồng bộ nhanh trạng thái job (tối thiểu 3 giây một lần).
    Lỗi CVAT → bỏ qua, dùng dữ liệu đang có.

    Một trang thường gọi vài API cùng lúc: chỉ request đầu tiên đồng bộ, các request khác chờ nó xong
    rồi dùng kết quả (không đồng bộ lặp lại)."""
    if not project.cvat_org_id:
        return None
    with _sync_locks_guard:
        lock = _sync_locks.setdefault(project.pk, threading.Lock())
    with lock:
        project.refresh_from_db(fields=["cvat_synced_at", "cvat_org_slug"])
        now = timezone.now()
        last = project.cvat_synced_at
        try:
            if not last or (now - last).total_seconds() >= SYNC_MIN_INTERVAL_SECONDS or not project.cvat_org_slug:
                result = sync_organization(project, actor)
                _quick_synced_at[project.pk] = timezone.now()
                return result
            quick = _quick_synced_at.get(project.pk)
            if quick and (now - quick).total_seconds() < QUICK_SYNC_MIN_INTERVAL_SECONDS:
                return None
            _quick_synced_at[project.pk] = now
            result = sync_job_states(project, actor)
            if result is None:  # CVAT có job / task mới → đồng bộ đầy đủ
                result = sync_organization(project, actor)
            return result
        except CvatError:
            return None
