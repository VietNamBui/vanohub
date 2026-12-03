"""Trạng thái job đi theo CVAT (chốt 2026-11-27): đọc `stage` + `state` của CVAT job.

    stage annotation  → bước Anno   new: Chờ annotate · in progress: Đang annotate · rejected: Rework (bị trả về)
    stage validation  → bước QC1 VÀ bước QC2 (cập nhật 2026-11-29: QC2 cũng ở validation vì CVAT chỉ cho ghi
                        issue ở stage này). Phân biệt bằng trạng thái VanoHub: job đang "Chờ QC2" = bước QC2.
    stage acceptance  → completed: Đã duyệt (sẵn sàng Deliver). Job cũ còn ở acceptance new / in progress
                        vẫn hiểu là Chờ QC2 như trước.
    Đã bàn giao (Deliver) chỉ có trên VanoHub — CVAT không có trạng thái này.

Người làm chỉ cần đổi state trên CVAT (bấm "Finish the job" / "Reject"). Khi một bước xong,
VanoHub tự chuyển job sang bước kế tiếp trên CVAT và đổi assignee cho người giữ bước mới (assignee.py):
    annotation + completed                 → validation + new        (QC1 nhận job)
    validation + completed (bước QC1)      → validation + new        (vào hàng "Chờ QC2", PM bấm Giao QC2)
    validation + completed (bước QC2)      → acceptance + completed  (Đã duyệt, mẫu QC2 = Đạt)
    validation + rejected (QC1 hoặc QC2)   → annotation + rejected   (trả về Anno, vòng rework +1;
                                                                      bước QC2 thì mẫu QC2 = Trả về)
    QC tự chuyển stage sang acceptance (bất kỳ state nào trừ rejected) = như validation + completed của bước đó.
"""

import contextlib
from datetime import timedelta

from django.utils import timezone

from jobs.models import STAGE_STATUSES, FirstQc1Result, Job, JobStatus, ObjectCountLog
from jobs.submissions import cvat_submitted_at, log_object_count, record_submission
from projects.models import ActivityLog

from . import auto_qc
from .client import CvatError
from .fpy_snapshot import capture_first_qc1_snapshot

ADVANCE = {
    ("annotation", "completed"): ("validation", "new"),
    ("validation", "completed"): ("validation", "new"),  # bước QC1 xong → Chờ QC2 (vẫn validation)
    ("validation", "rejected"): ("annotation", "rejected"),
    ("acceptance", "rejected"): ("annotation", "rejected"),
}
# Bước QC2 (job đang "Chờ QC2") — cùng sự kiện CVAT nhưng đi tiếp khác bước QC1.
ADVANCE_QC2 = {
    ("validation", "completed"): ("acceptance", "completed"),
    ("validation", "rejected"): ("annotation", "rejected"),
}

STATUS_BY_CVAT = {
    ("annotation", "new"): JobStatus.PENDING_ANNOTATION,
    ("annotation", "in progress"): JobStatus.ANNOTATING,
    ("annotation", "rejected"): JobStatus.REWORK,
    ("validation", "new"): JobStatus.PENDING_QC1,
    ("validation", "in progress"): JobStatus.QC1_REVIEWING,
    ("acceptance", "new"): JobStatus.PENDING_QC2,
    ("acceptance", "in progress"): JobStatus.PENDING_QC2,
    ("acceptance", "completed"): JobStatus.APPROVED,
}

ADVANCE_NOTES = {
    ("annotation", "completed"): "Anno hoàn thành → chuyển sang QC1 (stage validation)",
    ("validation", "completed"): "QC1 đạt → chuyển sang Chờ QC2",
    ("validation", "rejected"): "QC1 trả về → về Anno sửa (stage annotation)",
    ("acceptance", "rejected"): "QC2 trả về → về Anno sửa (stage annotation)",
}
ADVANCE_QC2_NOTES = {
    ("validation", "completed"): "QC2 đạt → Đã duyệt (stage acceptance · completed)",
    ("validation", "rejected"): "QC2 trả về → về Anno sửa (stage annotation)",
}


def frame_count_of(cvat_job):
    if cvat_job.get("frame_count"):
        return cvat_job["frame_count"]
    start, stop = cvat_job.get("start_frame"), cvat_job.get("stop_frame")
    return (stop - start + 1) if start is not None and stop is not None else 0


def _set_status(job, new_status, actor, note, now):
    before = job.status
    if new_status == before:
        return
    if new_status == JobStatus.REWORK:
        job.rework_round += 1
        if job.rework_round > job.project.max_rework_rounds:
            job.is_escalated = True
    job.status = new_status
    job.status_changed_at = now
    ActivityLog.record(
        project=job.project,
        actor=actor,
        action="job.status",
        target=job,
        job=job,
        before={"status": before},
        after={"status": new_status, "by": _step_owner(job, before), "round": job.rework_round},
        note=note,
    )


