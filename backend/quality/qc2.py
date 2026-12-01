"""QC2 theo frame — chốt 2026-11-27 theo thiết kế:

- Job QC1 đạt → vào hàng "Chờ QC2". PM bấm **Giao QC2** chọn người QC2 → tạo một lượt QC2 (AuditSample)
  kiểm ngẫu nhiên `rate` % số frame của job (làm tròn lên, ít nhất 1 frame).
- PM **Tạo audit**:
    · phạm vi Task: chọn task, % frame, QC2 → mọi job của task vào Chờ QC2 (đang chờ và về sau) TỰ được
      giao cho QC2 đó, không phải bấm Giao QC2 từng job (ĐỀ XUẤT).
    · phạm vi Job: chọn các job đang Chờ QC2 → giao ngay cho QC2 với % frame đã chọn.
- % frame mặc định: theo project (Ghi đè theo Project) nếu có, không thì theo organization.
- Kết luận audit (ĐỀ XUẤT): tỉ lệ lỗi = số lượt Trả về / số lượt đã chấm; ≤ ngưỡng (Cấu hình › KPI & Ngưỡng)
  → Đạt, vượt → Không đạt. Audit tự đóng khi mọi lượt đã chấm và (phạm vi Task) không còn job nào của task
  chưa qua QC2.
- Frame được chọn cố định theo (job, vòng rework) nên giao lại không làm đổi frame.
"""

import math
import random

from django.db.models import Count, Q
from django.utils import timezone

from accounts.models import Role, User
from jobs.models import JobStatus

from .models import Audit, AuditSample


def qc2_candidates(project):
    """Người có thể nhận QC2: có vai trò QC2 (gán trực tiếp hoặc kéo theo từ PM)."""
    return User.objects.filter(
        role_assignments__project=project,
        role_assignments__role__in=[Role.QC2, Role.PROJECT_MANAGER],
    ).distinct()


def pick_auditor(job):
    """Gợi ý QC2 ít việc nhất (chỉ người có vai trò QC2 trực tiếp), trừ người đã annotate / QC1 job."""
    blocked = {uid for uid in (job.annotator_id, job.qc1_reviewer_id) if uid}
    candidates = (
        User.objects.filter(role_assignments__project=job.project, role_assignments__role=Role.QC2)
        .exclude(pk__in=blocked)
        .annotate(
            load=Count(
                "audit_samples",
                filter=Q(audit_samples__result=AuditSample.Result.PENDING, audit_samples__audit__project=job.project),
            )
        )
        .order_by("load", "id")
    )
    return candidates.first()


def pick_frames(job, rate):
    total = max(job.frame_count, 1)
    count = min(total, max(1, math.ceil(total * rate / 100)))
    rng = random.Random(f"{job.pk}:{job.rework_round}")
    return [job.cvat_start_frame + offset for offset in sorted(rng.sample(range(total), count))]


def default_rate(batch):
    return batch.dataset.sampling_rate_override or batch.project.sampling_rate


def open_audit_for(job, actor=None):
    """Đợt audit đang mở của task chứa job — ưu tiên đợt phạm vi Task; chưa có thì tạo đợt phạm vi Job."""
    audit = (
        Audit.objects.filter(batch=job.batch, status=Audit.Status.IN_PROGRESS).order_by("-scope", "id").first()
    )  # "task" > "job" theo thứ tự chữ
    if audit is None:
        audit = Audit.objects.create(
            project=job.project,
            batch=job.batch,
            scope=Audit.Scope.JOB,
            method="random",
            sampling_rate=default_rate(job.batch),
            seed=0,
            eligible_count=0,
            created_by=actor,
        )
    return audit


def ensure_qc2_sample(job, auditor=None, actor=None, audit=None):
    """Job đang Chờ QC2 → bảo đảm có một lượt QC2 đang chờ (tạo nếu chưa có). Trả về lượt QC2 hoặc None.

    auditor = None → dùng QC2 của đợt audit, không có thì gợi ý người ít việc nhất.
    """
    if job.status != JobStatus.PENDING_QC2:
        return None
    pending = job.audit_samples.filter(result=AuditSample.Result.PENDING).first()
    if pending:
        return pending
    audit = audit or open_audit_for(job, actor)
    return AuditSample.objects.create(
        audit=audit,
        job=job,
        rework_round=job.rework_round,
        frames=pick_frames(job, audit.sampling_rate),
        auditor=auditor or audit.auditor or pick_auditor(job),
    )


def auto_assign_from_task_audit(job):
    """Job vừa vào Chờ QC2: task có đợt audit phạm vi Task (có QC2) → tự giao cho QC2 đó."""
    audit = Audit.objects.filter(
        batch_id=job.batch_id, scope=Audit.Scope.TASK, status=Audit.Status.IN_PROGRESS, auditor__isnull=False
    ).first()
    if audit is None or audit.auditor_id in {job.annotator_id, job.qc1_reviewer_id}:
        return None
    return ensure_qc2_sample(job, auditor=audit.auditor, audit=audit)


def conclusion(audit, threshold):
    """{"judged", "rejected", "pending", "error_rate", "verdict": pass | fail | None}."""
    counts = audit.samples.aggregate(
        judged=Count("id", filter=~Q(result=AuditSample.Result.PENDING)),
        rejected=Count("id", filter=Q(result=AuditSample.Result.REJECT)),
        pending=Count("id", filter=Q(result=AuditSample.Result.PENDING)),
    )
    judged = counts["judged"]
    rate = round(counts["rejected"] * 100 / judged, 1) if judged else None
    verdict = None if rate is None else ("pass" if rate <= threshold else "fail")
    return {**counts, "error_rate": rate, "verdict": verdict}


def maybe_close(audit):
    """Đóng đợt audit khi đã chấm xong (xem docstring đầu file). Trả về True nếu vừa đóng."""
    if audit.status != Audit.Status.IN_PROGRESS:
        return False
    samples = audit.samples.all()
    if not samples.exists() or samples.filter(result=AuditSample.Result.PENDING).exists():
        return False
    if (
        audit.scope == Audit.Scope.TASK
        and audit.batch.jobs.exclude(status__in=[JobStatus.APPROVED, JobStatus.DELIVERED]).exists()
    ):
        return False
    audit.status = Audit.Status.COMPLETED
    audit.completed_at = timezone.now()
    audit.save(update_fields=["status", "completed_at"])
    return True
