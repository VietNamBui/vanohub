"""Đồng bộ issue (ghi chú lỗi QC trên CVAT) về VanoHub — nguồn cho "Số lỗi sai" của Anno.

Mỗi lượt đồng bộ đầy đủ: 2 lệnh CVAT phân trang tăng dần `sort=id` cho cả organization (danh sách issue + comment).
Khóa bất biến bình luận mở đầu & đối tượng 3D ở lần nhập đầu (`first_comment_id`, `tampered`, `source_missing`)
để ngăn quyền OPA của người giữ job trên CVAT sửa/xóa ngược lỗi của QC.
"""

from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from accounts.models import Role, RoleAssignment
from jobs.models import STAGE_STATUSES, CvatIssue, Job
from quality.issue_envelope import decode_3d_position, parse_envelope, should_skip_preqc

from .models import CvatAccount

ANNO_JOB_STATUSES = set(STAGE_STATUSES["annotation"])
_SEVERITY_RANK = {"minor": 1, "major": 2, "critical": 3}


def _is_auto_qc(issue, message: str, env: dict | None = None) -> bool:
    """Issue thuộc Auto QC / pre-QC (bot, tiền tố [AUTO-QC], hoặc [REF:auto:/preqc:]) — tách khỏi Issue QC."""
    owner_username = ((issue.get("owner") or {}).get("username") or "").strip()
    if settings.AUTO_QC_BOT and owner_username == settings.AUTO_QC_BOT:
        return True
    if message.lstrip().upper().startswith("[AUTO-QC]"):
        return True
    parsed = env if env is not None else parse_envelope(message)
    return should_skip_preqc(parsed)


def _detect_tamper(row: CvatIssue, incoming: dict, first_cid: int | None, comments_by_id: dict[int, str]) -> bool:
    """Phát hiện sửa/xóa bình luận đầu hoặc xóa đối tượng 3D trên CVAT so với mốc đã khóa trên `row`."""
    if row.is_auto_qc:
        return False
    if row.first_comment_id is not None and row.first_comment_id not in comments_by_id:
        return True
    if incoming["is_auto_qc"] and not row.is_auto_qc:
        return True
    if row.defect_code and incoming["defect_code"] != row.defect_code:
        return True
    if _SEVERITY_RANK.get(incoming["severity"], 1) < _SEVERITY_RANK.get(row.severity, 1):
        return True
    if row.track_id is not None and incoming["track_id"] != row.track_id:
        return True
    if row.shape_id is not None and incoming["shape_id"] != row.shape_id:
        return True
    if row.frame_start is not None and (incoming["frame_start"], incoming["frame_end"]) != (
        row.frame_start,
        row.frame_end,
    ):
        return True
    return bool(row.first_comment_id is not None and first_cid is not None and first_cid != row.first_comment_id)


