"""Đồng bộ issue (ghi chú lỗi QC trên CVAT) về VanoHub — nguồn cho "Số lỗi sai" của Anno.

Mỗi lượt đồng bộ đầy đủ: 2 lệnh CVAT cho cả organization (danh sách issue + danh sách comment).
Thêm issue mới, cập nhật trạng thái đã xử lý / nội dung, xoá issue không còn trên CVAT.
"""

from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from accounts.models import Role, RoleAssignment
from jobs.models import CvatIssue, Job
from quality.issue_envelope import decode_3d_position, parse_envelope, should_skip_preqc

from .models import CvatAccount


def _is_auto_qc(issue, message: str, env: dict | None = None) -> bool:
    """Issue thuộc Auto QC / pre-QC (bot, tiền tố [AUTO-QC], hoặc [REF:auto:/preqc:]) — tách khỏi Issue QC."""
    owner_username = ((issue.get("owner") or {}).get("username") or "").strip()
    if settings.AUTO_QC_BOT and owner_username == settings.AUTO_QC_BOT:
        return True
    if message.lstrip().upper().startswith("[AUTO-QC]"):
        return True
    parsed = env if env is not None else parse_envelope(message)
    return should_skip_preqc(parsed)


def sync_issues(project, client):
    """Trả về {"issues": tổng số, "issues_created": số mới}."""
    if not project.cvat_org_slug:
        return {"issues": 0, "issues_created": 0}
    scope = {"org": project.cvat_org_slug}
    issues = client._get_all("issues", scope)
    first_comment = {}
    for comment in sorted(client._get_all("comments", scope), key=lambda c: (c.get("created_date") or "", c["id"])):
        first_comment.setdefault(comment.get("issue"), comment.get("message") or "")

    jobs = {j.cvat_job_id: j for j in Job.objects.filter(project=project, cvat_job_id__isnull=False)}
    users = {a.cvat_user_id: a.user_id for a in CvatAccount.objects.all()}
    existing = {i.cvat_issue_id: i for i in CvatIssue.objects.filter(job__project=project)}
    created = 0
    seen = set()
    for issue in issues:
        job = jobs.get(issue.get("job"))
        if job is None:
            continue
        seen.add(issue["id"])
        owner_cvat = (issue.get("owner") or {}).get("id")
        message = first_comment.get(issue["id"], "")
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
        fields = {
            "job": job,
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
            "cvat_resolved": cvat_res,
            "is_auto_qc": bot,
            "created_at": parse_datetime(issue.get("created_date") or "") or timezone.now(),
        }
        row = existing.get(issue["id"])
        if row is None:
            # Lỗi tính cho Anno đang giữ job lúc VanoHub thấy issue này.
            CvatIssue.objects.create(
                cvat_issue_id=issue["id"], annotator_id=job.annotator_id, resolved=cvat_res, **fields
            )
            created += 1
        else:
            # Khi VanoHub chưa ghi đè (resolved_by_id is None), đồng bộ resolved theo CVAT;
            # khi QC/PM đã quyết định trên VanoHub, giữ nguyên resolved (chỉ cập nhật cvat_resolved).
            if row.resolved_by_id is None:
                fields["resolved"] = cvat_res
            if any(getattr(row, k) != v for k, v in fields.items() if k != "job"):
                for key, value in fields.items():
                    setattr(row, key, value)
                row.save()
    CvatIssue.objects.filter(job__project=project).exclude(cvat_issue_id__in=seen).delete()
    return {"issues": len(seen), "issues_created": created}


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