def _step_owner(job, before):
    """Người làm bước vừa xong (để "Lịch sử" ghi đúng tên kể cả khi sau này job được giao cho người khác)."""
    if before in (JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING):
        return job.qc1_reviewer_id
    if before == JobStatus.PENDING_QC2 and job.pk:
        sample = job.audit_samples.exclude(auditor=None).order_by("-id").first()
        return sample.auditor_id if sample else None
    return job.annotator_id


def _close_qc2_sample(job, result, now):
    """Ghi kết quả lượt QC2 đang chờ của job theo thao tác trên CVAT (Pass khi hoàn thành, Reject khi trả về)."""
    from quality.models import AuditSample  # import trễ: quality import jobs
    from quality.qc2 import maybe_close

    if not job.pk:
        return
    for sample in AuditSample.objects.filter(job=job, result=AuditSample.Result.PENDING).select_related("audit"):
        sample.result = result
        sample.reviewed_at = now
        sample.reviewed_by_id = sample.auditor_id
        sample.save(update_fields=["result", "reviewed_at", "reviewed_by"])
        maybe_close(sample.audit)


def apply_cvat_job(job, cvat_job, actor=None, client=None, qc2_phase=False, note=None):
    """Cập nhật Job từ dữ liệu CVAT (và tự chuyển stage nếu một bước vừa xong).

    client = None → chỉ đọc, không chuyển stage (dùng trong test hoặc khi CVAT lỗi).
    Không tự save — nơi gọi save. Trả về True nếu có thay đổi.
    qc2_phase = True: (stage validation) là bước QC2 dù job chưa ở "Chờ QC2" (vd. QC1 vừa đạt trên VanoHub).
    """
    now = timezone.now()
    stage, state = cvat_job.get("stage", ""), cvat_job.get("state", "")
    before = (job.status, job.cvat_stage, job.cvat_state, job.cvat_assignee_id, job.frame_count)
    job.cvat_assignee_id = (cvat_job.get("assignee") or {}).get("id")
    job.frame_count = frame_count_of(cvat_job)
    job.cvat_start_frame = cvat_job.get("start_frame") or 0

    if job.status == JobStatus.DELIVERED:  # đã bàn giao: chỉ ghi lại stage/state CVAT, không đổi trạng thái
        job.cvat_stage, job.cvat_state = stage, state
        return before != (job.status, job.cvat_stage, job.cvat_state, job.cvat_assignee_id, job.frame_count)

    event = (stage, state)
    note = note or "Đồng bộ từ CVAT"
    # Auto QC (chỉ hỗ trợ Anno): job bật Auto QC → completed chưa giao QC1, gửi qua tool trước.
    if job.auto_qc_state == auto_qc.RUNNING and stage == "annotation" and state != "completed" and state != "rejected":
        job.auto_qc_state = ""  # Anno mở lại job khi tool chưa xong → huỷ lượt này, lần nộp sau chạy lại
    if (
        event == ("annotation", "completed")
        and client is not None
        and job.cvat_job_id
        and auto_qc.holds_annotation(job)
    ):
        if job.auto_qc_state != auto_qc.RUNNING:
            job.annotation_completed_at = cvat_submitted_at(cvat_job, now)
            with contextlib.suppress(CvatError):
                job.object_count = client.count_job_objects(job.cvat_job_id)
            if not auto_qc.trigger(job, now):
                job.auto_qc_state = auto_qc.FAILED
                job.auto_qc_message = "Không gọi được tool Auto QC"
        if job.auto_qc_state == auto_qc.RUNNING:
            job.cvat_stage, job.cvat_state = stage, state  # giữ ở bước Anno trong lúc tool kiểm
            return True
    in_qc2 = qc2_phase or job.status == JobStatus.PENDING_QC2  # stage validation đang là bước QC2
    in_qc1 = not in_qc2 and job.status in (JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING)
    qc1_deciding = not in_qc2 and (in_qc1 or event in (("validation", "completed"), ("validation", "rejected")))
    if stage == "acceptance" and state != "rejected" and (in_qc1 or in_qc2):
        # QC tự chuyển stage sang acceptance trên CVAT = xong bước của mình (như validation · completed):
        # bước QC1 → về validation · new cho QC2; bước QC2 → acceptance · completed (Đã duyệt).
        event = ("validation", "completed")
        if in_qc1:
            qc1_deciding = True
    if in_qc2 and event in ADVANCE_QC2 and client is not None and job.cvat_job_id:
        if event == ("validation", "rejected"):
            _close_qc2_sample(job, "reject", now)
            try:  # mốc: object QC sửa trong lúc kiểm không tính cho Anno
                job.object_count = client.count_job_objects(job.cvat_job_id)
                log_object_count(
                    job,
                    job.object_count,
                    cvat_submitted_at(cvat_job, now),
                    ObjectCountLog.Kind.BASELINE,
                    annotator_id=None,
                )
            except CvatError:
                pass
        try:
            stage, state = ADVANCE_QC2[event]
            client.update_job(job.cvat_job_id, stage=stage, state=state)
            note = ADVANCE_QC2_NOTES[event]
        except CvatError:
            stage, state = event  # không chuyển được → lần đồng bộ sau thử lại
    elif event in ADVANCE and client is not None and job.cvat_job_id:
        if event == ("annotation", "completed"):
            # Giờ nộp lấy từ CVAT (không phải lúc VanoHub phát hiện) + một bản ghi cho lần nộp này.
            job.annotation_completed_at = cvat_submitted_at(cvat_job, now)
            with contextlib.suppress(CvatError):  # sản lượng Anno = số object của job lúc nộp
                job.object_count = client.count_job_objects(job.cvat_job_id)
            record_submission(job, job.annotation_completed_at, job.object_count)
        elif event == ("validation", "completed"):
            if qc1_deciding:
                try:
                    capture_first_qc1_snapshot(
                        job,
                        FirstQc1Result.PASS,
                        client=client,
                        actor=actor,
                        now=now,
                        strict=True,
                    )
                except CvatError:
                    return False  # chưa chụp đủ snapshot vòng 0 → giữ nguyên để lượt sync sau thử lại
            job.qc1_completed_at = now
            in_qc2 = True  # QC1 xong → job ở lại validation, giờ là bước QC2
        elif event == ("acceptance", "rejected"):
            _close_qc2_sample(job, "reject", now)
        if event in (("validation", "rejected"), ("acceptance", "rejected")):
            # Mốc khi QC trả về: kiểm tra lệch số object nếu có can thiệp ngoài UI và chụp snapshot vòng 0 nguyên tử.
            ann_payload = None
            prev_object_count = job.object_count
            if (
                event == ("validation", "rejected")
                and qc1_deciding
                and not job.first_qc1_result
                and job.rework_round == 0
            ):
                try:
                    if hasattr(client, "get_job_annotations"):
                        ann_payload = client.get_job_annotations(job.cvat_job_id)
                    capture_first_qc1_snapshot(
                        job,
                        FirstQc1Result.REJECT,
                        client=client,
                        actor=actor,
                        now=now,
                        annotations=ann_payload,
                        strict=True,
                    )
                except CvatError:
                    return False  # chưa chụp đủ snapshot vòng 0 → giữ nguyên trước khi chuyển stage về Anno
            try:
                if ann_payload is not None:
                    new_count = len(ann_payload.get("shapes", [])) + len(ann_payload.get("tracks", []))
                else:
                    new_count = client.count_job_objects(job.cvat_job_id)
                if prev_object_count and new_count != prev_object_count and job.pk:
                    ActivityLog.record(
                        project=job.project,
                        actor=actor,
                        action="job.qc_annotation_drift",
                        target=job,
                        job=job,
                        before={"object_count": prev_object_count},
                        after={"object_count": new_count},
                        note="Phát hiện số lượng đối tượng thay đổi trên CVAT trong bước kiểm duyệt QC",
                    )
                job.object_count = new_count
                log_object_count(
                    job,
                    job.object_count,
                    cvat_submitted_at(cvat_job, now),
                    ObjectCountLog.Kind.BASELINE,
                    annotator_id=None,
                )
            except CvatError:
                pass
        try:
            stage, state = ADVANCE[event]
            client.update_job(job.cvat_job_id, stage=stage, state=state)
            note = ADVANCE_NOTES[event]
        except CvatError:
            stage, state = event  # không chuyển được → lần đồng bộ sau thử lại

    new_status = STATUS_BY_CVAT.get((stage, state))
    if event == ("annotation", "rejected") and job.status in STAGE_STATUSES["annotation"]:
        # Trả về khi job vẫn đang ở bước Anno = Auto QC (tool) trả, không phải QC → không tính rework.
        new_status = job.status
    if in_qc2 and stage == "validation" and state in ("new", "in progress"):
        new_status = JobStatus.PENDING_QC2  # validation ở bước QC2 = Chờ QC2 (cả khi QC2 đang chấm)
    if in_qc2 and (stage, state) == ("validation", "completed"):
        new_status = job.status  # QC2 đạt nhưng chưa chuyển được sang acceptance → giữ, lần sau thử lại
    if new_status is None:
        # (annotation, completed) hoặc (validation, rejected)... khi chưa chuyển stage được: suy ra gần đúng.
        new_status = {
            ("annotation", "completed"): JobStatus.PENDING_QC1,
            ("validation", "completed"): JobStatus.PENDING_QC2,
            ("validation", "rejected"): JobStatus.REWORK,
            ("acceptance", "rejected"): JobStatus.REWORK,
        }.get((stage, state), job.status)
    if new_status == JobStatus.APPROVED and job.status != JobStatus.APPROVED:
        _close_qc2_sample(job, "pass", now)  # QC2 bấm hoàn thành trên CVAT = đạt
    if qc1_deciding and not job.first_qc1_result and job.rework_round == 0:
        if new_status == JobStatus.PENDING_QC2:
            capture_first_qc1_snapshot(job, FirstQc1Result.PASS, client=None, actor=actor, now=now)
        elif new_status == JobStatus.REWORK:
            capture_first_qc1_snapshot(job, FirstQc1Result.REJECT, client=None, actor=actor, now=now)
    entering_qc2 = new_status == JobStatus.PENDING_QC2 and job.status != JobStatus.PENDING_QC2
    _set_status(job, new_status, actor, note, now)
    job.cvat_stage, job.cvat_state = stage, state
    if entering_qc2 and job.pk:
        from quality.qc2 import auto_assign_from_task_audit

        auto_assign_from_task_audit(job)  # task có audit phạm vi Task → tự giao QC2
    return before != (job.status, job.cvat_stage, job.cvat_state, job.cvat_assignee_id, job.frame_count)


