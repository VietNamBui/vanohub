"""Tính FPY & Edge Deviance ở 3 cấp từ dữ liệu QC1 vòng 0 bất biến:

1. Từng `track_id` trong 1 job (frame-level của riêng track đó):
       FPY(track_id) = (F_track_r0 - F_fail_r0 - F_edge_r0) / F_track_r0 × 100%
       Edge Deviance(track_id) = F_edge_r0 / F_track_r0 × 100%

2. Toàn bộ 1 job — và gom lên Batch / Dataset / Project bằng micro-average (`CL14`):
       FPY_track = (T_r0 - T_fail_r0 - T_edge_r0) / (T_r0 + T_missing_r0) × 100%
       Edge Deviance_track = T_edge_r0 / (T_r0 + T_missing_r0) × 100%

3. Theo job trong Batch / Dataset / Project (`CL01`):
       FPY_job = Job pass QC1 đầu / Job có kết quả QC1 đầu × 100%
       Edge Deviance_job = Job reject vòng 0 chỉ do Edge / Job có kết quả QC1 đầu × 100%
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from jobs.models import FirstQc1Result, Job, JobStatus
from projects.models import ActivityLog

QC1_STATES = {JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING}
REACHED_QC2 = {JobStatus.PENDING_QC2, JobStatus.APPROVED, JobStatus.DELIVERED}


def _pct(part: int, whole: int) -> float | None:
    return round(part * 100 / whole, 1) if whole > 0 else None


def _expand_spans(spans: Any) -> set[int]:
    """Bung danh sách đoạn [[lo, hi], ...] hoặc danh sách frame [f, ...] thành tập frame nguyên."""
    frames: set[int] = set()
    if not isinstance(spans, list):
        return frames
    for item in spans:
        if isinstance(item, int) and not isinstance(item, bool):
            frames.add(item)
        elif (
            isinstance(item, (list, tuple))
            and len(item) == 2
            and isinstance(item[0], int)
            and isinstance(item[1], int)
            and not isinstance(item[0], bool)
            and not isinstance(item[1], bool)
        ):
            lo, hi = item[0], item[1]
            if hi >= lo:
                frames.update(range(lo, hi + 1))
    return frames


def _issue_frames(issue: dict[str, Any], active_frames: set[int]) -> set[int]:
    """Lấy tập frame lỗi của một issue giao với tập frame hoạt động thực tế của đối tượng."""
    f_start = issue.get("frame_start")
    f_end = issue.get("frame_end")
    if (
        isinstance(f_start, int)
        and isinstance(f_end, int)
        and not isinstance(f_start, bool)
        and not isinstance(f_end, bool)
        and f_end >= f_start
    ):
        return {f for f in active_frames if f_start <= f <= f_end}
    frame = issue.get("frame")
    if isinstance(frame, int) and not isinstance(frame, bool) and frame in active_frames:
        return {frame}
    return set()


def evaluate_job_fpy(job: Job) -> dict[str, Any]:
    """Tính FPY cấp Job (CL14) và chi tiết từng `track_id` (cấp 1) cho một Job."""
    snapshot = job.first_qc1_fpy_snapshot
    if not isinstance(snapshot, dict):
        return {
            "measured": False,
            "first_qc1_result": job.first_qc1_result or None,
            "first_qc1_decided_at": job.first_qc1_decided_at,
            "fpy": None,
            "edge_deviance": None,
            "fail_rate": None,
            "pass_plus_edge": None,
            "total_tracks": 0,
            "missing_tracks": 0,
            "denominator": 0,
            "passed_tracks": 0,
            "edge_tracks": 0,
            "fail_tracks": 0,
            "clarification_issues": 0,
            "unmapped_issues": 0,
            "unlinked_owner_issues": 0,
            "tracks": [],
        }

    raw_tracks = snapshot.get("tracks") or {}
    raw_shapes = snapshot.get("shapes") or {}
    raw_issues = snapshot.get("issues") or []
    counts_meta = snapshot.get("counts") or {}

    # Định danh tách biệt ("track", id) và ("shape", id) để không bao giờ va chạm số ID giữa track & shape.
    entities: dict[tuple[str, int], set[int]] = {}
    for tid_str, spans in raw_tracks.items():
        try:
            tid = int(tid_str)
        except TypeError, ValueError:
            continue
        active = _expand_spans(spans)
        if active:
            entities[("track", tid)] = active
    for sid_str, spans in raw_shapes.items():
        try:
            sid = int(sid_str)
        except TypeError, ValueError:
            continue
        active = _expand_spans(spans)
        if active:
            entities[("shape", sid)] = active

    fail_frames_by_entity: dict[tuple[str, int], set[int]] = defaultdict(set)
    edge_frames_by_entity: dict[tuple[str, int], set[int]] = defaultdict(set)
    # Ghi nhận verdict cấp track kể cả khi issue neo vào track_id ở frame biên ngoài active_frames.
    entity_has_fail: set[tuple[str, int]] = set()
    entity_has_edge: set[tuple[str, int]] = set()
    missing_issue_ids: set[int] = set()
    missing_fallback = 0
    clarification_issues = 0
    unmapped_issues = 0

    for issue in raw_issues:
        if not isinstance(issue, dict):
            continue
        if issue.get("is_clarification") or issue.get("verdict") == "clarification":
            clarification_issues += 1
            continue
        if issue.get("is_missing_object"):
            cid = issue.get("cvat_issue_id")
            if isinstance(cid, int):
                missing_issue_ids.add(cid)
            else:
                missing_fallback += 1
            continue

        raw_tid = issue.get("track_id")
        raw_sid = issue.get("shape_id")
        key: tuple[str, int] | None = None
        if isinstance(raw_tid, int) and not isinstance(raw_tid, bool):
            key = ("track", raw_tid)
        elif isinstance(raw_sid, int) and not isinstance(raw_sid, bool):
            key = ("shape", raw_sid)

        if key is None or key not in entities:
            unmapped_issues += 1
            continue

        verdict = "edge" if issue.get("verdict") == "edge" else "fail"
        hit_frames = _issue_frames(issue, entities[key])
        if verdict == "fail":
            entity_has_fail.add(key)
            fail_frames_by_entity[key].update(hit_frames)
        else:
            entity_has_edge.add(key)
            edge_frames_by_entity[key].update(hit_frames)

    t_pass = t_edge = t_fail = 0
    track_rows: list[dict[str, Any]] = []
    for (kind, obj_id), active_frames in sorted(
        entities.items(), key=lambda kv: (0 if kv[0][0] == "track" else 1, kv[0][1])
    ):
        f_total = len(active_frames)
        f_fail_set = fail_frames_by_entity[(kind, obj_id)]
        f_edge_only_set = edge_frames_by_entity[(kind, obj_id)] - f_fail_set
        f_fail = len(f_fail_set)
        f_edge = len(f_edge_only_set)
        f_pass = max(0, f_total - f_fail - f_edge)

        if (kind, obj_id) in entity_has_fail or f_fail > 0:
            status = "fail"
            t_fail += 1
        elif (kind, obj_id) in entity_has_edge or f_edge > 0:
            status = "edge"
            t_edge += 1
        else:
            status = "pass"
            t_pass += 1

        track_rows.append(
            {
                "kind": kind,
                "track_id": obj_id if kind == "track" else None,
                "shape_id": obj_id if kind == "shape" else None,
                "object_id": obj_id,
                "status": status,
                "active_frames": f_total,
                "pass_frames": f_pass,
                "edge_frames": f_edge,
                "fail_frames": f_fail,
                "fpy": _pct(f_pass, f_total),
                "edge_deviance": _pct(f_edge, f_total),
                "fail_rate": _pct(f_fail, f_total),
                "pass_plus_edge": _pct(f_pass + f_edge, f_total),
            }
        )

    t_r0 = len(entities)
    t_missing = len(missing_issue_ids) + missing_fallback
    denom = t_r0 + t_missing
    fail_total = t_fail + t_missing

    return {
        "measured": True,
        "first_qc1_result": job.first_qc1_result or snapshot.get("result") or None,
        "first_qc1_decided_at": job.first_qc1_decided_at,
        "fpy": _pct(t_pass, denom),
        "edge_deviance": _pct(t_edge, denom),
        "fail_rate": _pct(fail_total, denom),
        "pass_plus_edge": _pct(t_pass + t_edge, denom),
        "total_tracks": t_r0,
        "missing_tracks": t_missing,
        "denominator": denom,
        "passed_tracks": t_pass,
        "edge_tracks": t_edge,
        "fail_tracks": t_fail,
        "clarification_issues": clarification_issues or int(counts_meta.get("clarification_issues") or 0),
        "unmapped_issues": unmapped_issues,
        "unlinked_owner_issues": int(counts_meta.get("unlinked_owner") or 0),
        "tracks": track_rows,
    }


def _legacy_first_qc1_decisions(project: Any, job_ids: list[int]) -> dict[int, tuple[str, Any]]:
    """Fallback an toàn cho job cũ trước migration `first_qc1_result`: đọc quyết định QC1 đầu tiên từ ActivityLog."""
    if not job_ids:
        return {}
    first_by_job: dict[int, tuple[str, Any]] = {}
    logs = (
        ActivityLog.objects.filter(project=project, action="job.status", job_id__in=job_ids)
        .order_by("created_at", "id")
        .values_list("job_id", "before", "after", "created_at")
    )
    for job_id, before, after, created_at in logs:
        if job_id in first_by_job:
            continue
        b_status = (before or {}).get("status")
        a_status = (after or {}).get("status")
        if b_status in QC1_STATES and a_status == JobStatus.PENDING_QC2:
            first_by_job[job_id] = (FirstQc1Result.PASS, created_at)
        elif b_status in QC1_STATES and a_status == JobStatus.REWORK:
            first_by_job[job_id] = (FirstQc1Result.REJECT, created_at)
    return first_by_job


def _is_job_edge_only_reject(job: Job) -> bool:
    """True chỉ khi job bị QC1 reject vòng 0 với ≥ 1 issue lỗi hợp lệ (không tính câu hỏi làm rõ) và TOÀN BỘ đều là `verdict='edge'`."""
    snapshot = job.first_qc1_fpy_snapshot
    if not isinstance(snapshot, dict):
        return False
    issues = [
        iss
        for iss in (snapshot.get("issues") or [])
        if isinstance(iss, dict) and not iss.get("is_clarification") and iss.get("verdict") != "clarification"
    ]
    if not issues:
        return False
    return all(not iss.get("is_missing_object") and iss.get("verdict") == "edge" for iss in issues)


def _resolve_job_first_decision(job: Job, legacy_map: dict[int, tuple[str, Any]]) -> tuple[str | None, Any]:
    if job.first_qc1_result in (FirstQc1Result.PASS, FirstQc1Result.REJECT):
        return job.first_qc1_result, job.first_qc1_decided_at or job.qc1_completed_at or job.status_changed_at
    if job.pk in legacy_map:
        return legacy_map[job.pk]
    if job.status in REACHED_QC2 and job.rework_round == 0:
        return FirstQc1Result.PASS, job.qc1_completed_at or job.status_changed_at
    return None, None


def first_qc1_pass_counts_by_annotator(project: Any, *, start: Any = None, end: Any = None) -> dict[int, list[int]]:
    """Đếm [đạt QC1 lần đầu, tổng job đã chốt QC1 đầu] theo `annotator_id`, dùng chung logic với `aggregate_fpy`."""
    jobs = list(
        Job.objects.filter(project=project, annotator__isnull=False).only(
            "id",
            "annotator_id",
            "status",
            "rework_round",
            "first_qc1_result",
            "first_qc1_decided_at",
            "qc1_completed_at",
            "status_changed_at",
        )
    )
    legacy_map = _legacy_first_qc1_decisions(project, [j.pk for j in jobs if not j.first_qc1_result])
    counts: dict[int, list[int]] = {}
    for job in jobs:
        if job.annotator_id is None:
            continue
        decision, decided_at = _resolve_job_first_decision(job, legacy_map)
        if decision is None:
            continue
        if start is not None and (decided_at is None or decided_at < start):
            continue
        if end is not None and (decided_at is None or decided_at >= end):
            continue
        entry = counts.setdefault(job.annotator_id, [0, 0])
        entry[0] += decision == FirstQc1Result.PASS
        entry[1] += 1
    return counts


def _finalize_job_fpy(passed: int, edge_only: int, failed: int) -> dict[str, Any]:
    total = passed + edge_only + failed
    return {
        "value": _pct(passed, total),
        "edge_deviance": _pct(edge_only, total),
        "fail_rate": _pct(failed, total),
        "pass_plus_edge": _pct(passed + edge_only, total),
        "passed": passed,
        "edge_only": edge_only,
        "failed": failed,
        "total": total,
    }


def _finalize_track_fpy(
    t_pass: int,
    t_edge: int,
    t_fail: int,
    t_missing: int,
    t_r0: int,
    unmapped: int,
    unlinked: int,
    measured_jobs: int,
    total_decided_jobs: int,
) -> dict[str, Any]:
    denom = t_r0 + t_missing
    fail_total = t_fail + t_missing
    return {
        "value": _pct(t_pass, denom),
        "edge_deviance": _pct(t_edge, denom),
        "fail_rate": _pct(fail_total, denom),
        "pass_plus_edge": _pct(t_pass + t_edge, denom),
        "passed_tracks": t_pass,
        "edge_tracks": t_edge,
        "fail_tracks": t_fail,
        "missing_tracks": t_missing,
        "total_tracks": t_r0,
        "denominator": denom,
        "unmapped_issues": unmapped,
        "unlinked_owner_issues": unlinked,
        "measured_jobs": measured_jobs,
        "total_decided_jobs": total_decided_jobs,
    }


def aggregate_fpy(
    project: Any,
    jobs: Iterable[Job],
    *,
    start: Any = None,
    end: Any = None,
    include_breakdowns: bool = False,
    legacy_map: dict[int, tuple[str, Any]] | None = None,
) -> dict[str, Any]:
    """Tổng hợp FPY cấp Job (CL01) và cấp Cuboid/Track micro-average (CL14) kèm Edge Deviance.

    Nếu có `start` (và tùy chọn `end`), chỉ tính các job có thời điểm chốt quyết định QC1 đầu tiên
    nằm trong `[start, end)`.
    """
    job_list = list(jobs)
    if legacy_map is None:
        legacy_ids = [j.pk for j in job_list if not j.first_qc1_result]
        legacy_map = _legacy_first_qc1_decisions(project, legacy_ids)

    j_pass = j_edge = j_fail = 0
    t_pass = t_edge = t_fail = t_missing = t_r0 = unmapped = unlinked = measured = 0

    batch_acc: dict[int, dict[str, Any]] = {}
    dataset_acc: dict[int, dict[str, Any]] = {}

    def _bucket(
        store: dict[int, dict[str, Any]], key: int, name: str, extra: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        b = store.get(key)
        if b is None:
            b = {
                "id": key,
                "name": name,
                **(extra or {}),
                "j_pass": 0,
                "j_edge": 0,
                "j_fail": 0,
                "t_pass": 0,
                "t_edge": 0,
                "t_fail": 0,
                "t_missing": 0,
                "t_r0": 0,
                "unmapped": 0,
                "unlinked": 0,
                "measured": 0,
            }
            store[key] = b
        return b

    for job in job_list:
        decision, decided_at = _resolve_job_first_decision(job, legacy_map)
        if decision is None:
            continue
        if start is not None and (decided_at is None or decided_at < start):
            continue
        if end is not None and (decided_at is None or decided_at >= end):
            continue

        if decision == FirstQc1Result.PASS:
            j_pass += 1
            j_kind = "j_pass"
        elif _is_job_edge_only_reject(job):
            j_edge += 1
            j_kind = "j_edge"
        else:
            j_fail += 1
            j_kind = "j_fail"

        ev = evaluate_job_fpy(job) if job.first_qc1_fpy_snapshot else None
        if ev and ev["measured"]:
            measured += 1
            t_pass += ev["passed_tracks"]
            t_edge += ev["edge_tracks"]
            t_fail += ev["fail_tracks"]
            t_missing += ev["missing_tracks"]
            t_r0 += ev["total_tracks"]
            unmapped += ev["unmapped_issues"]
            unlinked += ev["unlinked_owner_issues"]

        if include_breakdowns:
            b_name = getattr(getattr(job, "batch", None), "name", f"Task #{job.batch_id}")
            d_name = getattr(getattr(job, "dataset", None), "name", f"Project #{job.dataset_id}")
            bb = _bucket(batch_acc, job.batch_id, b_name, {"dataset_id": job.dataset_id, "dataset_name": d_name})
            db = _bucket(dataset_acc, job.dataset_id, d_name)
            for acc in (bb, db):
                acc[j_kind] += 1
                if ev and ev["measured"]:
                    acc["measured"] += 1
                    acc["t_pass"] += ev["passed_tracks"]
                    acc["t_edge"] += ev["edge_tracks"]
                    acc["t_fail"] += ev["fail_tracks"]
                    acc["t_missing"] += ev["missing_tracks"]
                    acc["t_r0"] += ev["total_tracks"]
                    acc["unmapped"] += ev["unmapped_issues"]
                    acc["unlinked"] += ev["unlinked_owner_issues"]

    total_decided = j_pass + j_edge + j_fail
    out: dict[str, Any] = {
        "job_fpy": _finalize_job_fpy(j_pass, j_edge, j_fail),
        "track_fpy": _finalize_track_fpy(
            t_pass, t_edge, t_fail, t_missing, t_r0, unmapped, unlinked, measured, total_decided
        ),
    }

    if include_breakdowns:

        def _serialize_groups(store: dict[int, dict[str, Any]], include_dataset: bool) -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            for item in sorted(store.values(), key=lambda x: (x.get("dataset_name", ""), x["name"])):
                decided = item["j_pass"] + item["j_edge"] + item["j_fail"]
                row = {
                    "id": item["id"],
                    "name": item["name"],
                    "job_fpy": _finalize_job_fpy(item["j_pass"], item["j_edge"], item["j_fail"]),
                    "track_fpy": _finalize_track_fpy(
                        item["t_pass"],
                        item["t_edge"],
                        item["t_fail"],
                        item["t_missing"],
                        item["t_r0"],
                        item["unmapped"],
                        item["unlinked"],
                        item["measured"],
                        decided,
                    ),
                }
                if include_dataset:
                    row["dataset_id"] = item["dataset_id"]
                    row["dataset_name"] = item["dataset_name"]
                rows.append(row)
            return rows

        out["by_batch"] = _serialize_groups(batch_acc, include_dataset=True)
        out["by_dataset"] = _serialize_groups(dataset_acc, include_dataset=False)

    return out
