"""Đồng bộ cấu trúc, trạng thái và sản lượng từ CVAT về VanoHub.

Ánh xạ:
    CVAT Organization → Project (model)   — "Organization" trên giao diện
    CVAT Project      → Dataset (model)   — "Project"
    CVAT Task         → Batch (model)     — "Task"
    CVAT Job          → Job               (chỉ job loại "annotation"; bỏ Ground Truth / consensus)

Quy tắc biên dữ liệu & an toàn workflow:
- Toàn bộ HTTP I/O gọi CVAT thực hiện NGOÀI transaction.atomic() để không giữ khóa DB.
- Chỉ đồng bộ trạng thái một chiều trong `SYNCABLE_STATUSES` (KHÔNG gồm `QC1_PASSED`, `PENDING_QC2`,
  `APPROVED`, `DELIVERED`); không kéo lùi `PENDING_QC1` / `QC1_REVIEWING` / `REWORK` và không đẩy
  `REWORK` sang `PENDING_QC2`.
- Hybrid A2 gate: trạng thái post-QC1 (`validation/completed`, `acceptance/*`) bị chặn ở `QC1_PASSED`
  khi `batch.qc2_confirmed_at is None`; chỉ vào `PENDING_QC2` + `ensure_qc2_sample` khi batch đã xác nhận QC2.
- Tôn trọng khóa (`is_locked`, batch/dataset không `active`, `DELIVERED`) và `EscalationPolicy.BLOCK`
  (vẫn cho đồng bộ bình thường khi `EscalationPolicy.WARN_ONLY`).
- Nhật ký `ActivityLog` từ đồng bộ gán `actor=job.annotator` (làm/nộp), `actor=assignee/qc1_reviewer CVAT`
  (duyệt/trả QC1), hoặc `None` — KHÔNG bao giờ gán PM bấm đồng bộ làm actor để tránh làm nhiễm luật bốn mắt
  (lưu `synced_by` trong `after`).
- Sản lượng ngày (`DailyOutputRecord(CVAT_SYNC)`): ghi phần chênh lệch dương khi `object_count` tăng.
- Lỗi 404 (`CvatNotFoundError`) ở từng task/job được bắt cục bộ và đánh dấu `source_missing=True` mà
  không làm hỏng toàn bộ phiên đồng bộ organization.
"""

from __future__ import annotations

from accounts.models import RoleAssignment

from ..assignee import _release_advisory_lock, _try_advisory_lock
from ..client import CvatClient
from .batch import dataset_labels, import_task_jobs, sync_batch
from .common import (
    CVAT_STATUS_MAP,
    GATED_CVAT_STATES,
    PM_ORG_ROLES,
    POST_QC1_CVAT_STATES,
    PRE_QC1_CVAT_STATES,
    SYNCABLE_STATUSES,
)
from .org import sync_organization, sync_organizations, sync_organizations_quietly

__all__ = [
    "CVAT_STATUS_MAP",
    "CvatClient",
    "GATED_CVAT_STATES",
    "PM_ORG_ROLES",
    "POST_QC1_CVAT_STATES",
    "PRE_QC1_CVAT_STATES",
    "RoleAssignment",
    "SYNCABLE_STATUSES",
    "_release_advisory_lock",
    "_try_advisory_lock",
    "dataset_labels",
    "import_task_jobs",
    "sync_batch",
    "sync_organization",
    "sync_organizations",
    "sync_organizations_quietly",
]
