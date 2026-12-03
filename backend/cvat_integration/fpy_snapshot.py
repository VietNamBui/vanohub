"""Chụp bất biến dữ liệu vòng 0 (tracks/shapes active frames + issues QC1) khi chốt `first_qc1_result`.

Đóng băng ngay tại thời điểm QC1 quyết định lần đầu để:
- Tránh bug lệch `rework_round` giữa `sync_job_states` (3s) và `sync_issues` (2m).
- Không bị nhiễm issue QC2 (vì QC1 và QC2 dùng chung stage `validation` trên CVAT).
- Miễn nhiễm với việc sửa/xóa comment hoặc issue trên CVAT sau khi đã reject vòng 0.
"""

from __future__ import annotations

import logging
import math
import re
from typing import Any

from django.conf import settings
from django.utils import timezone

from accounts.models import Role, RoleAssignment
from jobs.models import FirstQc1Result
from projects.models import ActivityLog
from quality.issue_envelope import decode_3d_position, parse_envelope, should_skip_preqc

from .client import CvatError
from .models import CvatAccount

logger = logging.getLogger(__name__)

_FRAME_STEP_RE = re.compile(r"step\s*=\s*(\d+)")


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    return None


def _compress_frames(frames: list[int]) -> list[list[int]]:
    """Nén danh sách frame đã sắp xếp tăng dần thành các đoạn [lo, hi]."""
    if not frames:
        return []
    spans: list[list[int]] = []
    lo = hi = frames[0]
    for f in frames[1:]:
        if f == hi + 1:
            hi = f
        else:
            spans.append([lo, hi])
            lo = hi = f
    spans.append([lo, hi])
    return spans


def _parse_frame_step(meta: dict[str, Any] | None) -> int:
    if not meta:
        return 1
    raw = str(meta.get("frame_filter") or "")
    m = _FRAME_STEP_RE.search(raw)
    return max(1, int(m.group(1))) if m else 1


def _resolve_meta_stop(meta: dict[str, Any] | None, fallback_stop: int | None, step: int) -> int | None:
    if not meta:
        return fallback_stop
    meta_stop = _int_or_none(meta.get("stop_frame"))
    size = _int_or_none(meta.get("size")) or 0
    if meta_stop is not None and (meta_stop > 0 or size <= 1):
        return min(fallback_stop, meta_stop) if fallback_stop is not None else meta_stop
    inc = meta.get("included_frames")
    if isinstance(inc, list):
        valid = [f for f in inc if isinstance(f, int) and not isinstance(f, bool)]
        return max(valid) if valid else None
    if fallback_stop is not None:
        return fallback_stop
    if size > 0:
        base = _int_or_none(meta.get("start_frame")) or 0
        return base + (size - 1) * step
    return None


