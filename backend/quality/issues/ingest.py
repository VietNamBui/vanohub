"""CVAT issue snapshot ingestion, envelope tamper defenses, and lifecycle comment sync."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import datetime
from typing import Any

from django.db import transaction
from rest_framework.exceptions import NotFound, ValidationError

from accounts.models import Role, User
from cvat_integration.assignee import _close_quietly, _release_advisory_lock, _try_advisory_lock
from cvat_integration.client import CvatClient, CvatError
from cvat_integration.models import CvatAccount
from cvat_integration.schemas import CvatCommentPayload, CvatIssuePayload
from jobs.models import ACTIVE_ANNOTATOR_STATUSES, Job, JobStatus
from projects.models import ActivityLog, EscalationPolicy, Project

from ..issue_envelope import (
    DISPUTE_WORD_RE,
    SEV_RANK,
    decode_3d_position,
    parse_envelope,
    should_skip_preqc,
)
from ..models import JobIssue
from ..qc2 import get_stage_history
from .common import (
    _ISSUE_IMPORT_LOCK_NS,
    _ensure_editable,
    _lock_job,
    _pin_pm_issue_notification,
    _preload_project_roles,
    _unpin_issue_notifications,
    _user_roles,
)
from .fetch import CvatIssueSnapshot, fetch_cvat_issue_snapshot
from .gates import _can_actor_apply_qc_comment, _evaluate_issue_authority
from .lifecycle import _create_or_link_dispute_request


def _pin_clarification_notification(
    project: Project,
    job: Job,
    issue: JobIssue,
    ci: CvatIssuePayload,
    env: dict[str, Any],
) -> None:
    _pin_pm_issue_notification(
        project,
        job,
        issue,
        title=f"Yêu cầu làm rõ nhãn ({env['eff_code']}) · {job.name}",
        body=env["clean_message"] or f"Issue #{ci.id} tại frame {ci.frame} cần PM phán quyết.",
    )


def _create_job_issue_from_cvat(
    job: Job,
    project: Project,
    ci: CvatIssuePayload,
    first_c: CvatCommentPayload | None,
    c_list: list[CvatCommentPayload],
    env: dict[str, Any],
    fp: str,
    fetched_at: datetime,
    cvat_user_map: dict[int, User],
    stage_history: tuple[set[int], set[int], set[int]],
    roles_by_user: dict[int, set[Role]],
) -> JobIssue | None:
    """Create a JobIssue row from a newly observed CVAT issue unless skipped pre-QC."""
    if should_skip_preqc(env):
        return None
    _, qc1_ids, qc2_ids = stage_history
    pos, tid, sid = decode_3d_position(ci.position)
    is_clar = env["eff_code"] in ("CLS-UNK", "CLS-UNCL")
    owner_cvat_id = ci.owner.id if ci.owner else None
    author_user, author_stage, auth_status = _evaluate_issue_authority(
        job,
        project,
        owner_cvat_id,
        is_clarification=is_clar,
        cvat_user_map=cvat_user_map,
        stage_history=stage_history,
        roles_by_user=roles_by_user,
    )
    init_status = (
        JobIssue.Status.UNCLEAR
        if (is_clar and auth_status == JobIssue.AuthorityStatus.VALID)
        else JobIssue.Status.OPEN
    )
    frames_span = env["frames_span"]
    issue = JobIssue.objects.create(
        project=project,
        job=job,
        cvat_issue_id=ci.id,
        first_comment_id=first_c.id if first_c else None,
        defect_code=env["eff_code"],
        primary_category=env["primary_category"],
        severity=env["severity"],
        source=JobIssue.Source.CLARIFICATION if is_clar else JobIssue.Source.MANUAL,
        is_clarification=is_clar,
        frame_number=ci.frame,
        frame_start=frames_span[0] if frames_span else None,
        frame_end=frames_span[1] if frames_span else None,
        track_id=tid,
        shape_id=sid,
        position=pos,
        message=env["clean_message"],
        author=author_user,
        author_cvat_id=owner_cvat_id,
        author_stage=author_stage,
        authority_status=auth_status,
        status=init_status,
        cvat_resolved=ci.resolved,
        cvat_last_comment_id=c_list[-1].id if c_list else 0,
        cvat_comments_fingerprint=fp,
        cvat_synced_at=fetched_at,
    )
    if auth_status == JobIssue.AuthorityStatus.VALID and author_user is not None:
        if author_stage == JobIssue.AuthorStage.QC1:
            qc1_ids.add(author_user.pk)
        elif author_stage == JobIssue.AuthorStage.QC2:
            qc2_ids.add(author_user.pk)
    if init_status == JobIssue.Status.UNCLEAR:
        _pin_clarification_notification(project, job, issue, ci, env)
    return issue


def _lock_late_opening_envelope(
    job: Job,
    project: Project,
    existing: JobIssue,
    ci: CvatIssuePayload,
    first_c: CvatCommentPayload,
    env: dict[str, Any],
    cvat_user_map: dict[int, User],
    stage_history: tuple[set[int], set[int], set[int]],
    roles_by_user: dict[int, set[Role]],
) -> None:
    """Lock the opening comment envelope once if the issue originally arrived before its first comment."""
    expected_owner_id = ci.owner.id if ci.owner is not None else existing.author_cvat_id
    first_owner_id = first_c.owner.id if first_c.owner is not None else None
    if expected_owner_id is not None and first_owner_id is not None and first_owner_id != expected_owner_id:
        if existing.authority_status == JobIssue.AuthorityStatus.VALID:
            existing.tampered = True
            existing.tamper_reason = "first_comment_owner_mismatch"
        return

    # One-time initial envelope lock when issue was first imported before its opening comment existed.
    existing.first_comment_id = first_c.id
    if should_skip_preqc(env):
        existing.authority_status = JobIssue.AuthorityStatus.REJECTED_AUTHOR
        return

    is_clar_new = env["eff_code"] in ("CLS-UNK", "CLS-UNCL")
    frames_span = env["frames_span"]
    existing.defect_code = env["eff_code"]
    existing.primary_category = env["primary_category"]
    existing.severity = env["severity"]
    existing.message = env["clean_message"]
    existing.frame_start = frames_span[0] if frames_span else None
    existing.frame_end = frames_span[1] if frames_span else None
    if is_clar_new and not existing.is_clarification:
        owner_cvat_id = ci.owner.id if ci.owner else existing.author_cvat_id
        author_user, author_stage, auth_status = _evaluate_issue_authority(
            job,
            project,
            owner_cvat_id,
            is_clarification=True,
            cvat_user_map=cvat_user_map,
            stage_history=stage_history,
            roles_by_user=roles_by_user,
        )
        existing.is_clarification = True
        existing.source = JobIssue.Source.CLARIFICATION
        existing.author = author_user
        existing.author_stage = author_stage
        existing.authority_status = auth_status
        if auth_status == JobIssue.AuthorityStatus.VALID and existing.status == JobIssue.Status.OPEN:
            existing.status = JobIssue.Status.UNCLEAR
            _pin_clarification_notification(project, job, existing, ci, env)


def _detect_position_tamper(existing: JobIssue, ci: CvatIssuePayload) -> str:
    try:
        _, new_tid, new_sid = decode_3d_position(ci.position)
    except ValueError:
        return "invalid_position"
    if (existing.track_id is not None or existing.shape_id is not None) and (
        new_tid is None and new_sid is None
    ):
        return "position_3d_wiped"
    if (existing.track_id is not None and new_tid != existing.track_id) or (
        existing.shape_id is not None and new_sid != existing.shape_id
    ):
        return "position_3d_swapped"
    return ""


def _record_tamper(existing: JobIssue, detected_reason: str) -> None:
    if not detected_reason:
        return
    # Preserve an explicit PM ruling clearing this exact tamper condition unless a new tamper reason appears.
    if existing.ruled_at is not None and not existing.tampered and existing.tamper_reason == detected_reason:
        return
    existing.tampered = True
    existing.tamper_reason = detected_reason


def _check_existing_envelope_tampering(
    existing: JobIssue,
    ci: CvatIssuePayload,
    first_c: CvatCommentPayload | None,
    env: dict[str, Any],
) -> None:
    """Flag opening-comment tampering, severity downgrades, or 3D anchor swaps on valid issues."""
    if existing.authority_status != JobIssue.AuthorityStatus.VALID:
        return
    detected_reason = ""
    if existing.first_comment_id is not None and (first_c is None or first_c.id != existing.first_comment_id):
        detected_reason = "first_comment_deleted"
    elif should_skip_preqc(env):
        detected_reason = "preqc_ref_injected"
    elif SEV_RANK[env["severity"]] < SEV_RANK[existing.severity] or (
        existing.defect_code and env["eff_code"] != existing.defect_code
    ):
        detected_reason = "envelope_downgraded"
    pos_reason = _detect_position_tamper(existing, ci)
    if pos_reason:
        detected_reason = pos_reason
    _record_tamper(existing, detected_reason)


def _apply_existing_issue_snapshot(
    job: Job,
    project: Project,
    existing: JobIssue,
    ci: CvatIssuePayload,
    first_c: CvatCommentPayload | None,
    env: dict[str, Any],
    fp: str,
    fetched_at: datetime,
    cvat_user_map: dict[int, User],
    stage_history: tuple[set[int], set[int], set[int]],
    roles_by_user: dict[int, set[Role]],
) -> None:
    """Update an existing JobIssue from a CVAT issue snapshot with envelope tamper defense."""
    if existing.first_comment_id is None and first_c is not None:
        _lock_late_opening_envelope(
            job, project, existing, ci, first_c, env, cvat_user_map, stage_history, roles_by_user
        )
        if existing.first_comment_id is None and existing.authority_status == JobIssue.AuthorityStatus.VALID:
            _record_tamper(existing, _detect_position_tamper(existing, ci))
    else:
        _check_existing_envelope_tampering(existing, ci, first_c, env)
    existing.source_missing = False
    existing.cvat_resolved = ci.resolved
    existing.cvat_comments_fingerprint = fp
    existing.cvat_synced_at = fetched_at


def _reevaluate_rejected_issue(
    job: Job,
    project: Project,
    existing: JobIssue,
    ci: CvatIssuePayload,
    env: dict[str, Any],
    cvat_user_map: dict[int, User],
    stage_history: tuple[set[int], set[int], set[int]],
    roles_by_user: dict[int, set[Role]],
    *,
    actor: User | None,
) -> bool:
    """Re-evaluate an un-tampered, un-ruled REJECTED_AUTHOR issue under explicit PM authority."""
    if (
        existing.authority_status != JobIssue.AuthorityStatus.REJECTED_AUTHOR
        or existing.tampered
        or existing.ruled_at is not None
        or existing.status in (JobIssue.Status.NOT_AN_ISSUE, JobIssue.Status.RESOLVED)
    ):
        return False
    owner_cvat_id = (
        existing.author_cvat_id
        if existing.author_cvat_id is not None
        else (ci.owner.id if ci.owner is not None else None)
    )
    author_user, author_stage, auth_status = _evaluate_issue_authority(
        job,
        project,
        owner_cvat_id,
        is_clarification=existing.is_clarification,
        cvat_user_map=cvat_user_map,
        stage_history=stage_history,
        roles_by_user=roles_by_user,
    )
    if auth_status != JobIssue.AuthorityStatus.VALID or author_user is None:
        return False

    before = {
        "authority_status": existing.authority_status,
        "author": existing.author_id,
        "author_stage": existing.author_stage,
        "status": existing.status,
    }
    existing.author = author_user
    existing.author_cvat_id = owner_cvat_id
    existing.author_stage = author_stage
    existing.authority_status = auth_status

    _, qc1_ids, qc2_ids = stage_history
    if author_stage == JobIssue.AuthorStage.QC1:
        qc1_ids.add(author_user.pk)
    elif author_stage == JobIssue.AuthorStage.QC2:
        qc2_ids.add(author_user.pk)

    if existing.is_clarification and existing.status == JobIssue.Status.OPEN:
        existing.status = JobIssue.Status.UNCLEAR
        _pin_clarification_notification(project, job, existing, ci, env)

    ActivityLog.record(
        project=project,
        actor=actor,
        action="issue.reauthorize",
        target=job,
        job=job,
        before=before,
        after={
            "job_issue_id": existing.pk,
            "cvat_issue_id": existing.cvat_issue_id,
            "authority_status": existing.authority_status,
            "author": author_user.pk,
            "author_stage": existing.author_stage,
            "status": existing.status,
        },
    )
    return True


def _apply_addressed_comment(
    job: Job,
    project: Project,
    existing: JobIssue,
    comment: CvatCommentPayload,
    c_user: User | None,
    c_uid: int | None,
    msg: str,
    roles_by_user: dict[int, set[Role]],
) -> bool:
    if not (
        c_user is not None
        and c_uid is not None
        and c_uid == job.annotator_id
        and Role.ANNOTATOR in _user_roles(project, c_user, roles_by_user=roles_by_user)
        and job.status in (*ACTIVE_ANNOTATOR_STATUSES, JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING)
        and not (job.is_escalated and project.escalation_policy == EscalationPolicy.BLOCK)
        and not (existing.is_clarification and existing.ruled_at is None)
    ):
        return False

    rest = msg[len("[ADDRESSED]") :].strip()
    has_dispute = bool(DISPUTE_WORD_RE.search(rest))
    if existing.status in (JobIssue.Status.OPEN, JobIssue.Status.REOPENED):
        prev_st = existing.status
        existing.status = JobIssue.Status.ADDRESSED
        existing.last_applied_lifecycle_comment_id = comment.id
        ActivityLog.record(
            project=project,
            actor=c_user,
            action="issue.address",
            target=job,
            job=job,
            before={"status": prev_st},
            after={
                "job_issue_id": existing.pk,
                "cvat_issue_id": existing.cvat_issue_id,
                "status": existing.status,
                "comment_id": comment.id,
                "source": "cvat_comment",
            },
        )
        if has_dispute:
            _create_or_link_dispute_request(
                project=project,
                job=job,
                issue=existing,
                actor=c_user,
                reason=rest or "Phản hồi từ CVAT",
                source="cvat_comment",
                idempotent=True,
            )
        return True
    if existing.status == JobIssue.Status.ADDRESSED and has_dispute:
        existing.last_applied_lifecycle_comment_id = comment.id
        _create_or_link_dispute_request(
            project=project,
            job=job,
            issue=existing,
            actor=c_user,
            reason=rest or "Phản hồi từ CVAT",
            source="cvat_comment",
            idempotent=True,
        )
        return True
    return False


def _apply_cvat_lifecycle_comments(
    job: Job,
    project: Project,
    existing: JobIssue,
    c_list: list[CvatCommentPayload],
    cvat_user_map: dict[int, User],
    stage_history: tuple[set[int], set[int], set[int]],
    roles_by_user: dict[int, set[Role]],
) -> bool:
    """Apply authorized `[ADDRESSED]`/`[UNCLEAR]`/`[REOPENED]`/`[RESOLVED]` comments past floor."""
    if existing.authority_status != JobIssue.AuthorityStatus.VALID:
        return False

    floor_id = max(existing.last_applied_lifecycle_comment_id, existing.reopened_after_comment_id)
    skip_first_id = existing.first_comment_id
    if skip_first_id is None and c_list:
        skip_first_id = c_list[0].id
    lifecycle_dirty = False
    for comment in c_list:
        if skip_first_id is not None and comment.id == skip_first_id:
            continue
        if comment.id <= floor_id:
            continue
        msg = comment.message.lstrip()
        c_user = cvat_user_map.get(comment.owner.id) if comment.owner is not None else None
        c_uid = c_user.pk if (c_user is not None and c_user.is_active) else None

        if msg.startswith("[ADDRESSED]"):
            if _apply_addressed_comment(job, project, existing, comment, c_user, c_uid, msg, roles_by_user):
                lifecycle_dirty = True
        elif (
            msg.startswith("[UNCLEAR]")
            and c_user is not None
            and c_uid is not None
            and not (existing.is_clarification and existing.ruled_at is None)
            and (
                (
                    c_uid == job.annotator_id
                    and Role.ANNOTATOR in _user_roles(project, c_user, roles_by_user=roles_by_user)
                    and job.status in (*ACTIVE_ANNOTATOR_STATUSES, JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING)
                    and not (job.is_escalated and project.escalation_policy == EscalationPolicy.BLOCK)
                )
                or _can_actor_apply_qc_comment(
                    job,
                    project,
                    c_user,
                    issue=existing,
                    stage_history=stage_history,
                    is_resolve=False,
                    roles_by_user=roles_by_user,
                )
            )
            and existing.status not in (JobIssue.Status.NOT_AN_ISSUE, JobIssue.Status.RESOLVED)
        ):
            existing.status = JobIssue.Status.UNCLEAR
            existing.last_applied_lifecycle_comment_id = comment.id
            lifecycle_dirty = True
            _pin_pm_issue_notification(
                project,
                job,
                existing,
                title=f"Issue #{existing.cvat_issue_id} cần làm rõ · {job.name}",
                body=msg[len("[UNCLEAR]") :].strip() or existing.message,
            )
        elif (
            msg.startswith("[REOPENED]")
            and c_user is not None
            and not existing.is_disputed
            and existing.status != JobIssue.Status.UNCLEAR
            and not (existing.is_clarification and existing.ruled_at is None)
            and _can_actor_apply_qc_comment(
                job,
                project,
                c_user,
                issue=existing,
                stage_history=stage_history,
                is_resolve=False,
                roles_by_user=roles_by_user,
            )
        ):
            if existing.status == JobIssue.Status.NOT_AN_ISSUE:
                existing.cvat_reopen_drift = True
            else:
                existing.status = JobIssue.Status.REOPENED
                existing.reopened_after_comment_id = max(existing.reopened_after_comment_id, comment.id)
            existing.last_applied_lifecycle_comment_id = comment.id
            lifecycle_dirty = True
        elif (
            msg.startswith(("[RESOLVED]", "[QC-FIXED]"))
            and c_user is not None
            and not existing.tampered
            and not existing.is_disputed
            and existing.status != JobIssue.Status.UNCLEAR
            and not (existing.is_clarification and existing.ruled_at is None)
            and _can_actor_apply_qc_comment(
                job,
                project,
                c_user,
                issue=existing,
                stage_history=stage_history,
                is_resolve=True,
                roles_by_user=roles_by_user,
            )
            and existing.status != JobIssue.Status.NOT_AN_ISSUE
        ):
            if existing.status == JobIssue.Status.RESOLVED:
                existing.last_applied_lifecycle_comment_id = comment.id
                lifecycle_dirty = True
                continue
            prev_st = existing.status
            existing.status = JobIssue.Status.RESOLVED
            existing.last_applied_lifecycle_comment_id = comment.id
            lifecycle_dirty = True
            _unpin_issue_notifications(project, job, existing)
            ActivityLog.record(
                project=project,
                actor=c_user,
                action="issue.resolve",
                target=job,
                job=job,
                before={"status": prev_st},
                after={
                    "job_issue_id": existing.pk,
                    "cvat_issue_id": existing.cvat_issue_id,
                    "status": existing.status,
                    "comment_id": comment.id,
                    "source": "cvat_comment",
                },
            )

    if c_list and c_list[-1].id > existing.cvat_last_comment_id:
        existing.cvat_last_comment_id = c_list[-1].id
        lifecycle_dirty = True
    return lifecycle_dirty


def _mark_missing_issues(
    project: Project,
    job: Job,
    existing_issues: list[JobIssue],
    seen_cvat_ids: set[int],
    fetched_at: datetime,
) -> None:
    """Mark issues removed from CVAT snapshot as source_missing and unpin pending notifications."""
    for ji in existing_issues:
        if (
            ji.cvat_issue_id not in seen_cvat_ids
            and ji.created_at < fetched_at
            and (ji.cvat_synced_at is None or ji.cvat_synced_at < fetched_at)
            and not ji.source_missing
        ):
            ji.source_missing = True
            ji.save(update_fields=["source_missing", "updated_at"])
            _unpin_issue_notifications(project, job, ji)


def upsert_job_issues(
    job_id: int,
    project: Project,
    snapshot: CvatIssueSnapshot,
    *,
    locked_job: Job | None = None,
    reevaluate_rejected: bool = False,
    reevaluate_actor: User | None = None,
) -> dict[str, Any]:
    """Upsert CVAT issue snapshot for one job under canonical locks (Job -> JobIssue -> children)."""
    job = locked_job if locked_job is not None else _lock_job(project, job_id)
    _ensure_editable(job)
    existing_issues = list(
        JobIssue.objects.select_for_update(of=("self",))
        .filter(job=job)
        .order_by("id")
    )
    by_cvat_id: dict[int, JobIssue] = {ji.cvat_issue_id: ji for ji in existing_issues}

    comments_by_issue: dict[int, list[CvatCommentPayload]] = defaultdict(list)
    for comment in snapshot.comments:
        comments_by_issue[comment.issue].append(comment)

    needed_cvat_ids = {
        *(ci.owner.id for ci in snapshot.issues if ci.owner is not None),
        *(c.owner.id for c in snapshot.comments if c.owner is not None),
        *(ji.author_cvat_id for ji in existing_issues if ji.author_cvat_id is not None),
    }
    cvat_user_map: dict[int, User] = (
        {
            acc.cvat_user_id: acc.user
            for acc in CvatAccount.objects.select_related("user").filter(cvat_user_id__in=needed_cvat_ids)
        }
        if needed_cvat_ids
        else {}
    )
    roles_by_user = _preload_project_roles(project, [u.pk for u in cvat_user_map.values() if u.is_active])
    ann_ids, qc1_ids, qc2_ids = get_stage_history(job)
    stage_history = (ann_ids, qc1_ids, qc2_ids)

    seen_cvat_ids: set[int] = set()
    created_count = 0
    updated_count = 0
    reauthorized_count = 0

    for ci in snapshot.issues:
        c_list = comments_by_issue.get(ci.id, [])
        first_c = c_list[0] if c_list else None
        first_msg = first_c.message if first_c else ""
        env = parse_envelope(first_msg)
        fp = hashlib.sha256("|".join(f"{c.id}:{c.message}" for c in c_list).encode("utf-8")).hexdigest()[:32]

        existing = by_cvat_id.get(ci.id)
        is_new = existing is None
        if existing is None:
            existing = _create_job_issue_from_cvat(
                job,
                project,
                ci,
                first_c,
                c_list,
                env,
                fp,
                snapshot.fetched_at,
                cvat_user_map,
                stage_history,
                roles_by_user,
            )
            if existing is None:
                continue
            by_cvat_id[ci.id] = existing
            existing_issues.append(existing)
            created_count += 1
        else:
            if existing.cvat_synced_at is not None and existing.cvat_synced_at > snapshot.fetched_at:
                seen_cvat_ids.add(ci.id)
                continue
            _apply_existing_issue_snapshot(
                job,
                project,
                existing,
                ci,
                first_c,
                env,
                fp,
                snapshot.fetched_at,
                cvat_user_map,
                stage_history,
                roles_by_user,
            )
            if reevaluate_rejected and _reevaluate_rejected_issue(
                job,
                project,
                existing,
                ci,
                env,
                cvat_user_map,
                stage_history,
                roles_by_user,
                actor=reevaluate_actor,
            ):
                reauthorized_count += 1
            updated_count += 1

        seen_cvat_ids.add(ci.id)
        lifecycle_dirty = _apply_cvat_lifecycle_comments(
            job, project, existing, c_list, cvat_user_map, stage_history, roles_by_user
        )
        if not is_new or lifecycle_dirty:
            existing.save()

    _mark_missing_issues(project, job, existing_issues, seen_cvat_ids, snapshot.fetched_at)

    issues = list(
        JobIssue.objects.filter(job=job)
        .select_related("job", "author", "ruled_by")
        .order_by("-created_at", "-id")
    )
    return {
        "job": job.pk,
        "created": created_count,
        "updated": updated_count,
        "reauthorized": reauthorized_count,
        "total": len(issues),
        "issues": issues,
    }


def import_job_issues(
    job_id: int,
    *,
    project: Project,
    client: Any = None,
    prefetched: CvatIssueSnapshot | None = None,
    timeout: float | None = None,
    max_duration_seconds: float | None = None,
    fail_on_lock_busy: bool = True,
    use_advisory_lock: bool = True,
    reevaluate_rejected: bool = False,
    reevaluate_actor: User | None = None,
) -> dict[str, Any]:
    """Fetch CVAT issues outside DB transaction under per-job advisory lock, then upsert atomically."""
    if prefetched is not None:
        with transaction.atomic():
            return upsert_job_issues(
                job_id,
                project,
                prefetched,
                reevaluate_rejected=reevaluate_rejected,
                reevaluate_actor=reevaluate_actor,
            )

    job_meta = (
        Job.objects.filter(pk=job_id, project=project)
        .values("id", "cvat_job_id")
        .first()
    )
    if job_meta is None:
        raise NotFound("Không tìm thấy job trong organization.")
    cvat_job_id = job_meta["cvat_job_id"]
    if cvat_job_id is None:
        raise ValidationError("Job này chưa liên kết với CVAT.")

    lock_acquired = False
    if use_advisory_lock:
        if not _try_advisory_lock(_ISSUE_IMPORT_LOCK_NS, job_id):
            if fail_on_lock_busy:
                raise ValidationError({"detail": "Đang đồng bộ issue từ CVAT cho job này, vui lòng thử lại."})
            raise CvatError("Issue import advisory lock busy.")
        lock_acquired = True

    owned_client: Any = None
    try:
        if client is None:
            owned_client = CvatClient(organization=project.cvat_org_slug or None)
            active_client = owned_client
        else:
            active_client = client
        snapshot = fetch_cvat_issue_snapshot(
            cvat_job_id,
            active_client,
            timeout=timeout,
            max_duration_seconds=max_duration_seconds,
        )
        with transaction.atomic():
            return upsert_job_issues(
                job_id,
                project,
                snapshot,
                reevaluate_rejected=reevaluate_rejected,
                reevaluate_actor=reevaluate_actor,
            )
    finally:
        if owned_client is not None:
            _close_quietly(owned_client)
        if lock_acquired:
            _release_advisory_lock(_ISSUE_IMPORT_LOCK_NS, job_id)