def sync_issues(project, client):
    """Trả về {"issues": tổng số, "issues_created": số mới}."""
    if not project.cvat_org_slug:
        return {"issues": 0, "issues_created": 0}

    # Chụp tập ID hiện có TRƯỚC khi gọi HTTP để không xóa nhầm bản ghi chèn đồng thời trong lúc lật trang.
    existing = {i.cvat_issue_id: i for i in CvatIssue.objects.filter(job__project=project).select_related("job")}
    pre_fetch_ids = set(existing)

    scope = {"org": project.cvat_org_slug, "sort": "id"}
    issues = client._get_all("issues", scope)
    raw_comments = client._get_all("comments", scope)

    first_comment: dict[int, tuple[int | None, str]] = {}
    comments_by_id: dict[int, str] = {}
    for comment in sorted(raw_comments, key=lambda c: (c.get("created_date") or "", c.get("id") or 0)):
        cid = comment.get("id")
        msg = comment.get("message") or ""
        if isinstance(cid, int) and not isinstance(cid, bool) and cid > 0:
            comments_by_id[cid] = msg
        first_comment.setdefault(comment.get("issue"), (cid if isinstance(cid, int) and cid > 0 else None, msg))

    jobs = {j.cvat_job_id: j for j in Job.objects.filter(project=project, cvat_job_id__isnull=False)}
    users = {a.cvat_user_id: a.user_id for a in CvatAccount.objects.all()}

    to_create: list[CvatIssue] = []
    to_update: list[CvatIssue] = []
    update_fields_set = {
        "frame",
        "owner_cvat_id",
        "owner_id",
        "message",
        "defect_code",
        "primary_category",
        "severity",
        "frame_start",
        "frame_end",
        "track_id",
        "shape_id",
        "first_comment_id",
        "tampered",
        "source_missing",
        "resolved",
        "cvat_resolved",
        "is_auto_qc",
        "created_at",
    }
    seen: set[int] = set()

    for issue in issues:
        job = jobs.get(issue.get("job"))
        if job is None:
            continue
        iid = issue["id"]
        seen.add(iid)
        owner_cvat = (issue.get("owner") or {}).get("id")
        first_cid, message = first_comment.get(iid, (None, ""))
        env = parse_envelope(message)
        bot = _is_auto_qc(issue, message, env=env)
        try:
            _, track_id, shape_id = decode_3d_position(issue.get("position"))
        except ValueError:
            track_id, shape_id = None, None
        span = env.get("frames_span")
        frame_start = span[0] if span else None
        frame_end = span[1] if span else None
        cvat_res = bool(issue.get("resolved"))
        parsed_created_at = parse_datetime(issue.get("created_date") or "") or timezone.now()

        incoming = {
            "frame": issue.get("frame") or 0,
            "owner_cvat_id": owner_cvat,
            "owner_id": users.get(owner_cvat),
            "message": message,
            "defect_code": str(env.get("eff_code") or ""),
            "primary_category": str(env.get("primary_category") or ""),
            "severity": str(env.get("severity") or "minor"),
            "frame_start": frame_start,
            "frame_end": frame_end,
            "track_id": track_id,
            "shape_id": shape_id,
            "first_comment_id": first_cid,
            "cvat_resolved": cvat_res,
            "is_auto_qc": bot,
            "created_at": parsed_created_at,
        }

        row = existing.get(iid)
        if row is None:
            to_create.append(
                CvatIssue(
                    job=job,
                    cvat_issue_id=iid,
                    annotator_id=job.annotator_id,
                    resolved=cvat_res,
                    tampered=False,
                    source_missing=False,
                    **incoming,
                )
            )
            continue

        is_tampered = row.tampered or _detect_tamper(row, incoming, first_cid, comments_by_id)
        desired: dict = {
            "frame": row.frame if is_tampered else incoming["frame"],
            "owner_cvat_id": row.owner_cvat_id if row.owner_cvat_id is not None else incoming["owner_cvat_id"],
            "owner_id": row.owner_id if row.owner_id is not None else incoming["owner_id"],
            "message": row.message if (is_tampered and row.message) else incoming["message"],
            "defect_code": row.defect_code if is_tampered else (row.defect_code or incoming["defect_code"]),
            "primary_category": row.primary_category
            if is_tampered
            else (row.primary_category or incoming["primary_category"]),
            "severity": row.severity if is_tampered else incoming["severity"],
            "frame_start": row.frame_start if is_tampered else incoming["frame_start"],
            "frame_end": row.frame_end if is_tampered else incoming["frame_end"],
            "track_id": row.track_id if is_tampered else incoming["track_id"],
            "shape_id": row.shape_id if is_tampered else incoming["shape_id"],
            "first_comment_id": row.first_comment_id or first_cid,
            "tampered": is_tampered,
            "source_missing": False,
            "cvat_resolved": cvat_res,
            "is_auto_qc": row.is_auto_qc if is_tampered else incoming["is_auto_qc"],
            "created_at": incoming["created_at"],
            "resolved": cvat_res if row.resolved_by_id is None else row.resolved,
        }

        if any(getattr(row, k) != v for k, v in desired.items()):
            for key, value in desired.items():
                setattr(row, key, value)
            to_update.append(row)

    missing_ids = pre_fetch_ids - seen
    delete_pks: list[int] = []
    for mid in missing_ids:
        row = existing[mid]
        is_anno_owned = row.owner_id is not None and row.owner_id in (row.job.annotator_id, row.annotator_id)
        if not row.is_auto_qc and not is_anno_owned and row.job.status in ANNO_JOB_STATUSES:
            if not row.source_missing or not row.tampered:
                row.source_missing = True
                row.tampered = True
                to_update.append(row)
        else:
            delete_pks.append(row.pk)

    if to_create:
        CvatIssue.objects.bulk_create(to_create)
    if to_update:
        CvatIssue.objects.bulk_update(to_update, list(update_fields_set))
    if delete_pks:
        CvatIssue.objects.filter(pk__in=delete_pks).delete()

    return {"issues": len(seen), "issues_created": len(to_create)}


def qc1_errors(project, annotator, since):
    """Issue tính là lỗi của `annotator` từ `since`: người viết có vai trò QC1 trong organization và không phải
    chính Anno đó (ĐỀ XUẤT)."""
    qc1 = RoleAssignment.objects.filter(project=project, role=Role.QC1).values("user")
    return (
        CvatIssue.objects.filter(
            job__project=project, annotator=annotator, created_at__gte=since, owner__in=qc1, is_auto_qc=False
        )
        .exclude(owner=annotator)
        .select_related("job")
    )
