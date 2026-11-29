"""Chuyển bước job do người làm bấm trên VanoHub (Anno nộp, QC1 đạt / trả về, QC2 trả về cho QC1).

Tương đương thao tác trên CVAT: đổi stage/state của CVAT job trước, CVAT lỗi → không đổi gì trên VanoHub
(tránh lệch: VanoHub đã sang bước mới mà CVAT vẫn ở bước cũ, lần đồng bộ sau sẽ kéo ngược lại).
"""

from django.conf import settings
from django.utils import timezone
from rest_framework.exceptions import APIException

from cvat_integration.assignee import schedule_assignee_push
from cvat_integration.client import CvatClient, CvatError
from cvat_integration.workflow import apply_cvat_job
from projects.models import ActivityLog


class CvatUnavailable(APIException):
    status_code = 502
    default_detail = "Không cập nhật được job trên CVAT. Thử lại sau ít phút."


def cvat_client_for(job):
    """None khi chưa cấu hình CVAT (vd. chạy test) hoặc job không có trên CVAT → chỉ đổi trên VanoHub."""
    return CvatClient() if settings.CVAT_URL and job.cvat_job_id else None


def start_job(job, stage, actor, note):
    """Người giữ job bấm "Mở CVAT": CVAT không tự đổi state khi mở job → VanoHub đổi new / rejected sang
    in progress ở stage hiện tại. Đã in progress (hoặc khác stage) thì không làm gì. Trả về True nếu có đổi."""
    if job.cvat_stage != stage or job.cvat_state not in ("new", "rejected"):
        return False
    move_job(job, stage, "in progress", actor, note, cvat_client_for(job))
    job.save()
    return True


def move_job(job, stage, state, actor, note, client=None, qc2_phase=False):
    """Đưa job sang (stage, state) của CVAT rồi cập nhật trạng thái VanoHub theo workflow.

    Gọi trong transaction; nơi gọi tự save job. Ghi chú `note` thay cho "Đồng bộ từ CVAT" trong lịch sử.
    """
    if client is not None:
        try:
            client.update_job(job.cvat_job_id, stage=stage, state=state)
        except CvatError as exc:
            raise CvatUnavailable() from exc
    started = timezone.now()
    apply_cvat_job(job, {"stage": stage, "state": state,
                         "assignee": {"id": job.cvat_assignee_id} if job.cvat_assignee_id else None,
                         "start_frame": job.cvat_start_frame, "frame_count": job.frame_count},
                   actor=actor, client=None, qc2_phase=qc2_phase)
    log = job.events.filter(action="job.status", actor=actor, created_at__gte=started).order_by("-id").first()
    if log:
        ActivityLog.objects.filter(pk=log.pk).update(note=note)
    schedule_assignee_push([job.pk])