def extract_active_frame_spans(
    annotations: dict[str, Any] | None,
    meta: dict[str, Any] | None = None,
    *,
    start_frame: int | None = None,
    stop_frame: int | None = None,
) -> dict[str, Any]:
    """Tách tập frame hoạt động của từng track (`tracks`) và shape (`shapes`) theo đúng ngữ nghĩa CVAT.

    Trả về:
        {
            "tracks": {"<track_id>": [[lo, hi], ...]},
            "shapes": {"<shape_id>": [frame]},
            "meta": {"start_frame": ..., "stop_frame": ..., "frame_step": ...},
        }
    """
    data = annotations or {}
    step = _parse_frame_step(meta)
    meta_start = _int_or_none(meta.get("start_frame")) if meta else None
    if start_frame is not None and meta_start is not None:
        resolved_start: int | None = max(start_frame, meta_start)
    else:
        resolved_start = start_frame if start_frame is not None else meta_start
    resolved_stop = _resolve_meta_stop(meta, stop_frame, step)
    base_frame = resolved_start or 0

    deleted_set = {
        f for f in ((meta or {}).get("deleted_frames") or ()) if isinstance(f, int) and not isinstance(f, bool)
    }
    raw_included = (meta or {}).get("included_frames")
    included_set: set[int] | None = None
    if isinstance(raw_included, list):
        included_set = {
            f
            for f in raw_included
            if isinstance(f, int)
            and not isinstance(f, bool)
            and f not in deleted_set
            and (step == 1 or (f - base_frame) % step == 0)
        }
    max_included = max(included_set) if included_set else None

    def _active_in_range(lo: int, hi: int) -> list[int]:
        if resolved_start is not None:
            lo = max(lo, resolved_start)
        if resolved_stop is not None:
            hi = min(hi, resolved_stop)
        if hi < lo:
            return []
        if included_set is not None:
            return sorted(f for f in included_set if lo <= f <= hi)
        if step == 1:
            return [f for f in range(lo, hi + 1) if f not in deleted_set]
        first_valid = base_frame + math.ceil((lo - base_frame) / step) * step
        if first_valid > hi:
            return []
        return [f for f in range(first_valid, hi + 1, step) if f not in deleted_set]

    tracks_out: dict[str, list[list[int]]] = {}
    for track in data.get("tracks") or ():
        if not isinstance(track, dict):
            continue
        tid = _int_or_none(track.get("id"))
        if tid is None or tid < 1:
            continue
        raw_kfs = track.get("shapes")
        if not isinstance(raw_kfs, list) or not raw_kfs:
            # Fallback cho fixture tối giản không chứa shapes keyframes
            if resolved_start is not None and resolved_stop is not None:
                frames = _active_in_range(resolved_start, resolved_stop)
                if frames:
                    tracks_out[str(tid)] = _compress_frames(frames)
            continue
        by_frame: dict[int, dict[str, Any]] = {}
        for kf in raw_kfs:
            if not isinstance(kf, dict):
                continue
            f = _int_or_none(kf.get("frame"))
            if f is not None:
                by_frame[f] = kf
        if not by_frame:
            continue
        ordered = sorted(by_frame)
        active: list[int] = []
        for k_idx, f_start in enumerate(ordered):
            kf = by_frame[f_start]
            if kf.get("outside") is True:
                continue
            if k_idx + 1 < len(ordered):
                f_end = ordered[k_idx + 1] - 1
            elif resolved_stop is not None:
                f_end = resolved_stop
            elif max_included is not None:
                f_end = max(max_included, f_start)
            else:
                f_end = f_start
            active.extend(_active_in_range(f_start, f_end))
        if active:
            tracks_out[str(tid)] = _compress_frames(sorted(set(active)))

    shapes_out: dict[str, list[int]] = {}
    for shape in data.get("shapes") or ():
        if not isinstance(shape, dict) or shape.get("outside") is True:
            continue
        sid = _int_or_none(shape.get("id"))
        f = _int_or_none(shape.get("frame"))
        if sid is None or sid < 1 or f is None:
            continue
        if _active_in_range(f, f):
            shapes_out[str(sid)] = [f]

    return {
        "tracks": tracks_out,
        "shapes": shapes_out,
        "meta": {
            "start_frame": resolved_start,
            "stop_frame": resolved_stop,
            "frame_step": step,
        },
    }


def _first_comment_message(comments: list[dict[str, Any]]) -> str:
    if not comments:
        return ""
    ordered = sorted(comments, key=lambda c: (c.get("created_date") or "", c.get("id") or 0))
    return str(ordered[0].get("message") or "")


def _is_auto_qc_issue(issue: dict[str, Any], message: str, env: dict[str, Any], auto_qc_bot: str) -> bool:
    owner_username = ((issue.get("owner") or {}).get("username") or "").strip()
    if auto_qc_bot and owner_username == auto_qc_bot:
        return True
    if message.lstrip().upper().startswith("[AUTO-QC]"):
        return True
    return should_skip_preqc(env)


def _default_issue_counts(raw_total: int = 0) -> dict[str, int]:
    return {
        "raw_total": raw_total,
        "valid_qc1": 0,
        "clarification_issues": 0,
        "unmapped": 0,
        "skipped_resolved": 0,
        "skipped_auto_qc": 0,
        "skipped_annotator": 0,
        "skipped_non_qc1": 0,
        "unlinked_owner": 0,
    }


