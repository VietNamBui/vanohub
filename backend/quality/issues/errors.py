"""Materialization of QC ReviewError records from active JobIssues."""

from __future__ import annotations

from typing import Any

from rest_framework.exceptions import ValidationError

from accounts.models import User
from jobs.models import Job
from projects.models import Project

from ..models import AuditSample, ErrorVerdict, JobIssue, ReviewError, ReviewStage


def materialize_reject_errors(
    job: Job,
    *,
    project: Project,
    stage: str,
    actor: User,
    errors: list[dict[str, Any]],
    sample: AuditSample | None = None,
) -> int:
    """Create ReviewError rows on QC1/QC2 reject, validating and reopening any linked JobIssues."""
    round_at_review = max(job.total_rework_rounds, job.rework_round)
    issue_ids = sorted({e["job_issue"] for e in errors if e.get("job_issue") is not None})
    locked_issues: dict[int, JobIssue] = {}
    if issue_ids:
        locked_issues = {
            ji.pk: ji
            for ji in JobIssue.objects.select_for_update(of=("self",))
            .filter(project=project, job=job, pk__in=issue_ids)
            .order_by("id")
        }
        missing = [iid for iid in issue_ids if iid not in locked_issues]
        if missing:
            raise ValidationError({"errors": f"Không tìm thấy JobIssue #{missing[0]} thuộc job này."})

    existing_cvat_ids: set[int] = set()
    if locked_issues:
        target_cvat_ids = sorted({ji.cvat_issue_id for ji in locked_issues.values()})
        existing_cvat_ids = set(
            ReviewError.objects.select_for_update(of=("self",))
            .filter(
                job=job,
                stage=stage,
                rework_round=round_at_review,
                cvat_issue_id__in=target_cvat_ids,
            )
            .order_by("id")
            .values_list("cvat_issue_id", flat=True)
        )

    allowed_frames = set(sample.frames or []) if (stage == ReviewStage.QC2 and sample is not None) else None
    to_create: list[ReviewError] = []
    matched_existing = 0

    for item in errors:
        issue_pk = item.get("job_issue")
        if issue_pk is None:
            raw_frame = item.get("frame_number")
            if allowed_frames is not None and (
                (bool(allowed_frames) and (raw_frame is None or raw_frame not in allowed_frames))
                or (not allowed_frames and raw_frame is not None)
            ):
                raise ValidationError(
                    {"errors": f"Frame {raw_frame} không thuộc danh sách frame mẫu AuditSample.frames."}
                )
            to_create.append(
                ReviewError(
                    job=job,
                    stage=stage,
                    rework_round=round_at_review,
                    audit_sample=sample,
                    category=item["category"],
                    severity=item.get("severity") or item["category"].severity,
                    verdict=item.get("verdict") or ErrorVerdict.FAIL,
                    frame_number=raw_frame,
                    cvat_object_id=item.get("cvat_object_id"),
                    is_missing_object=bool(item.get("is_missing_object", False)),
                    location=item["location"],
                    description=item["description"],
                    reported_by=actor,
                )
            )
            continue

        ji = locked_issues[issue_pk]
        if ji.job_id != job.pk or ji.authority_status != JobIssue.AuthorityStatus.VALID or (
            ji.status == JobIssue.Status.NOT_AN_ISSUE
        ):
            raise ValidationError({"errors": f"JobIssue #{ji.cvat_issue_id} không hợp lệ hoặc đã phán quyết not_an_issue."})
        if ji.is_clarification and ji.ruled_at is None:
            raise ValidationError(
                {"errors": f"Issue làm rõ #{ji.cvat_issue_id} đang chờ PM phán quyết, không thể gắn vào lượt Reject."}
            )
        if ji.is_disputed or ji.status == JobIssue.Status.UNCLEAR:
            raise ValidationError(
                {"errors": f"Issue #{ji.cvat_issue_id} đang tranh chấp / chờ PM phán quyết, không thể gắn vào lượt Reject."}
            )
        if stage == ReviewStage.QC2 and ji.author_stage == JobIssue.AuthorStage.QC1:
            raise ValidationError({"errors": f"Không thể dùng issue QC1 (#{ji.cvat_issue_id}) cho lượt reject QC2."})
        if stage == ReviewStage.QC1 and ji.author_stage == JobIssue.AuthorStage.QC2:
            raise ValidationError({"errors": f"Không thể dùng issue QC2 (#{ji.cvat_issue_id}) cho lượt reject QC1."})
        frame_num = item.get("frame_number") if item.get("frame_number") is not None else ji.frame_number
        if allowed_frames is not None and (
            (
                bool(allowed_frames)
                and (
                    ji.frame_number is None
                    or ji.frame_number not in allowed_frames
                    or frame_num is None
                    or frame_num not in allowed_frames
                )
            )
            or (not allowed_frames and (ji.frame_number is not None or frame_num is not None))
        ):
            raise ValidationError(
                {"errors": f"Frame {frame_num} của issue #{ji.cvat_issue_id} không thuộc AuditSample.frames."}
            )

        ji.status = JobIssue.Status.REOPENED
        ji.reopened_after_comment_id = max(ji.reopened_after_comment_id, ji.cvat_last_comment_id)
        ji.last_applied_lifecycle_comment_id = max(
            ji.last_applied_lifecycle_comment_id, ji.cvat_last_comment_id
        )
        ji.save(
            update_fields=[
                "status",
                "reopened_after_comment_id",
                "last_applied_lifecycle_comment_id",
                "updated_at",
            ]
        )

        if ji.cvat_issue_id in existing_cvat_ids:
            matched_existing += 1
            continue
        existing_cvat_ids.add(ji.cvat_issue_id)

        bound_obj_id = ji.track_id if ji.track_id is not None else ji.shape_id
        raw_obj_id = bound_obj_id if bound_obj_id is not None else item.get("cvat_object_id")
        if (ji.defect_code == "EXI-MISS" or bool(item.get("is_missing_object", False))) and bound_obj_id is None:
            is_missing = True
            obj_id = None
            verdict = ErrorVerdict.FAIL
        else:
            is_missing = False
            obj_id = raw_obj_id
            verdict = item.get("verdict") or ErrorVerdict.FAIL

        default_loc = (
            f"Frame {frame_num} · #{obj_id}" if obj_id is not None else f"Frame {frame_num} · Issue #{ji.cvat_issue_id}"
        )
        location = (item.get("location") or default_loc)[:120]
        description = item.get("description") or ji.message

        to_create.append(
            ReviewError(
                job=job,
                stage=stage,
                rework_round=round_at_review,
                audit_sample=sample,
                job_issue=ji,
                cvat_issue_id=ji.cvat_issue_id,
                category=item["category"],
                severity=item.get("severity") or ji.severity,
                verdict=verdict,
                frame_number=frame_num,
                cvat_object_id=obj_id,
                is_missing_object=is_missing,
                location=location,
                description=description,
                reported_by=actor,
            )
        )

    if to_create:
        ReviewError.objects.bulk_create(to_create)
    if not to_create and not matched_existing:
        raise ValidationError({"errors": "Phải ghi ít nhất một lỗi hợp lệ khi Reject."})
    return len(to_create) or matched_existing
