"""Auto QC 2D (tool cvat-auto-qc, chạy cạnh CVAT): kiểm job ngay khi Anno nộp, trước khi giao QC1.

Chỉ để HỖ TRỢ ANNO — không vào báo cáo, KPI, FPY, số lỗi hay lượt rework:
- Anno tự bật / tắt cho từng job (Job.auto_qc_enabled).
- Job bật Auto QC, Anno chuyển completed trên CVAT → VanoHub CHƯA giao QC1, gửi webhook có chữ ký cho tool
  (tool chạy bộ rule, ghi issue [AUTO-QC] bằng tài khoản bot; có lỗi thì tự đổi job sang rejected).
- Mỗi lần đồng bộ VanoHub hỏi /qc-api/status:
    còn lỗi HOẶC cảnh báo  → trả lại Anno (CVAT annotation · rejected), không tăng rework;
    sạch / không có rule   → giao QC1 như bình thường (validation · new);
    tool lỗi / quá AUTO_QC_TIMEOUT_MINUTES → giao QC1 luôn (không để job kẹt), ghi lý do.
Tool không chạy (chưa cấu hình / không gọi được) → job đi thẳng QC1 như khi tắt Auto QC.
"""

import hashlib
import hmac
import json
import logging
from datetime import timedelta

import requests
from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from jobs.models import STAGE_STATUSES, Job

from .client import CvatError

logger = logging.getLogger(__name__)

RUNNING, ISSUES, PASSED, SKIPPED, FAILED = "running", "issues", "passed", "skipped", "failed"


def available():
    return bool(settings.AUTO_QC_URL)


def _url(path):
    return f"{settings.AUTO_QC_URL.rstrip('/')}{path}"


def trigger(job, now=None):
    """Gửi job cho tool. True nếu tool nhận; False nếu tool không chạy / từ chối (nơi gọi cho job đi tiếp QC1)."""
    if not available() or not job.cvat_job_id:
        return False
    payload = {
        # Giống payload webhook "update:job" của CVAT để tool nhận (tool tự kiểm lại job đang annotation · completed).
        "event": "update:job",
        "sender": {"username": "vanohub"},
        "job": {"id": job.cvat_job_id, "stage": "annotation", "state": "completed"},
        "changes": {"state": {"from": "in progress", "to": "completed"}},
    }
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if settings.AUTO_QC_SECRET:
        digest = hmac.new(settings.AUTO_QC_SECRET.encode("utf-8"), body, hashlib.sha256).hexdigest()
        headers["X-Signature-256"] = f"sha256={digest}"
    try:
        response = requests.post(_url("/webhook"), data=body, headers=headers, timeout=10, allow_redirects=False)
        accepted = response.ok and response.json().get("accepted")
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Auto QC: không gửi được job %s: %s", job.cvat_job_id, exc)
        accepted = False
    if not accepted:
        return False
    job.auto_qc_state = RUNNING
    job.auto_qc_started_at = now or timezone.now()
    job.auto_qc_finished_at = None
    job.auto_qc_message = ""
    return True


def _tool_status(cvat_job_ids):
    try:
        response = requests.get(
            _url("/qc-api/status"),
            params={"jobs": ",".join(map(str, cvat_job_ids))},
            timeout=10,
            allow_redirects=False,
        )
        response.raise_for_status()
        return response.json().get("jobs") or {}
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Auto QC: không đọc được trạng thái: %s", exc)
        return None


def poll(project, client, actor=None):
    """Đọc kết quả các job đang Auto QC của organization và cho đi tiếp. Trả về số job vừa có kết quả."""
    from cvat_integration.issues import sync_issues

    running = list(
        Job.objects.filter(project=project, auto_qc_state=RUNNING, cvat_job_id__isnull=False).select_related(
            "project", "annotator"
        )
    )
    if not running or not available():
        return 0
    statuses = _tool_status([j.cvat_job_id for j in running])
    now = timezone.now()
    timeout = timedelta(minutes=settings.AUTO_QC_TIMEOUT_MINUTES)
    finished = 0
    had_issues = False
    for job in running:
        info = (statuses or {}).get(str(job.cvat_job_id)) or {}
        done_at = parse_datetime(info.get("finished") or "") if info.get("finished") else None
        fresh = (
            done_at is not None and job.auto_qc_started_at and done_at >= job.auto_qc_started_at - timedelta(seconds=5)
        )
        status = info.get("status")
        if status == "done" and fresh:
            job.auto_qc_errors, job.auto_qc_warnings = info.get("errors") or 0, info.get("warnings") or 0
            job.auto_qc_runs += 1
            outcome = ISSUES if (job.auto_qc_errors or job.auto_qc_warnings) else PASSED
        elif status in ("skipped", "failed") and fresh:
            outcome = SKIPPED if status == "skipped" else FAILED
            job.auto_qc_message = (info.get("message") or "")[:255]
        elif job.auto_qc_started_at and now - job.auto_qc_started_at > timeout:
            outcome = FAILED
            job.auto_qc_message = f"Tool không trả kết quả sau {settings.AUTO_QC_TIMEOUT_MINUTES} phút"
        else:
            continue  # còn đang chạy
        _finish(job, outcome, client, actor, now)
        finished += 1
        had_issues |= outcome == ISSUES
    if had_issues:
        try:  # issue [AUTO-QC] tool vừa ghi → hiện cho Anno ngay, không chờ lượt đồng bộ đầy đủ
            sync_issues(project, client)
        except CvatError as exc:
            logger.warning("Auto QC: không đồng bộ được issue: %s", exc)
    return finished


def _finish(job, outcome, client, actor, now):
    from cvat_integration.workflow import pass_annotation_to_qc1

    job.auto_qc_state = outcome
    job.auto_qc_finished_at = now
    if outcome == ISSUES:
        # Tool chỉ tự trả job (rejected) khi có lỗi; chỉ có cảnh báo thì VanoHub trả.
        if job.auto_qc_errors == 0:
            try:
                client.update_job(job.cvat_job_id, state="rejected")
                job.cvat_state = "rejected"
            except CvatError as exc:
                logger.warning("Auto QC: không trả được job %s: %s", job.cvat_job_id, exc)
        else:
            job.cvat_state = "rejected"
        job.save()
        return
    # Sạch / không có rule / tool lỗi → giao QC1 như khi tắt Auto QC.
    pass_annotation_to_qc1(
        job,
        client,
        actor,
        now,
        note="Auto QC sạch → chuyển sang QC1"
        if outcome == PASSED
        else f"Auto QC không chạy được ({job.auto_qc_message or outcome}) → chuyển sang QC1",
    )
    job.save()


def payload(job, issues=None):
    """Dữ liệu Auto QC của một job cho màn Anno."""
    data = {
        "available": available(),
        "enabled": job.auto_qc_enabled,
        "state": job.auto_qc_state,
        "runs": job.auto_qc_runs,
        "errors": job.auto_qc_errors,
        "warnings": job.auto_qc_warnings,
        "started_at": job.auto_qc_started_at,
        "finished_at": job.auto_qc_finished_at,
        "message": job.auto_qc_message,
        # Bật / tắt được khi job còn ở bước Anno và không đang chạy Auto QC.
        "can_toggle": job.status in STAGE_STATUSES["annotation"] and job.auto_qc_state != RUNNING and not job.is_locked,
    }
    if issues is not None:
        data["issues"] = issues
    return data


def holds_annotation(job):
    """Job bật Auto QC đang ở bước Anno → completed trên CVAT chưa được tự giao QC1."""
    return job.auto_qc_enabled and available() and job.status in STAGE_STATUSES["annotation"]