def build_issue_snapshot_entries(
    job: Any,
    raw_issues: list[dict[str, Any]],
    comments_by_issue: dict[int, str],
    *,
    qc1_user_ids: set[int],
    cvat_user_map: dict[int, int],
    auto_qc_bot: str = "",
    skip_resolved: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Lọc & chuẩn hóa danh sách issue QC1 vòng 0 của một job (loại Auto-QC, Anno tự ghi, unlinked)."""
    annotator_cvat_ids = {cid for cid, uid in cvat_user_map.items() if job.annotator_id and uid == job.annotator_id}
    valid_entries: list[dict[str, Any]] = []
    counts = _default_issue_counts(len(raw_issues))

    for issue in raw_issues:
        issue_id = _int_or_none(issue.get("id"))
        if issue_id is None:
            continue
        if skip_resolved and bool(issue.get("resolved")):
            counts["skipped_resolved"] += 1
            continue
        msg = comments_by_issue.get(issue_id, "")
        env = parse_envelope(msg)
        if _is_auto_qc_issue(issue, msg, env, auto_qc_bot):
            counts["skipped_auto_qc"] += 1
            continue

        owner_cvat_id = _int_or_none((issue.get("owner") or {}).get("id"))
        owner_id = cvat_user_map.get(owner_cvat_id) if owner_cvat_id is not None else None
        if (job.annotator_id and owner_id == job.annotator_id) or (
            owner_cvat_id is not None and owner_cvat_id in annotator_cvat_ids
        ):
            counts["skipped_annotator"] += 1
            continue
        if owner_id is None:
            counts["unlinked_owner"] += 1
            continue
        is_qc1_author = owner_id in qc1_user_ids or (
            job.qc1_reviewer_id is not None and owner_id == job.qc1_reviewer_id
        )
        if not is_qc1_author:
            counts["skipped_non_qc1"] += 1
            continue

        try:
            _, tid, sid = decode_3d_position(issue.get("position"))
        except ValueError:
            tid, sid = None, None

        frame = _int_or_none(issue.get("frame"))
        if frame is None or frame < 0:
            frame = 0
        span = env.get("frames_span")
        f_start = span[0] if span else None
        f_end = span[1] if span else None
        eff_code = str(env.get("eff_code") or "")
        primary_category = str(env.get("primary_category") or "")
        severity = str(env.get("severity") or "minor")
        is_clarification = eff_code in ("CLS-UNK", "CLS-UNCL") or bool(env.get("is_clarification"))
        is_missing = eff_code == "EXI-MISS" and tid is None and sid is None
        raw_verdict = str((env.get("params") or {}).get("verdict") or "").strip().lower()
        verdict = (
            "clarification" if is_clarification else ("edge" if (raw_verdict == "edge" and not is_missing) else "fail")
        )
        unmapped = tid is None and sid is None and not is_missing and not is_clarification

        counts["valid_qc1"] += 1
        if is_clarification:
            counts["clarification_issues"] += 1
        if unmapped:
            counts["unmapped"] += 1
        valid_entries.append(
            {
                "cvat_issue_id": issue_id,
                "track_id": tid,
                "shape_id": sid,
                "frame": frame,
                "frame_start": f_start,
                "frame_end": f_end,
                "verdict": verdict,
                "is_clarification": is_clarification,
                "is_missing_object": is_missing,
                "unmapped": unmapped,
                "owner_id": owner_id,
                "owner_cvat_id": owner_cvat_id,
                "defect_code": eff_code,
                "primary_category": primary_category,
                "severity": severity,
            }
        )

    return valid_entries, counts


def _call_cvat(fn: Any, *args: Any, **budget_kwargs: Any) -> Any:
    """Truyền timeout/max_duration_seconds cho CvatClient thực, tự fallback nếu test stub không nhận kwargs."""
    clean_kwargs = {k: v for k, v in budget_kwargs.items() if v is not None}
    if not clean_kwargs:
        return fn(*args)
    try:
        return fn(*args, **clean_kwargs)
    except TypeError:
        return fn(*args)


def _load_comments_by_issue(
    client: Any,
    job_id: int,
    raw_issues: list[dict[str, Any]],
    *,
    timeout: float | int | None = None,
    max_duration_seconds: float | None = None,
    strict: bool = False,
) -> dict[int, str]:
    """Đọc comment đầu của mọi issue trong job ưu tiên bằng 1 lượt `list_job_comments` (fallback `list_issue_comments`)."""
    comments_by_issue: dict[int, str] = {}
    batch_err: CvatError | None = None
    if hasattr(client, "list_job_comments"):
        try:
            batch_comments = _call_cvat(
                client.list_job_comments,
                job_id,
                timeout=timeout,
                max_duration_seconds=max_duration_seconds,
            )
        except CvatError as exc:
            batch_err = exc
            batch_comments = None
        if isinstance(batch_comments, list):
            ordered = sorted(
                (c for c in batch_comments if isinstance(c, dict)),
                key=lambda c: (c.get("created_date") or "", _int_or_none(c.get("id")) or 0),
            )
            for comment in ordered:
                iid = _int_or_none(comment.get("issue"))
                if iid is not None:
                    comments_by_issue.setdefault(iid, str(comment.get("message") or ""))
            return comments_by_issue

    if hasattr(client, "list_issue_comments"):
        for raw in raw_issues:
            iid = _int_or_none(raw.get("id"))
            if iid is None:
                continue
            try:
                per_issue = _call_cvat(
                    client.list_issue_comments,
                    iid,
                    timeout=timeout,
                    max_duration_seconds=max_duration_seconds,
                )
                comments_by_issue[iid] = _first_comment_message(per_issue) if isinstance(per_issue, list) else ""
            except CvatError:
                if strict:
                    raise
                comments_by_issue[iid] = ""
        return comments_by_issue

    if strict and batch_err is not None:
        raise batch_err
    return comments_by_issue


def prefetch_first_qc1_snapshot_inputs(
    client: Any,
    cvat_job_id: int,
    *,
    annotations: dict[str, Any] | None = None,
    timeout: float | int | None = None,
    max_duration_seconds: float | None = None,
) -> dict[str, Any]:
    """Đọc toàn bộ dữ liệu CVAT cần cho snapshot vòng 0 (gọi ngoài transaction DB để không giữ row lock).

    Ném `CvatError` nếu `annotations`, `issues` hoặc `comments` lỗi mạng để tránh ghi snapshot rỗng giả.
    """
    ann_data = annotations
    if ann_data is None:
        ann_data = _call_cvat(client.get_job_annotations, cvat_job_id, timeout=timeout)

    meta: dict[str, Any] | None = None
    if hasattr(client, "get_job_meta"):
        try:
            raw_meta = _call_cvat(client.get_job_meta, cvat_job_id, timeout=timeout)
            meta = raw_meta if isinstance(raw_meta, dict) else None
        except CvatError:
            meta = None

    raw_issues: list[dict[str, Any]] = []
    comments_by_issue: dict[int, str] = {}
    if hasattr(client, "list_job_issues"):
        fetched_issues = _call_cvat(
            client.list_job_issues,
            cvat_job_id,
            timeout=timeout,
            max_duration_seconds=max_duration_seconds,
        )
        if isinstance(fetched_issues, list) and fetched_issues:
            raw_issues = fetched_issues
            comments_by_issue = _load_comments_by_issue(
                client,
                cvat_job_id,
                raw_issues,
                timeout=timeout,
                max_duration_seconds=max_duration_seconds,
                strict=True,
            )

    return {
        "annotations": ann_data,
        "meta": meta,
        "raw_issues": raw_issues,
        "comments_by_issue": comments_by_issue,
    }


def _build_snapshot_issues_from_raw(
    job: Any,
    result: str,
    raw_issues: list[dict[str, Any]],
    comments_by_issue: dict[int, str],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    if not raw_issues:
        return [], _default_issue_counts()
    qc1_user_ids = set(
        RoleAssignment.objects.filter(project=job.project, role=Role.QC1).values_list("user_id", flat=True)
    )
    cvat_user_map = dict(CvatAccount.objects.values_list("cvat_user_id", "user_id"))
    return build_issue_snapshot_entries(
        job,
        raw_issues,
        comments_by_issue,
        qc1_user_ids=qc1_user_ids,
        cvat_user_map=cvat_user_map,
        auto_qc_bot=getattr(settings, "AUTO_QC_BOT", "") or "",
        skip_resolved=(result == FirstQc1Result.PASS),
    )


def capture_first_qc1_snapshot(
    job: Any,
    result: str,
    *,
    client: Any = None,
    actor: Any = None,
    now: Any = None,
    annotations: dict[str, Any] | None = None,
    prefetched: dict[str, Any] | None = None,
    strict: bool = False,
) -> bool:
    """Ghi 1 lần bất biến `first_qc1_result`, `first_qc1_decided_at` và `first_qc1_fpy_snapshot` ở vòng 0.

    Trả về True nếu vừa chốt quyết định vòng 0, False nếu job đã từng có kết quả QC1 đầu hoặc đã rework.
    Khi `strict=True`, bất kỳ `CvatError` nào cũng được ném ra TRƯỚC khi gán `first_qc1_result` để không kẹt
    bản ghi mất snapshot hoặc sinh FPY 100% giả do rỗng danh sách issue.
    """
    if job.first_qc1_result or job.rework_round > 0:
        return False
    if result not in (FirstQc1Result.PASS, FirstQc1Result.REJECT):
        return False

    decided_at = now or timezone.now()

    if prefetched is None and (client is None or not job.cvat_job_id):
        job.first_qc1_result = result
        job.first_qc1_decided_at = decided_at
        return True

    if prefetched is not None:
        ann_data = prefetched.get("annotations")
        meta = prefetched.get("meta")
        raw_issues = prefetched.get("raw_issues") or []
        comments_by_issue = prefetched.get("comments_by_issue") or {}
    else:
        if annotations is None and not hasattr(client, "get_job_annotations"):
            job.first_qc1_result = result
            job.first_qc1_decided_at = decided_at
            return True
        try:
            fetched = prefetch_first_qc1_snapshot_inputs(client, job.cvat_job_id, annotations=annotations)
        except CvatError as exc:
            logger.warning("FPY snapshot: không đọc đủ dữ liệu CVAT cho job %s: %s", job.cvat_job_id, exc)
            if strict:
                raise
            job.first_qc1_result = result
            job.first_qc1_decided_at = decided_at
            return True
        ann_data = fetched["annotations"]
        meta = fetched["meta"]
        raw_issues = fetched["raw_issues"]
        comments_by_issue = fetched["comments_by_issue"]

    job.first_qc1_result = result
    job.first_qc1_decided_at = decided_at

    start_f = job.cvat_start_frame
    stop_f = (start_f + job.frame_count - 1) if job.frame_count else None
    geometry = extract_active_frame_spans(ann_data, meta, start_frame=start_f, stop_frame=stop_f)
    issues_entries, issue_counts = _build_snapshot_issues_from_raw(job, result, raw_issues, comments_by_issue)

    job.first_qc1_fpy_snapshot = {
        "version": 1,
        "result": result,
        "tracks": geometry["tracks"],
        "shapes": geometry["shapes"],
        "meta": geometry["meta"],
        "issues": issues_entries,
        "counts": issue_counts,
    }
    if job.pk:
        ActivityLog.record(
            project=job.project,
            actor=actor,
            action="job.first_qc1_snapshot",
            target=job,
            job=job,
            after={
                "result": result,
                "tracks": len(geometry["tracks"]),
                "shapes": len(geometry["shapes"]),
                **issue_counts,
            },
            note=f"Chụp dữ liệu FPY vòng 0 ({result}): {len(geometry['tracks'])} track, {issue_counts['valid_qc1']} issue QC1",
        )
    return True