def pass_annotation_to_qc1(job, client, actor=None, now=None, note="Anno hoàn thành → chuyển sang QC1"):
    """Đưa job đã nộp (annotation · completed) sang QC1 — dùng sau khi Auto QC xong (sạch / tool lỗi).
    Giống bước tự chuyển khi tắt Auto QC: ghi lần nộp, chuyển validation · new, đổi người giữ job."""
    from .assignee import schedule_assignee_push

    now = now or timezone.now()
    record_submission(job, job.annotation_completed_at or now, job.object_count)
    try:
        client.update_job(job.cvat_job_id, stage="validation", state="new")
    except CvatError:
        return False  # lần đồng bộ sau thử lại (job vẫn annotation · completed)
    _set_status(job, JobStatus.PENDING_QC1, actor, note, now)
    job.cvat_stage, job.cvat_state = "validation", "new"
    if job.pk:
        schedule_assignee_push([job.pk])
    return True


def lock_overdue_jobs(project, actor=None):
    """Task bật "Tự khoá job quá hạn": job chưa xong quá hạn hơn N giờ → khoá, gỡ người giữ trên CVAT
    để PM giao lại (ĐỀ XUẤT). Trả về danh sách id job vừa khoá."""
    limit = timezone.now() - timedelta(hours=project.auto_lock_after_hours)
    jobs = Job.objects.filter(
        project=project,
        batch__auto_lock_overdue=True,
        is_locked=False,
        deadline__lt=limit,
        status__in=[
            JobStatus.PENDING_ANNOTATION,
            JobStatus.ANNOTATING,
            JobStatus.REWORK,
            JobStatus.PENDING_QC1,
            JobStatus.QC1_REVIEWING,
        ],
    ).select_related("project")
    locked = []
    for job in jobs:
        job.is_locked = True
        job.save(update_fields=["is_locked", "updated_at"])
        ActivityLog.record(
            project=project,
            actor=actor,
            action="job.lock",
            target=job,
            job=job,
            note=f"Tự khoá: quá hạn hơn {project.auto_lock_after_hours} giờ",
        )
        locked.append(job.pk)
    return locked


def push_stage_quietly(job_id, **fields):
    """Đẩy stage/state của job sang CVAT sau khi transaction commit (lỗi chỉ ghi log, lần đồng bộ sau sẽ khớp lại)."""
    import logging

    from django.db import transaction

    from .client import CvatClient

    def push():
        job = Job.objects.filter(pk=job_id).first()
        if not job or not job.cvat_job_id:
            return
        try:
            CvatClient().update_job(job.cvat_job_id, **fields)
            Job.objects.filter(pk=job_id).update(
                **{f"cvat_{k}": v for k, v in fields.items() if k in ("stage", "state")}
            )
        except CvatError as exc:
            logging.getLogger(__name__).warning("Không đẩy được stage/state job %s sang CVAT: %s", job_id, exc)

    transaction.on_commit(push)
