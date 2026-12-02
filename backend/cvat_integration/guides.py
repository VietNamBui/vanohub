"""Guideline theo Project (= CVAT project), lưu trên CVAT: một "annotation guide" mỗi project.

CVAT là nơi lưu duy nhất → hai chiều tự nhiên: tải file trên VanoHub thì CVAT có ngay, sửa guide trên CVAT thì
VanoHub đọc lại khi mở. VanoHub không lưu bản sao nào.

Cách CVAT lưu (bản đang chạy, cvat/apps/engine):
- Guide = một đoạn markdown. File đính kèm (asset) chỉ nhận ảnh JPG/PNG/WEBP/GIF và PDF, tối đa 10 MB / file,
  150 file / guide. Asset được nhắc trong markdown bằng link `(/api/assets/<uuid>)`.
- Mỗi lần cập nhật markdown, CVAT XOÁ các asset không còn được nhắc → tải file lên thì phải chèn link vào markdown,
  xoá file thì bỏ link khỏi markdown.

Ai xem được (CHỐT 2026-12-02): PM xem mọi project của organization; Anno / QC1 / QC2 chỉ xem project có job của
mình (đang hoặc đã được giao làm Anno, QC1 hoặc QC2).
"""

import re
from pathlib import PurePosixPath

from accounts.permissions import Cap
from django.db.models import Q
from jobs.models import Job
from projects.models import Dataset

from .client import CvatClient, CvatNotFoundError

ALLOWED_TYPES = {
    "image/jpeg": "image",
    "image/png": "image",
    "image/webp": "image",
    "image/gif": "image",
    "application/pdf": "pdf",
}
MAX_FILE_BYTES = 10 * 1024 * 1024
# Link tới asset trong markdown: [tên](/api/assets/uuid) hoặc ![tên](/api/assets/uuid).
ASSET_LINK = re.compile(
    r"(!?)\[([^\]]*)\]\(/api/assets/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\)"
)
_EXT_KIND = {
    ".pdf": "pdf",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".webp": "image",
    ".gif": "image",
}


def visible_datasets(project, user, can):
    """Project (Dataset) có guideline người này được xem: PM (quản lý guideline) thấy hết, người khác chỉ
    thấy project có job của mình."""
    datasets = Dataset.objects.filter(project=project, cvat_project_id__isnull=False)
    if can(Cap.MANAGE_QUALITY_CATALOG):
        return datasets.order_by("name")
    mine = (
        Job.objects.filter(project=project)
        .filter(Q(annotator=user) | Q(qc1_reviewer=user) | Q(audit_samples__auditor=user))
        .values("dataset_id")
    )
    return datasets.filter(pk__in=mine).order_by("name")


def _kind(name):
    return _EXT_KIND.get(PurePosixPath(name.lower()).suffix, "file")


def parse_guide(markdown):
    """Tách guide thành danh sách file (theo thứ tự xuất hiện, không trùng) và phần chữ còn lại."""
    files, seen = [], set()
    for bang, label, uuid in ASSET_LINK.findall(markdown or ""):
        uuid = uuid.lower()
        if uuid in seen:
            continue
        seen.add(uuid)
        name = label.strip() or f"file-{uuid[:8]}"
        files.append({"uuid": uuid, "name": name, "kind": "image" if bang else _kind(name)})
    text = ASSET_LINK.sub("", markdown or "")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return files, text


def read_guide(dataset, client=None):
    """{"guide_id", "updated_at", "text", "files": [{"uuid", "name", "kind"}]} — đọc thẳng từ CVAT."""
    client = client or CvatClient()
    guide_id = client.get_project(dataset.cvat_project_id).get("guide_id")
    if not guide_id:
        return {"guide_id": None, "updated_at": None, "text": "", "files": []}
    guide = client.get_guide(guide_id)
    files, text = parse_guide(guide.get("markdown", ""))
    return {
        "guide_id": guide_id,
        "updated_at": guide.get("updated_date"),
        "text": text,
        "files": files,
    }


def _ensure_guide(dataset, client):
    """(guide_id, markdown hiện tại); project chưa có guide thì tạo guide rỗng."""
    guide_id = client.get_project(dataset.cvat_project_id).get("guide_id")
    if guide_id:
        return guide_id, client.get_guide(guide_id).get("markdown", "")
    return client.create_project_guide(dataset.cvat_project_id)["id"], ""


def add_file(dataset, filename, content, content_type, client=None):
    """Tải file lên guide của project trên CVAT rồi chèn link vào markdown (không chèn thì CVAT xoá file)."""
    client = client or CvatClient()
    guide_id, markdown = _ensure_guide(dataset, client)
    asset = client.upload_guide_asset(guide_id, filename, content, content_type)
    safe_name = filename.replace("[", "(").replace("]", ")")
    link = f"{'!' if ALLOWED_TYPES.get(content_type) == 'image' else ''}[{safe_name}](/api/assets/{asset['uuid']})"
    client.update_guide_markdown(
        guide_id,
        f"{markdown.rstrip()}\n\n{link}\n" if markdown.strip() else f"{link}\n",
    )
    return asset["uuid"]


def remove_file(dataset, asset_uuid, client=None):
    """Bỏ link của file khỏi markdown; CVAT tự xoá asset không còn được nhắc. False = file không có trong guide."""
    client = client or CvatClient()
    guide_id = client.get_project(dataset.cvat_project_id).get("guide_id")
    if not guide_id:
        return False
    markdown = client.get_guide(guide_id).get("markdown", "")
    pattern = re.compile(
        r"!?\[[^\]]*\]\(/api/assets/" + re.escape(asset_uuid) + r"\)[ \t]*\n?",
        re.IGNORECASE,
    )
    updated = pattern.sub("", markdown)
    if updated == markdown:
        return False
    client.update_guide_markdown(guide_id, re.sub(r"\n{3,}", "\n\n", updated))
    return True


def file_in_guide(dataset, asset_uuid, client=None):
    """Tên + loại của file nếu nó thuộc guide của project này (chặn đọc asset của project khác)."""
    client = client or CvatClient()
    try:
        files = read_guide(dataset, client)["files"]
    except CvatNotFoundError:
        return None
    return next((f for f in files if f["uuid"] == asset_uuid.lower()), None)
