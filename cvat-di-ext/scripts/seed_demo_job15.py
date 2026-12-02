#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Idempotent Round-2 Defect Management Demo Baseline Seeder for Task #14 / Job #15.

Usage (from repo root):
    docker exec -i cvat_server /opt/venv/bin/python - < scripts/seed_demo_job15.py
    docker exec -i cvat_server /opt/venv/bin/python - --dry-run < scripts/seed_demo_job15.py

Privacy guarantee:
    Strictly metadata, 9-DoF float coordinates, text notes, and deep-link bindings only.
    Zero screenshots, zero image data URIs, zero sensor pixel exports.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

import django

if not os.environ.get("DJANGO_SETTINGS_MODULE"):
    os.environ["DJANGO_SETTINGS_MODULE"] = "cvat.settings.production"
django.setup()

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import transaction

from cvat.apps.engine.models import (
    Comment,
    Issue,
    Job,
    Label,
    LabeledTrack,
    StageChoice,
    StateChoice,
    StatusChoice,
    Task,
)
from cvat_ext.defect_matrix import interpolate_track_poses
from cvat_ext.issue_category import clear_issue_category_cache, ensure_issue_category_meta
from cvat_ext.issue_gate import _collect_live_cuboid_pool, _required_faulty_track_frames
from cvat_ext.job_roster import clear_roster_cache
from cvat_ext.models import (
    IssueCategoryMeta,
    JobPipelineState,
    JobQcInspectionState,
    RulingPrecedent,
    TaskRoster,
)
from cvat_ext.precedents import create_or_update_precedent
from cvat_ext.qc_event_log import _job_log_file
from cvat_ext.snapshots import _job_dir, job_rows, read_snapshot, rows_digest, write_snapshot

TASK_ID = 14
JOB_ID = 15

ROLE_USERS = {
    "annotator": (94, "e2e_annotator"),
    "l1_qc": (95, "e2e_l1_qc"),
    "l2_qc": (97, "e2e_l2_qc"),
    "dept_head": (98, "e2e_dept_head"),
}

CANONICAL_ISSUE_IDS = (
    1246,
    1247,
    1248,
    1249,
    1250,
    1251,
    1259,
    1261,
    1262,
    1263,
    1265,
    1266,
    1267,
    1268,
    1281,
    1285,
    1320,
    1336,
    1338,
    1366,
    1392,
    1411,
)

# Open / unresolved tracks on Job #15 in Round 2 (286 leaves its last 3 required frames unchecked)
R2_OPEN_TRACK_IDS = (312, 259, 261, 264, 285, 286, 240, 379)
R2_PENDING_CHECK_TRACK_ID = 286
R2_PENDING_MISSING_COUNT = 3

TS_S0 = "2026-11-10T10:24:28.396326+00:00"
TS_PRELABEL_ISSUES = datetime(2026, 11, 10, 10, 30, 0, tzinfo=timezone.utc)
TS_S1 = "2026-11-12T09:00:00.000000+00:00"
TS_R1_ISSUES = datetime(2026, 11, 12, 9, 15, 0, tzinfo=timezone.utc)
TS_QC_FIXED = "2026-11-12T09:30:00.000000+00:00"
TS_S2 = "2026-11-12T09:45:00.000000+00:00"
TS_R1_REJECT = "2026-11-12T10:00:00.000000+00:00"
DT_R1_REJECT = datetime(2026, 11, 12, 10, 0, 0, tzinfo=timezone.utc)
DT_R2_REWORK = datetime(2026, 11, 15, 9, 30, 0, tzinfo=timezone.utc)

REJECTION_NOTE_TEXT = (
    "QC L1: Sửa 3 lỗi hình học còn mở (gồm Track #286 mở lại) và đổi nhãn Vehicle cho Track #285."
)

_LEADING_TAGS_RE = re.compile(
    r"^(?P<prefix>(?:\[(?:E[1-6]|[A-Z]{3}-[A-Z0-9]{2,8}|minor|major|critical|REF:[^\]\r\n]+)\])+)",
    re.IGNORECASE,
)
_TRAILING_TAGS_RE = re.compile(
    r"(?P<suffix>(?:\s*\[(?:PARAMS|FRAMES):[^\]\r\n]+\])*)\s*$",
    re.IGNORECASE,
)

# Domain-accurate Vietnamese 3D LiDAR QC descriptions (Waymo sloped-hill urban scene).
# Leading [CODE][severity][REF:...] and trailing [PARAMS:...]/[FRAMES:...] tags are NEVER modified.
VI_ISSUE_PROSE: dict[int, str] = {
    1246: (
        "Track #701 xuất hiện ngắn tại frame 0 (1 frame <= 6) nhưng chưa đóng cờ outside "
        "ngay sau frame 0 để kết thúc quỹ đạo."
    ),
    1247: "Hộp 3D trùng lặp / chồng lấn với Track #350 (khoảng cách tâm 0.40m) tại frame 0",
    1248: "Hộp 3D trùng lặp / chồng lấn với Track #276 (khoảng cách tâm 0.40m) tại frame 0",
    1249: (
        "Hộp 3D ảo (phantom): chỉ có 0 < 3 điểm phản xạ LiDAR liên tiếp trong 6 frame "
        "(frame 0..5) ở cự ly 41.7m"
    ),
    1250: (
        "Hộp 3D ảo (phantom): có 0 < 3 điểm phản xạ LiDAR trong 6 frame liên tiếp "
        "(frame 0..5) ở cự ly 47.0m"
    ),
    1251: (
        "Cụm điểm LiDAR thưa dưới tán cây ven đường nghi là hộp 3D thừa "
        "(0 < 3 điểm thân xe tại frame 0..5, cự ly 49.7m)"
    ),
    1259: (
        "Tâm hộp 3D ở cự ly 74.2m bị trôi vượt ngưỡng phạm vi gán nhãn cho phép 70.0m "
        "trên đoạn đường dốc"
    ),
    1261: (
        "Thể tích hộp Pedestrian 2.08m³ vượt nhẹ ngưỡng chuẩn [0.1..2.0]m³ do người đi bộ "
        "đeo ba lô lớn — cần siết sát biên ngang"
    ),
    1262: (
        "Tâm hộp Vehicle ở vùng viễn trường 75.7m lệch khỏi cụm phản xạ đuôi xe "
        "(vượt ngưỡng kiểm định 70.0m)"
    ),
    1263: (
        "Đáy hộp 3D nổi cao hơn mặt đường dốc cục bộ 0.15m và lệch góc hướng (yaw) 11.5° "
        "so với mặt bên thân xe — cần hạ sát vòng tia mặt đường LiDAR"
    ),
    1265: (
        "Tâm hộp 3D ở cự ly 71.3m bị kéo lệch về phía cảm biến do chỉ thấy phản xạ cản sau "
        "— cần ngoại suy đủ chiều dài xe trên dốc"
    ),
    1266: (
        "Đáy hộp 3D nổi cao hơn mặt đường cục bộ tại vệt bánh xe 0.26m trên đoạn dốc lên "
        "— cần hạ sát mặt phẳng LiDAR"
    ),
    1267: (
        "Đáy hộp 3D nổi cao hơn mặt đường cục bộ 0.24m và phân lớp nhầm xe tải nhỏ đỗ sát lề dốc "
        "— cần hạ sát mặt đường LiDAR và áp dụng phán quyết lớp Vehicle"
    ),
    1268: (
        "Đáy hộp 3D nổi cao hơn mặt đường cục bộ tại vệt bánh xe 0.28m và lệch góc yaw "
        "theo độ nghiêng sườn dốc — cần hạ sát mặt phẳng LiDAR xuyên suốt track"
    ),
    1281: (
        "Thể tích hộp Pedestrian 2.17m³ vượt ngưỡng chuẩn [0.1..2.0]m³ do biên hộp "
        "bao trùm cả điểm nhiễu vỉa hè"
    ),
    1285: (
        "Kích thước hộp Pedestrian bị phình dọc 1.32m (thể tích 2.37m³ > 2.0m³) "
        "do vệt điểm trễ chuyển động"
    ),
    1320: (
        "Kích thước Track #241 dao động 61.8% giữa các frame (> ngưỡng 4.0%) "
        "— vật thể rắn phải khóa kích thước cố định 5.00x2.13x1.70m"
    ),
    1336: (
        "Chiều cao hộp Vehicle bị cắt cụt còn 0.65m (tỷ lệ cao/rộng 0.31 ngoài khoảng [0.40..2.20]) "
        "làm mất phần mui xe"
    ),
    1338: (
        "Kích thước hộp 3D trên Track #240 co giãn bất thường giữa các keyframe (lệch > 4.0%) "
        "— cần khóa đồng nhất kích thước thân xe cứng 4.55x2.39x1.70m toàn track"
    ),
    1366: (
        "Đỉnh hộp Vehicle bị kéo cao 4.75m (tỷ lệ cao/rộng 2.21 > 2.20) "
        "do dính cụm điểm tán cây phía trên làn đường"
    ),
    1392: (
        "Cụm hộp 3D chồng lấn với Track #411 trên vỉa hè ở cự ly 31m "
        "(khoảng cách tâm 0.69m tại frame 54) do phản xạ đa đường"
    ),
    1411: (
        "Cụm cấu trúc cố định ven dốc ở cự ly 30m bị che khuất một phần "
        "— cần QC xác nhận phân lớp chính xác cho toàn bộ track"
    ),
}


def _localize_first_comment(iid: int, orig_msg: str) -> str:
    """Replaces ONLY the middle human-readable prose with Vietnamese while keeping
    leading `[CODE][severity][REF:...]` and trailing `[PARAMS:...]`/`[FRAMES:...]` intact."""
    prose = VI_ISSUE_PROSE.get(int(iid))
    raw = (orig_msg or "").strip()
    if not prose or not raw:
        return raw
    m_pre = _LEADING_TAGS_RE.match(raw)
    if not m_pre:
        return raw
    prefix = m_pre.group("prefix")
    rest = raw[m_pre.end() :]
    m_suf = _TRAILING_TAGS_RE.search(rest)
    suffix = m_suf.group("suffix").strip() if m_suf else ""
    if suffix:
        return f"{prefix} {prose} {suffix}"
    return f"{prefix} {prose}"


def _shift_track_shapes(
    row: dict[str, Any],
    *,
    dx: float = 0.0,
    dy: float = 0.0,
    dz: float = 0.0,
    dyaw_deg: float = 0.0,
    scale_dims: tuple[float, float, float] = (1.0, 1.0, 1.0),
    add_dims: tuple[float, float, float] = (0.0, 0.0, 0.0),
    max_frame: int | None = None,
) -> None:
    dyaw_rad = math.radians(dyaw_deg)
    for sh in row.get("shapes") or []:
        if max_frame is not None and int(sh.get("frame", 0)) > max_frame:
            continue
        pts = list(sh.get("points") or [])
        if len(pts) < 9:
            continue
        pts[0] = round(float(pts[0]) + dx, 6)
        pts[1] = round(float(pts[1]) + dy, 6)
        pts[2] = round(float(pts[2]) + dz, 6)
        pts[5] = round(float(pts[5]) + dyaw_rad, 6)
        pts[6] = round(max(0.25, float(pts[6]) * scale_dims[0] + add_dims[0]), 6)
        pts[7] = round(max(0.25, float(pts[7]) * scale_dims[1] + add_dims[1]), 6)
        pts[8] = round(max(0.25, float(pts[8]) * scale_dims[2] + add_dims[2]), 6)
        sh["points"] = pts


def _load_or_backup_pristine_s0(job: Any, dry_run: bool) -> list[dict[str, Any]]:
    sdir = _job_dir(JOB_ID)
    backup_path = sdir / "S0_pristine_backup.json"
    if backup_path.is_file():
        data = json.loads(backup_path.read_text(encoding="utf-8"))
        rows = data.get("rows") or []
        if len(rows) == 228:
            return rows

    s0_existing = read_snapshot(JOB_ID, "S0")
    if s0_existing and len(s0_existing.get("rows") or []) == 228:
        rows = copy.deepcopy(s0_existing["rows"])
    else:
        rows = job_rows(job)

    if not dry_run:
        sdir.mkdir(parents=True, exist_ok=True)
        backup_payload = {
            "job_id": JOB_ID,
            "stage": "S0_pristine_backup",
            "sha256": rows_digest(rows),
            "rows": rows,
        }
        backup_path.write_text(json.dumps(backup_payload, separators=(",", ":")), encoding="utf-8")
    return rows


def _restore_live_tracks_to_pristine(job: Any, s0_rows: list[dict[str, Any]]) -> int:
    """Restores any live track label or keyframe geometry altered during interactive E2E runs."""
    labels_by_name = {
        str(lbl.name): lbl for lbl in Label.objects.filter(task_id=job.segment.task_id)
    }
    s0_by_id = {int(r["id"]): r for r in s0_rows if r.get("kind") == "track"}
    restored = 0
    for trk in LabeledTrack.objects.filter(job=job).select_related("label").prefetch_related("shapes"):
        ref = s0_by_id.get(int(trk.id))
        if not ref:
            continue
        target_lbl = labels_by_name.get(str(ref.get("label") or ""))
        if target_lbl is not None and trk.label_id != target_lbl.id:
            trk.label = target_lbl
            trk.save(update_fields=["label"])
            restored += 1
        ref_shapes = {int(s["frame"]): s for s in (ref.get("shapes") or [])}
        for sh in trk.shapes.all():
            rsh = ref_shapes.get(int(sh.frame))
            if not rsh:
                continue
            raw_pts = [float(v) for v in list(sh.points)]
            rpts = [float(v) for v in rsh["points"][:9]]
            cpts = raw_pts[:9]
            tail = raw_pts[9:16] if len(raw_pts) >= 16 else [0.0] * 7
            if (
                len(raw_pts) != 16
                or len(cpts) != 9
                or any(abs(a - b) > 1e-5 for a, b in zip(rpts, cpts))
                or bool(sh.outside) != bool(rsh.get("outside", False))
                or bool(sh.occluded) != bool(rsh.get("occluded", False))
            ):
                sh.points = rpts + tail
                sh.outside = bool(rsh.get("outside", False))
                sh.occluded = bool(rsh.get("occluded", False))
                sh.save(update_fields=["points", "outside", "occluded"])
                restored += 1
    return restored


def _build_s0_and_s1_rows(
    pristine_rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Generates coherent S0 (pre-labels) and S1 (Round-1 annotator submit) relative to live DB (`pristine_rows`).

    Produces realistic 3-way S0 -> S1 -> S2/Live buckets without mutating live Waymo geometry:
      1. Good work (S0 != S1 == Live, 9 tracks / 72 boxes): prelabel defects fixed in Round 1 and kept by QC.
      2. Disagreement / iterative rework (S0 != S1 != Live, 4 tracks / 32 boxes): Round-1 edits further refined.
      3. Missed prelabel errors (S0 == S1 != Live, 8 tracks / 52 boxes): [QC-FIXED] tracks (394, 242),
         Round-2 genuine fixes #1263 (259), #1266 (264), #1267 (285), #1338 (240, TRK-SIZE >5% scale),
         #1268 (286 on frames < 15 so frame 0 is changed/TP while last 3 checkpoints [15, 18, 20] remain
         uninspected), plus #1265 (261, <2cm micro-edit / Rubber-Stamp Suspect showcase).
      4. Made worse & reverted (S0 == Live != S1, 1 track / 8 boxes): single background over-edit (249).
    """
    s0_rows = copy.deepcopy(pristine_rows)
    s1_rows = copy.deepcopy(pristine_rows)

    # 1. Good work in Round 1 (S0 shifted; S1 == pristine_rows == Live)
    s0_good_work: dict[int, dict[str, Any]] = {
        701: {"dx": -0.19, "dy": 0.12, "dz": -0.05, "dyaw_deg": -5.2, "scale_dims": (0.93, 1.05, 0.97)},
        276: {"dx": 0.17, "dy": -0.14, "dz": 0.04, "dyaw_deg": 6.0, "scale_dims": (1.08, 0.94, 1.03)},
        350: {"dx": -0.16, "dy": 0.13, "dz": -0.05, "dyaw_deg": -5.8, "scale_dims": (0.92, 1.07, 0.97)},
        252: {"dx": 0.21, "dy": 0.14, "dz": -0.06, "dyaw_deg": -6.2, "scale_dims": (1.07, 0.96, 1.04)},
        244: {"dx": -0.14, "dy": 0.11, "dz": -0.03, "dyaw_deg": -4.1, "add_dims": (-0.12, 0.05, -0.04)},
        245: {"dx": 0.15, "dy": -0.10, "dz": 0.03, "dyaw_deg": 4.3, "add_dims": (0.12, -0.06, 0.05)},
        246: {"dx": -0.13, "dy": -0.09, "dz": 0.03, "dyaw_deg": -3.8, "add_dims": (-0.10, 0.05, 0.03)},
        247: {"dx": 0.14, "dy": 0.09, "dz": -0.03, "dyaw_deg": 3.9, "add_dims": (0.11, -0.04, -0.03)},
        248: {"dx": -0.12, "dy": 0.10, "dz": 0.02, "dyaw_deg": -3.5, "add_dims": (0.09, 0.04, -0.03)},
    }

    # 2. Iterative rework / precedent candidates (S0 != S1 != Live, balanced dim signs)
    s0_disagree: dict[int, dict[str, Any]] = {
        239: {"dx": 0.34, "dy": -0.22, "dz": -0.10, "dyaw_deg": -8.4, "scale_dims": (0.91, 1.08, 0.95)},
        243: {"dx": -0.31, "dy": -0.20, "dz": 0.09, "dyaw_deg": 9.2, "scale_dims": (1.10, 0.92, 1.06)},
        241: {"dx": -0.33, "dy": 0.24, "dz": -0.10, "dyaw_deg": 9.8, "scale_dims": (1.11, 0.92, 1.08)},
        256: {"dx": 0.30, "dy": -0.25, "dz": 0.08, "dyaw_deg": -8.8, "scale_dims": (0.92, 1.09, 0.95)},
    }
    s1_disagree: dict[int, dict[str, Any]] = {
        239: {"dx": 0.18, "dy": -0.12, "dz": -0.05, "dyaw_deg": -4.5, "scale_dims": (0.94, 1.05, 0.97)},
        243: {"dx": -0.17, "dy": -0.11, "dz": 0.05, "dyaw_deg": 5.4, "scale_dims": (1.07, 0.94, 1.04)},
        241: {"dx": -0.18, "dy": 0.15, "dz": -0.06, "dyaw_deg": 6.2, "scale_dims": (1.07, 0.95, 1.05)},
        256: {"dx": 0.17, "dy": -0.16, "dz": 0.05, "dyaw_deg": -5.5, "scale_dims": (0.94, 1.06, 0.97)},
    }

    # 3. Missed in Round 1, fixed in QC / Round 2 (S0 == S1 != Live, balanced dim signs)
    missed_both: dict[int, dict[str, Any]] = {
        # 2 [QC-FIXED] tracks (394 -> #1285, 242 -> #1366)
        394: {"dx": 0.14, "dy": -0.09, "dz": 0.04, "dyaw_deg": 4.8, "add_dims": (0.14, -0.08, 0.06)},
        242: {"dx": -0.15, "dy": 0.10, "dz": -0.06, "dyaw_deg": -5.1, "add_dims": (-0.16, 0.09, -0.07)},
        # #1263 Addressed (genuine multi-axis Round-2 fix vs S1 -> 3D Ghost Box + clean diff pill)
        259: {"dx": -0.28, "dy": 0.18, "dz": 0.15, "dyaw_deg": 11.5, "add_dims": (0.16, 0.08, 0.10)},
        # #1265 Addressed (<2cm micro-edit: sqrt(0.012^2 + 0.010^2 + 0.004^2) = 0.0161m = 1.61cm)
        261: {"dx": 0.012, "dy": -0.010, "dz": 0.004, "dyaw_deg": 0.4},
        # #1266 (t264) & #1267 (t285): genuine sloped-road 3D fixes (TP) with balanced size signs
        264: {"dx": -0.18, "dy": -0.12, "dz": 0.26, "dyaw_deg": -4.8, "add_dims": (-0.28, 0.14, -0.14)},
        285: {"dx": -0.20, "dy": 0.13, "dz": 0.24, "dyaw_deg": -5.2, "add_dims": (-0.28, 0.12, -0.14)},
        # #1338 (t240): TRK-SIZE dimension_jitter requires relative size change > 5% (TP)
        240: {"dx": 0.14, "dy": 0.11, "dz": -0.05, "dyaw_deg": -4.4, "scale_dims": (1.09, 0.93, 1.06)},
        # #1268 (t286, visible 0..20, req [0,3,6,9,10,12,15,18,20]): shift frames < 15 (0 & 10)
        # so frame 0 registers as changed (TP) while frames [15, 18, 20] stay unedited & uninspected
        286: {
            "dx": 0.22,
            "dy": -0.15,
            "dz": 0.28,
            "dyaw_deg": 6.2,
            "add_dims": (-0.14, -0.08, -0.10),
            "max_frame": 14,
        },
    }

    # 4. Single annotator over-edit reverted in Round 2 (S0 == Live != S1)
    s1_made_worse: dict[int, dict[str, Any]] = {
        249: {"dx": -0.14, "dy": 0.11, "dz": 0.04, "dyaw_deg": -4.2, "add_dims": (0.12, -0.05, 0.04)},
    }

    for r in s0_rows:
        tid = int(r["id"]) if r.get("kind") == "track" else -1
        if tid in s0_good_work:
            _shift_track_shapes(r, **s0_good_work[tid])
        elif tid in s0_disagree:
            _shift_track_shapes(r, **s0_disagree[tid])
        elif tid in missed_both:
            _shift_track_shapes(r, **missed_both[tid])

    for r in s1_rows:
        tid = int(r["id"]) if r.get("kind") == "track" else -1
        if tid in s1_disagree:
            _shift_track_shapes(r, **s1_disagree[tid])
        elif tid in missed_both:
            _shift_track_shapes(r, **missed_both[tid])
        elif tid in s1_made_worse:
            _shift_track_shapes(r, **s1_made_worse[tid])

    return s0_rows, s1_rows


def _compute_r2_annotator_track_frames(job: Any) -> dict[int, list[int]]:
    """Computes Round-2 pre-inspected faulty-track checkpoints so all open tracks are checked
    EXCEPT the last 3 required checkpoints of Track #286 (`[15, 18, 20]`), leaving `Check Track Frame (3)`."""
    pool = _collect_live_cuboid_pool(job, JOB_ID, int(job.segment.stop_frame), interpolate_track_poses)
    cub_by_tid = {int(c["track_id"]): c for c in pool if isinstance(c.get("track_id"), int)}
    inspected_by_tid: dict[int, list[int]] = {}
    for tid in R2_OPEN_TRACK_IDS:
        cub = cub_by_tid.get(tid)
        if cub is None:
            continue
        req = _required_faulty_track_frames(cub)
        if tid == R2_PENDING_CHECK_TRACK_ID and len(req) >= R2_PENDING_MISSING_COUNT:
            inspected_by_tid[tid] = list(req[:-R2_PENDING_MISSING_COUNT])
        else:
            inspected_by_tid[tid] = list(req)
    return inspected_by_tid


def _write_clean_qc_event_log(
    task_id: int,
    project_id: int | None,
    users: dict[str, Any],
    *,
    r1_inspect_tids: list[int],
    r2_track_frames: dict[int, list[int]],
) -> None:
    log_path = _job_log_file(JOB_ID)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    events: list[dict[str, Any]] = [
        {
            "timestamp_utc": "2026-11-10T10:24:30.000000+00:00",
            "event_type": "preqc_preliminary_eval",
            "job_id": JOB_ID,
            "task_id": task_id,
            "project_id": project_id,
            "stage": "validation",
            "actor_role": "l1_qc",
            "user_id": users["l1_qc"].id,
            "username": users["l1_qc"].username,
            "issue_id": None,
            "defect_code": None,
            "severity": None,
            "status": "REWORK",
            "frame_number": None,
            "frames_span": None,
            "track_id": None,
            "shape_id": None,
            "label_class": None,
            "params": {
                "runner": "demo",
                "tool_slug": None,
                "total_findings": 6,
                "by_category": {"GEO": 3, "CLS": 3},
                "by_code": {
                    "GEO-HDG": 1,
                    "GEO-GND": 1,
                    "GEO-SIZE": 1,
                    "CLS-LABEL": 2,
                    "CLS-UNK": 1,
                },
            },
            "metric_delta": None,
        },
        {
            "timestamp_utc": "2026-11-10T10:25:00.000000+00:00",
            "event_type": "job_stage_transition",
            "job_id": JOB_ID,
            "task_id": task_id,
            "project_id": project_id,
            "stage": "annotation",
            "actor_role": "l1_qc",
            "user_id": users["l1_qc"].id,
            "username": users["l1_qc"].username,
            "issue_id": None,
            "defect_code": None,
            "severity": None,
            "status": "new",
            "frame_number": None,
            "frames_span": None,
            "track_id": None,
            "shape_id": None,
            "label_class": None,
            "params": {"action": "advance", "from_step": "pre_qc", "to_step": "annotator"},
            "metric_delta": None,
        },
        {
            "timestamp_utc": TS_S1,
            "event_type": "job_submitted",
            "job_id": JOB_ID,
            "task_id": task_id,
            "project_id": project_id,
            "stage": "validation",
            "actor_role": "annotator",
            "user_id": users["annotator"].id,
            "username": users["annotator"].username,
            "issue_id": None,
            "defect_code": None,
            "severity": None,
            "status": "submitted",
            "frame_number": None,
            "frames_span": None,
            "track_id": None,
            "shape_id": None,
            "label_class": None,
            "params": {"review_round": 1, "from_step": "annotator", "to_step": "l1_qc"},
            "metric_delta": None,
        },
        {
            "timestamp_utc": "2026-11-12T09:00:01.000000+00:00",
            "event_type": "job_stage_transition",
            "job_id": JOB_ID,
            "task_id": task_id,
            "project_id": project_id,
            "stage": "validation",
            "actor_role": "annotator",
            "user_id": users["annotator"].id,
            "username": users["annotator"].username,
            "issue_id": None,
            "defect_code": None,
            "severity": None,
            "status": "new",
            "frame_number": None,
            "frames_span": None,
            "track_id": None,
            "shape_id": None,
            "label_class": None,
            "params": {"action": "advance", "from_step": "annotator", "to_step": "l1_qc"},
            "metric_delta": None,
        },
    ]

    # Round-1 L1 cuboid audit telemetry (~40 cuboids across frames 0..70)
    r1_base_dt = datetime(2026, 11, 12, 9, 4, 0, tzinfo=timezone.utc)
    r1_frames_cycle = (0, 10, 20, 30, 40, 50, 54, 60)
    for idx, tid in enumerate(r1_inspect_tids[:40]):
        ev_dt = r1_base_dt + timedelta(seconds=idx * 22)
        f_num = r1_frames_cycle[idx % len(r1_frames_cycle)]
        events.append(
            {
                "timestamp_utc": ev_dt.isoformat(timespec="microseconds"),
                "event_type": "qc_cuboid_inspect",
                "job_id": JOB_ID,
                "task_id": task_id,
                "project_id": project_id,
                "stage": "validation",
                "actor_role": "l1_qc",
                "user_id": users["l1_qc"].id,
                "username": users["l1_qc"].username,
                "issue_id": None,
                "defect_code": None,
                "severity": None,
                "status": None,
                "frame_number": f_num,
                "frames_span": None,
                "track_id": int(tid),
                "shape_id": None,
                "label_class": None,
                "params": {
                    "focused_track_ids": [int(tid)],
                    "dwell_ms": 1800,
                    "review_round": 1,
                    "inspection_mode": "cuboid_focus",
                },
                "metric_delta": None,
            }
        )

    # Round-1 manual QC issues raised by e2e_l1_qc
    r1_issue_specs = (
        (1251, "EXI-EXTRA", 0, 312, "Vehicle"),
        (1259, "GEO-POS", 0, 239, "Sign"),
        (1261, "GEO-SIZE", 0, 243, "Pedestrian"),
        (1263, "GEO-GND", 0, 259, "Vehicle"),
        (1266, "GEO-GND", 0, 264, "Vehicle"),
        (1267, "GEO-GND", 0, 285, "Vehicle"),
        (1268, "GEO-GND", 0, 286, "Vehicle"),
        (1336, "GEO-FIT", 10, 241, "Vehicle"),
        (1392, "EXI-DUP", 54, 256, "Pedestrian"),
    )
    for idx, (iid, dcode, f_num, tid, lbl) in enumerate(r1_issue_specs):
        ev_dt = TS_R1_ISSUES + timedelta(seconds=idx * 18)
        events.append(
            {
                "timestamp_utc": ev_dt.isoformat(timespec="microseconds"),
                "event_type": "issue_created",
                "job_id": JOB_ID,
                "task_id": task_id,
                "project_id": project_id,
                "stage": "validation",
                "actor_role": "l1_qc",
                "user_id": users["l1_qc"].id,
                "username": users["l1_qc"].username,
                "issue_id": iid,
                "defect_code": dcode,
                "severity": "major",
                "status": "open",
                "frame_number": f_num,
                "frames_span": [f_num, f_num],
                "track_id": tid,
                "shape_id": None,
                "label_class": lbl,
                "params": {"review_round": 1},
                "metric_delta": None,
            }
        )

    # 2 [QC-FIXED] events + Round-1 return for rework
    events.extend(
        [
            {
                "timestamp_utc": TS_QC_FIXED,
                "event_type": "qc_fixed",
                "job_id": JOB_ID,
                "task_id": task_id,
                "project_id": project_id,
                "stage": "validation",
                "actor_role": "l1_qc",
                "user_id": users["l1_qc"].id,
                "username": users["l1_qc"].username,
                "issue_id": 1285,
                "defect_code": "GEO-SIZE",
                "severity": "major",
                "status": "resolved",
                "frame_number": 0,
                "frames_span": [0, 0],
                "track_id": 394,
                "shape_id": None,
                "label_class": "Pedestrian",
                "params": {"transition": "qc_fixed"},
                "metric_delta": {"dL": -0.14, "dW": -0.08, "dH": -0.06},
            },
            {
                "timestamp_utc": "2026-11-12T09:30:15.000000+00:00",
                "event_type": "qc_fixed",
                "job_id": JOB_ID,
                "task_id": task_id,
                "project_id": project_id,
                "stage": "validation",
                "actor_role": "l1_qc",
                "user_id": users["l1_qc"].id,
                "username": users["l1_qc"].username,
                "issue_id": 1366,
                "defect_code": "GEO-FIT",
                "severity": "major",
                "status": "resolved",
                "frame_number": 30,
                "frames_span": [30, 30],
                "track_id": 242,
                "shape_id": None,
                "label_class": "Vehicle",
                "params": {"transition": "qc_fixed"},
                "metric_delta": {"dL": -0.16, "dW": -0.09, "dH": -0.07},
            },
            {
                "timestamp_utc": "2026-11-12T09:59:59.000000+00:00",
                "event_type": "job_returned_for_rework",
                "job_id": JOB_ID,
                "task_id": task_id,
                "project_id": project_id,
                "stage": "annotation",
                "actor_role": "l1_qc",
                "user_id": users["l1_qc"].id,
                "username": users["l1_qc"].username,
                "issue_id": None,
                "defect_code": None,
                "severity": None,
                "status": "rejected",
                "frame_number": None,
                "frames_span": None,
                "track_id": None,
                "shape_id": None,
                "label_class": None,
                "params": {
                    "from_step": "l1_qc",
                    "to_step": "annotator",
                    "reason": REJECTION_NOTE_TEXT,
                },
                "metric_delta": None,
            },
            {
                "timestamp_utc": TS_R1_REJECT,
                "event_type": "job_stage_transition",
                "job_id": JOB_ID,
                "task_id": task_id,
                "project_id": project_id,
                "stage": "annotation",
                "actor_role": "l1_qc",
                "user_id": users["l1_qc"].id,
                "username": users["l1_qc"].username,
                "issue_id": None,
                "defect_code": None,
                "severity": None,
                "status": "rejected",
                "frame_number": None,
                "frames_span": None,
                "track_id": None,
                "shape_id": None,
                "label_class": None,
                "params": {
                    "action": "reject",
                    "from_step": "l1_qc",
                    "to_step": "annotator",
                    "reason": REJECTION_NOTE_TEXT,
                },
                "metric_delta": None,
            },
        ]
    )

    # Round-2 annotator faulty-track frame checks (> TS_R1_REJECT, spread across Nov 14-15)
    r2_pairs: list[tuple[int, int]] = []
    for tid in sorted(r2_track_frames):
        for f_num in sorted(r2_track_frames[tid]):
            r2_pairs.append((tid, f_num))
    half = max(1, len(r2_pairs) // 2)
    day1_base = datetime(2026, 11, 14, 14, 10, 0, tzinfo=timezone.utc)
    day2_base = datetime(2026, 11, 15, 8, 45, 0, tzinfo=timezone.utc)
    for idx, (tid, f_num) in enumerate(r2_pairs):
        ev_dt = (
            day1_base + timedelta(seconds=idx * 15)
            if idx < half
            else day2_base + timedelta(seconds=(idx - half) * 15)
        )
        events.append(
            {
                "timestamp_utc": ev_dt.isoformat(timespec="microseconds"),
                "event_type": "qc_cuboid_inspect",
                "job_id": JOB_ID,
                "task_id": task_id,
                "project_id": project_id,
                "stage": "annotation",
                "actor_role": "annotator",
                "user_id": users["annotator"].id,
                "username": users["annotator"].username,
                "issue_id": None,
                "defect_code": None,
                "severity": None,
                "status": None,
                "frame_number": int(f_num),
                "frames_span": None,
                "track_id": int(tid),
                "shape_id": None,
                "label_class": None,
                "params": {
                    "focused_track_ids": [int(tid)],
                    "dwell_ms": 1500,
                    "review_round": 2,
                    "inspection_mode": "faulty_track_frame_step",
                },
                "metric_delta": None,
            }
        )

    with open(log_path, "w", encoding="utf-8") as fh:
        for ev in events:
            fh.write(json.dumps(ev, separators=(",", ":"), ensure_ascii=False) + "\n")


def _scrub_and_seed_clickhouse(
    task_id: int,
    project_id: int | None,
    users: dict[str, Any],
) -> dict[str, Any]:
    """Scrubs stale E2E ClickHouse noise on Task #14 / Job #15, seeds ~42m of realistic
    team `send:working_time` sessions over the last 4 days, and backfills `qc_events.jsonl`."""
    ch = None
    try:
        from cvat_ext import qc_analytics

        ch = qc_analytics._client()
        ch.command("ALTER TABLE events DELETE WHERE task_id = 14 OR job_id = 15 SETTINGS mutations_sync = 1")

        # 8 working_time sessions totaling 2,520,000 ms (42.0 minutes) across annotator, L1, and L2
        wt_sessions = (
            (datetime(2026, 11, 12, 8, 35, 0, tzinfo=timezone.utc), users["annotator"], 480_000),
            (datetime(2026, 11, 12, 9, 20, 0, tzinfo=timezone.utc), users["l1_qc"], 390_000),
            (datetime(2026, 11, 12, 9, 50, 0, tzinfo=timezone.utc), users["l2_qc"], 180_000),
            (datetime(2026, 11, 13, 10, 15, 0, tzinfo=timezone.utc), users["l1_qc"], 270_000),
            (datetime(2026, 11, 13, 15, 40, 0, tzinfo=timezone.utc), users["l2_qc"], 210_000),
            (datetime(2026, 11, 14, 14, 20, 0, tzinfo=timezone.utc), users["annotator"], 420_000),
            (datetime(2026, 11, 15, 8, 55, 0, tzinfo=timezone.utc), users["annotator"], 360_000),
            (datetime(2026, 11, 15, 9, 25, 0, tzinfo=timezone.utc), users["l1_qc"], 210_000),
        )
        cols = list(qc_analytics._INSERT_COLUMNS)
        wt_rows = []
        for ts_dt, u_obj, dur_ms in wt_sessions:
            row_map = {
                "scope": "send:working_time",
                "source": "client",
                "timestamp": ts_dt,
                "job_id": JOB_ID,
                "task_id": task_id,
                "project_id": project_id,
                "user_id": int(u_obj.id),
                "user_name": str(u_obj.username),
                "obj_name": None,
                "obj_id": None,
                "obj_val": None,
                "duration": int(dur_ms),
                "payload": "{}",
            }
            wt_rows.append([row_map.get(c) for c in cols])
        ch.insert("events", wt_rows, column_names=cols)
        bf = qc_analytics.backfill_jsonl(client=ch)
        return {"scrubbed": True, "working_time_rows": len(wt_rows), "backfill_inserted": bf.get("inserted", 0)}
    except Exception as exc:
        return {"scrubbed": False, "error": str(exc)}
    finally:
        if ch is not None:
            try:
                ch.close()
            except Exception:
                pass


def seed_demo_job15(*, dry_run: bool = False) -> dict[str, Any]:
    User = get_user_model()
    task = Task.objects.get(id=TASK_ID)
    job = Job.objects.select_related("segment__task").get(id=JOB_ID)
    pristine_rows = _load_or_backup_pristine_s0(job, dry_run=dry_run)
    s0_rows, s1_rows = _build_s0_and_s1_rows(pristine_rows)

    if dry_run:
        return {
            "dry_run": True,
            "task_id": TASK_ID,
            "job_id": JOB_ID,
            "s0_tracks": len(s0_rows),
            "s0_sha256": rows_digest(s0_rows),
            "s1_sha256": rows_digest(s1_rows),
        }

    with transaction.atomic():
        users: dict[str, Any] = {}
        user_grp = Group.objects.filter(name="user").first()
        for role, (uid, uname) in ROLE_USERS.items():
            u = User.objects.filter(id=uid).first() or User.objects.get(username=uname)
            if not u.check_password("pass1234"):
                u.set_password("pass1234")
            u.is_active = True
            u.is_staff = False
            u.is_superuser = False
            u.save()
            if user_grp and not u.groups.filter(id=user_grp.id).exists():
                u.groups.add(user_grp)
            users[role] = u

        # 1. Restore live tracks to pristine Waymo geometry & labels
        restored_tracks = _restore_live_tracks_to_pristine(job, pristine_rows)

        # 2. Populate BOTH Task #14 roster AND Job #15 roster + Round-2 rejected rework state
        TaskRoster.objects.update_or_create(
            task_id=TASK_ID,
            defaults={
                "annotator_id": users["annotator"].id,
                "l1_qc_id": users["l1_qc"].id,
                "l2_qc_id": users["l2_qc"].id,
                "dept_head_id": users["dept_head"].id,
            },
        )
        JobPipelineState.objects.update_or_create(
            job_id=JOB_ID,
            defaults={
                "pipeline_step": "annotator",
                "work_state": "rejected",
                "annotator_id": users["annotator"].id,
                "l1_qc_id": users["l1_qc"].id,
                "l2_qc_id": users["l2_qc"].id,
                "dept_head_id": users["dept_head"].id,
                "rejection_note": REJECTION_NOTE_TEXT,
                "rejection_author": users["l1_qc"].username,
                "rejection_from_step": "l1_qc",
                "rejection_timestamp": TS_R1_REJECT,
                "review_round": 2,
                "round_started_at": DT_R1_REJECT,
            },
        )
        Job.objects.filter(id=JOB_ID).update(
            stage=StageChoice.ANNOTATION,
            state=StateChoice.REJECTED,
            status=StatusChoice.ANNOTATION,
            assignee_id=users["annotator"].id,
            updated_date=DT_R2_REWORK,
        )

        # 3. Remove any extra non-canonical test issues on Job #15 while preserving the 22 real issues
        Issue.objects.filter(job_id=JOB_ID).exclude(id__in=CANONICAL_ISSUE_IDS).delete()
        issues_by_id = {
            iss.id: iss
            for iss in Issue.objects.filter(job_id=JOB_ID).prefetch_related("comments").order_by("id")
        }
        missing_ids = [iid for iid in CANONICAL_ISSUE_IDS if iid not in issues_by_id]
        if missing_ids:
            raise RuntimeError(f"Missing canonical Job #15 issues: {missing_ids}")

        def _reset_followups(iss: Issue, *, resolved: bool, owner_user: Any, created_dt: datetime) -> str:
            cmts = sorted(iss.comments.all(), key=lambda c: c.id)
            orig_first = cmts[0].message if cmts else ""
            first_msg = _localize_first_comment(iss.id, orig_first)
            if len(cmts) > 1:
                Comment.objects.filter(id__in=[c.id for c in cmts[1:]]).delete()
            if cmts:
                Comment.objects.filter(id=cmts[0].id).update(
                    message=first_msg,
                    owner_id=owner_user.id,
                    created_date=created_dt,
                    updated_date=created_dt,
                )
            Issue.objects.filter(id=iss.id).update(
                resolved=resolved,
                owner_id=owner_user.id,
                assignee_id=users["annotator"].id if not resolved else None,
                created_date=created_dt,
                updated_date=DT_R2_REWORK,
            )
            return first_msg

        def _set_meta(
            iss: Issue,
            first_msg: str,
            *,
            category: str,
            source: str,
            lifecycle_status: str,
            root_cause: str = "",
            is_disputed: bool = False,
            dispute_reason: str = "",
            resolution_basis: str = "",
            unclear_aspect: str = "",
            sensor_visibility: str = "",
            ruling_label: str = "",
            ruling_note: str = "",
            extra_ruling_attrs: dict[str, Any] | None = None,
            is_dismissed_fp: bool = False,
            dismissed_by_id: int | None = None,
            dismiss_reason: str = "",
            dismissed_at: datetime | None = None,
        ) -> None:
            ensure_issue_category_meta(iss.id, first_message=first_msg, category=category, source=source)
            attrs: dict[str, Any] = dict(extra_ruling_attrs or {})
            if root_cause:
                attrs["root_cause"] = root_cause
            IssueCategoryMeta.objects.filter(issue_id=iss.id).update(
                category=category,
                source=source,
                lifecycle_status=lifecycle_status,
                is_disputed=is_disputed,
                dispute_reason=dispute_reason,
                resolution_basis=resolution_basis,
                unclear_aspect=unclear_aspect,
                sensor_visibility=sensor_visibility,
                ruling_label=ruling_label,
                ruling_attributes=attrs,
                ruling_note=ruling_note,
                is_dismissed_fp=is_dismissed_fp,
                dismissed_by_id=dismissed_by_id,
                dismiss_reason=dismiss_reason,
                dismissed_at=dismissed_at,
            )

        # --- A1: 10 Accepted Round-1 Fixes (including 2 resolved Task #14 Ruling Precedents) ---
        accepted_r1_specs = [
            (1246, "prelabel", "auto", "prelabel_bias", None),
            (1247, "prelabel", "auto", "prelabel_bias", None),
            (1248, "prelabel", "auto", "prelabel_bias", None),
            (1259, "human_qc", "manual", "annotator_error", None),
            (
                1261,
                "human_qc",
                "manual",
                "guideline_gap",
                {
                    "ruling_label": "Pedestrian",
                    "ruling_note": (
                        "Người đi bộ đeo ba lô lớn làm thể tích hộp vượt nhẹ ngưỡng chuẩn; "
                        "giữ nguyên lớp Pedestrian và siết gọn biên ngang ôm sát cụm điểm LiDAR."
                    ),
                    "unclear_aspect": "class_and_bounds",
                    "sensor_visibility": "clear_lidar",
                    "resolution_basis": "ruling_return",
                },
            ),
            (1262, "prelabel", "auto", "sensor_occlusion", None),
            (1281, "prelabel", "auto", "prelabel_bias", None),
            (1320, "prelabel", "auto", "prelabel_bias", None),
            (1336, "human_qc", "manual", "annotator_error", None),
            (
                1392,
                "human_qc",
                "manual",
                "sensor_occlusion",
                {
                    "ruling_label": "Pedestrian",
                    "ruling_note": (
                        "Cặp mục tiêu đi sát nhau trên vỉa hè ở cự ly 31m; giữ lại track người đi bộ chính "
                        "và loại bỏ hộp nhiễu phản xạ phụ."
                    ),
                    "unclear_aspect": "duplicate_cluster",
                    "sensor_visibility": "partial_occlusion",
                    "resolution_basis": "consensus",
                },
            ),
        ]
        for iid, cat, src, rc, prec in accepted_r1_specs:
            iss = issues_by_id[iid]
            r1_dt = TS_PRELABEL_ISSUES if cat == "prelabel" else TS_R1_ISSUES
            first_msg = _reset_followups(iss, resolved=True, owner_user=users["l1_qc"], created_dt=r1_dt)
            if prec and prec["resolution_basis"] == "ruling_return":
                Comment.objects.create(
                    issue=iss,
                    owner=users["l1_qc"],
                    message=f'[REOPENED][RULING:class={prec["ruling_label"]}] {prec["ruling_note"]}',
                )
            Comment.objects.create(
                issue=iss,
                owner=users["annotator"],
                message="[ADDRESSED] Đã kiểm tra và hiệu chỉnh xuyên suốt toàn bộ track",
            )
            if prec and prec["resolution_basis"] == "consensus":
                Comment.objects.create(
                    issue=iss,
                    owner=users["l1_qc"],
                    message=f'[RESOLVED][BASIS:consensus] {prec["ruling_note"]}',
                )
            else:
                Comment.objects.create(
                    issue=iss,
                    owner=users["l1_qc"],
                    message="[RESOLVED] Đã kiểm tra đạt yêu cầu ở Vòng 1 QC",
                )
            _set_meta(
                iss,
                first_msg,
                category=cat,
                source=src,
                lifecycle_status="resolved",
                root_cause=rc,
                resolution_basis=prec["resolution_basis"] if prec else "",
                unclear_aspect=prec["unclear_aspect"] if prec else "",
                sensor_visibility=prec["sensor_visibility"] if prec else "",
                ruling_label=prec["ruling_label"] if prec else "",
                ruling_note=prec["ruling_note"] if prec else "",
            )

        # --- A2: 2 QC-Fixed Issues ([QC-FIXED] by e2e_l1_qc) ---
        for iid in (1285, 1366):
            iss = issues_by_id[iid]
            first_msg = _reset_followups(iss, resolved=True, owner_user=users["l1_qc"], created_dt=TS_R1_ISSUES)
            Comment.objects.create(
                issue=iss,
                owner=users["l1_qc"],
                message="[QC-FIXED] QC L1 đã trực tiếp co chỉnh biên hộp 3D khớp cụm điểm thực tế trong ca kiểm định",
            )
            _set_meta(
                iss,
                first_msg,
                category="human_qc",
                source="manual",
                lifecycle_status="resolved",
                root_cause="annotator_error",
            )

        # --- A3: 2 Dismissed Prelabel False Positives ([PRELABEL-FP] by e2e_annotator) ---
        fp_specs = [
            (1249, "Nhiễu phản xạ gương ảo LiDAR sát bó vỉa, không có phương tiện thực tế"),
            (1250, "Nhiễu tia phản xạ đa đường nhất thời trên mặt đường, không phải người đi bộ"),
        ]
        for iid, fp_reason in fp_specs:
            iss = issues_by_id[iid]
            first_msg = _reset_followups(
                iss, resolved=True, owner_user=users["l1_qc"], created_dt=TS_PRELABEL_ISSUES
            )
            Comment.objects.create(
                issue=iss,
                owner=users["annotator"],
                message=f"[PRELABEL-FP] {fp_reason}",
            )
            _set_meta(
                iss,
                first_msg,
                category="prelabel",
                source="auto",
                lifecycle_status="prelabel-fp",
                root_cause="prelabel_bias",
                is_dismissed_fp=True,
                dismissed_by_id=users["annotator"].id,
                dismiss_reason=fp_reason,
                dismissed_at=DT_R1_REJECT,
            )

        # --- B1: 3 Open Defects to Fix (including 1 [REOPENED] on #1268) ---
        iss_1268 = issues_by_id[1268]
        first_1268 = _reset_followups(iss_1268, resolved=False, owner_user=users["l1_qc"], created_dt=TS_R1_ISSUES)
        Comment.objects.create(
            issue=iss_1268,
            owner=users["annotator"],
            message="[ADDRESSED] Đã hạ cao độ đáy hộp Z tại frame 0",
        )
        Comment.objects.create(
            issue=iss_1268,
            owner=users["l1_qc"],
            message="[REOPENED] Đáy hộp vẫn nổi so với mặt đường dốc và lệch góc hướng (yaw) tại các frame 0–10 — cần hiệu chỉnh toàn track",
        )
        _set_meta(
            iss_1268,
            first_1268,
            category="human_qc",
            source="manual",
            lifecycle_status="open",
            root_cause="annotator_error",
        )

        iss_1266 = issues_by_id[1266]
        first_1266 = _reset_followups(iss_1266, resolved=False, owner_user=users["l1_qc"], created_dt=TS_R1_ISSUES)
        _set_meta(
            iss_1266,
            first_1266,
            category="human_qc",
            source="manual",
            lifecycle_status="open",
            root_cause="annotator_error",
        )

        iss_1338 = issues_by_id[1338]
        first_1338 = _reset_followups(iss_1338, resolved=False, owner_user=users["l1_qc"], created_dt=TS_R1_ISSUES)
        _set_meta(
            iss_1338,
            first_1338,
            category="prelabel",
            source="auto",
            lifecycle_status="open",
            root_cause="prelabel_bias",
        )

        # --- B2: 1 Adjudicated Ruling ready for Annotator to apply (#1267, Track 285 Cyclist -> Vehicle) ---
        iss_1267 = issues_by_id[1267]
        first_1267 = _reset_followups(iss_1267, resolved=False, owner_user=users["l1_qc"], created_dt=TS_R1_ISSUES)
        ruling_note_1267 = (
            "Biên dạng nóc xe và hốc bánh qua nhiều frame xác nhận đây là xe tải nhỏ đỗ ven dốc, "
            "không phải người đi xe đạp"
        )
        Comment.objects.create(
            issue=iss_1267,
            owner=users["l1_qc"],
            message=f"[REOPENED][RULING:class=Vehicle] {ruling_note_1267}",
        )
        _set_meta(
            iss_1267,
            first_1267,
            category="human_qc",
            source="manual",
            lifecycle_status="open",
            root_cause="guideline_gap",
            resolution_basis="ruling_return",
            unclear_aspect="class_label",
            sensor_visibility="long_range_sparse",
            ruling_label="Vehicle",
            ruling_note=ruling_note_1267,
        )

        # --- B3: 2 Addressed Issues (#1263 genuine fix + #1265 <2cm micro-edit) ---
        iss_1263 = issues_by_id[1263]
        first_1263 = _reset_followups(iss_1263, resolved=False, owner_user=users["l1_qc"], created_dt=TS_R1_ISSUES)
        Comment.objects.create(
            issue=iss_1263,
            owner=users["annotator"],
            message="[ADDRESSED] Đã kiểm tra, hạ đáy hộp bám sát mặt đường dốc và căn lại góc yaw trên toàn track",
        )
        _set_meta(
            iss_1263,
            first_1263,
            category="human_qc",
            source="manual",
            lifecycle_status="addressed",
            root_cause="annotator_error",
        )

        iss_1265 = issues_by_id[1265]
        first_1265 = _reset_followups(iss_1265, resolved=False, owner_user=users["l1_qc"], created_dt=TS_R1_ISSUES)
        Comment.objects.create(
            issue=iss_1265,
            owner=users["annotator"],
            message="[ADDRESSED] Đã kiểm tra và nhích nhẹ tâm hộp 3D",
        )
        _set_meta(
            iss_1265,
            first_1265,
            category="prelabel",
            source="auto",
            lifecycle_status="addressed",
            root_cause="annotator_error",
        )

        # --- B4: 1 Disputed Issue (#1251) ---
        iss_1251 = issues_by_id[1251]
        first_1251 = _reset_followups(iss_1251, resolved=False, owner_user=users["l1_qc"], created_dt=TS_R1_ISSUES)
        dispute_text = "Cụm điểm phản xạ thuộc tán cây vươn ra mặt đường ở độ cao trên 1.8m, không phải thân phương tiện"
        Comment.objects.create(
            issue=iss_1251,
            owner=users["annotator"],
            message=f"[ADDRESSED] [DISPUTE] {dispute_text}",
        )
        _set_meta(
            iss_1251,
            first_1251,
            category="human_qc",
            source="manual",
            lifecycle_status="addressed",
            root_cause="sensor_occlusion",
            is_disputed=True,
            dispute_reason=dispute_text,
        )

        # --- B5: 1 Pending Unknown Escalation (#1411 [CLS-UNK], open, no ruling yet) ---
        iss_1411 = issues_by_id[1411]
        first_1411 = _reset_followups(
            iss_1411, resolved=False, owner_user=users["annotator"], created_dt=TS_R1_ISSUES
        )
        _set_meta(
            iss_1411,
            first_1411,
            category="human_qc",
            source="clarification",
            lifecycle_status="open",
            unclear_aspect="unknown_class",
            sensor_visibility="long_range_sparse",
        )

        # 4. Seed realistic Round-1 & Round-2 cuboid inspection telemetry
        r2_track_frames = _compute_r2_annotator_track_frames(job)
        all_track_ids = [int(r["id"]) for r in s0_rows if r.get("kind") == "track"]
        all_track_keys = [f"t:{tid}" for tid in all_track_ids]
        r2_tf_keys = [
            f"tf:{tid}:{fn}"
            for tid, f_list in sorted(r2_track_frames.items())
            for fn in sorted(f_list)
        ]
        # Annotator & L1 QC require 100% cuboids across track/job frames:
        # - Annotator R2 starts at 227/228 cuboids (missing only Track #286 -> 3 frame clicks [15, 18, 20] unlock Gửi QC L1)
        # - L1 QC R2 starts at 227/228 cuboids + 79/80 frames (missing latest-starting Track #460 on frame 70 -> 1 click on "Hộp tiếp" unlocks Duyệt L1)
        r2_ann_base_keys = [k for k in all_track_keys if k != f"t:{R2_PENDING_CHECK_TRACK_ID}"]
        r2_ann_keys = sorted(set(r2_ann_base_keys) | set(r2_tf_keys))
        r2_ann_frames = sorted(
            {0, 1, 10, 11, 20, 30, 40, 50, 54, 60, 70, 79}
            | {fn for f_list in r2_track_frames.values() for fn in f_list}
        )

        latest_track_pair = max(
            (
                (
                    min(
                        (int(sh.get("frame", 0)) for sh in (r.get("shapes") or []) if not sh.get("outside")),
                        default=-1,
                    ),
                    int(r["id"]),
                )
                for r in s0_rows
                if r.get("kind") == "track"
            ),
            default=(-1, None),
        )
        l1_pending_frame, l1_pending_tid = latest_track_pair
        l1_r2_keys = (
            [k for k in all_track_keys if k != f"t:{l1_pending_tid}"]
            if l1_pending_tid is not None
            else all_track_keys[:-1]
        )
        l1_r2_frames = (
            [fn for fn in range(80) if fn != l1_pending_frame]
            if l1_pending_frame >= 0
            else list(range(79))
        )

        JobQcInspectionState.objects.filter(job_id=JOB_ID).delete()
        now_iso_str = DT_R2_REWORK.isoformat()

        def _make_insp(review_round: int, role: str, keys: list[str], frames: list[int]) -> None:
            JobQcInspectionState.objects.create(
                job_id=JOB_ID,
                review_round=review_round,
                role=role,
                inspected_cuboids=keys,
                inspected_frames=frames,
                cuboid_evidence={k: {"method": "cuboid_focus", "updated_at": now_iso_str} for k in keys},
            )

        _make_insp(1, "annotator", all_track_keys, [0, 10, 20, 30, 40, 50, 60, 70])
        _make_insp(1, "l1_qc", all_track_keys[:68], [0, 10, 20, 30, 54])
        _make_insp(2, "annotator", r2_ann_keys, r2_ann_frames)
        _make_insp(2, "l1_qc", l1_r2_keys, l1_r2_frames)
        _make_insp(2, "l2_qc", all_track_keys[:24], [0, 10])

        # 4b. Seed canonical Task #14 RulingPrecedent library in Vietnamese (`object_label` matches CVAT labels)
        canonical_prec_codes = ("PREC-0001", "PREC-0002", "PREC-0003", "PREC-0004", "PREC-0005", "PREC-0006")
        RulingPrecedent.objects.filter(task_id=TASK_ID).exclude(code__in=canonical_prec_codes).delete()
        precedent_specs = [
            {
                "code": "PREC-0001",
                "defect_code": "GEO-YAW",
                "object_label": "Vehicle",
                "source_issue": None,
                "situation_tags": ["parked_vehicle", "curbside", "partial_occlusion", "flipped_heading"],
                "decision": (
                    "Căn góc hướng (yaw) của xe theo mặt phẳng sườn thân xe có mật độ tia LiDAR rõ nhất "
                    "thay vì cụm điểm cản xe thưa."
                ),
                "guideline_rule": "G-3D-04: Góc yaw của Vehicle phải bám sát biên chữ L sườn–đuôi xe trong sai số ±3°.",
                "decided_by": users["l2_qc"],
            },
            {
                "code": "PREC-0002",
                "defect_code": "GEO-GND",
                "object_label": "Vehicle",
                "source_issue": None,
                "situation_tags": ["sloped_road", "ground_contact", "ground_clip", "clear_lidar"],
                "decision": (
                    "Hạ mặt đáy hộp 3D tiếp xúc sát vòng tia mặt đường cục bộ ngay dưới vệt bánh xe trên địa hình dốc; "
                    "tuyệt đối không treo đáy theo điểm gương chiếu hậu."
                ),
                "guideline_rule": "G-3D-02: Mặt đáy Z của hộp 3D phải bám mặt đường cục bộ trong phạm vi ±5cm theo độ dốc thực tế.",
                "decided_by": users["l2_qc"],
            },
            {
                "code": "PREC-0003",
                "defect_code": "GEO-POS",
                "object_label": "Vehicle",
                "source_issue": None,
                "situation_tags": ["long_range_sparse", "far_field", "edge_of_range", "sparse_points"],
                "decision": (
                    "Ngoại suy đủ chiều dài xe con tiêu chuẩn (4.6m) hướng ra xa cảm biến "
                    "khi chỉ thu được cụm điểm mặt sau ở cự ly >50m."
                ),
                "guideline_rule": "G-3D-07: Không co ngắn tâm hộp về phía xe tự hành khi điểm LiDAR vùng xa bị khuất mặt trước.",
                "decided_by": users["l2_qc"],
            },
            {
                "code": "PREC-0004",
                "defect_code": "GEO-SIZE",
                "object_label": "Vehicle",
                "source_issue": None,
                "situation_tags": ["side_mirrors", "roof_rack", "clear_lidar"],
                "decision": "Bao trọn cả hai gương chiếu hậu và giá nóc cố định vào bên trong biên hộp giới hạn 3D của phương tiện.",
                "guideline_rule": "G-3D-05: Các chi tiết cứng gắn cố định bên ngoài thân xe phải nằm trong hình hộp 3D.",
                "decided_by": users["l1_qc"],
            },
            {
                "code": "PREC-0005",
                "defect_code": "CLS-LABEL",
                "object_label": "Pedestrian",
                "source_issue": issues_by_id[1261],
                "situation_tags": ["oversized_carry", "clear_lidar"],
                "decision": (
                    "Người đi bộ đeo ba lô lớn có thể vượt nhẹ ngưỡng thể tích chuẩn; "
                    "giữ nguyên lớp Pedestrian và siết gọn bề rộng hộp."
                ),
                "guideline_rule": "G-CLS-03: Vật dụng cá nhân mang trên người được gộp chung vào hộp 3D của lớp Pedestrian.",
                "decided_by": users["l1_qc"],
            },
            {
                "code": "PREC-0006",
                "defect_code": "EXI-DUP",
                "object_label": "Pedestrian",
                "source_issue": issues_by_id[1392],
                "situation_tags": ["duplicate_cluster", "partial_occlusion", "occluded", "heavy_noise"],
                "decision": (
                    "Cặp phản xạ sát nhau trên vỉa hè ở cự ly 31m; giữ lại track người đi bộ chính "
                    "và loại bỏ cụm hộp bóng ma đa đường."
                ),
                "guideline_rule": "G-EXI-02: Loại bỏ cụm điểm phản xạ phụ khi độ chồng lấn BEV > 0.35 với mục tiêu chính.",
                "decided_by": users["l1_qc"],
            },
        ]
        for pspec in precedent_specs:
            create_or_update_precedent(
                code=pspec["code"],
                task_id=TASK_ID,
                source_issue=pspec["source_issue"],
                defect_code=pspec["defect_code"],
                object_label=pspec["object_label"],
                situation_tags=pspec["situation_tags"],
                decision=pspec["decision"],
                guideline_rule=pspec["guideline_rule"],
                decided_by=pspec["decided_by"],
                decided_at=DT_R1_REJECT,
                use_db=True,
            )

    # 5. Write S0 and S1 snapshots; delete stale S2/S3.
    # The baseline is "Round 2 at the annotator step": L1 returned Round 1 for rework, so L1 has
    # never certified the job and S2 must NOT exist yet. It is captured live on the first L1
    # approval, which is what L2's "L1 review (S1->S2)" diff compares against.
    for stale in ("S2", "S3"):
        stale_file = _job_dir(JOB_ID) / f"{stale}.json"
        if stale_file.exists():
            stale_file.unlink()

    write_snapshot(
        JOB_ID,
        "S0",
        s0_rows,
        {
            "captured_at": TS_S0,
            "trigger": "before_first_edit",
            "user": getattr(task.owner, "username", "lechibang"),
            "job_stage": "annotation",
            "job_state": "new",
        },
        overwrite=True,
    )
    write_snapshot(
        JOB_ID,
        "S1",
        s1_rows,
        {
            "captured_at": TS_S1,
            "trigger": "submission",
            "user": users["annotator"].username,
            "job_stage": "validation",
            "job_state": "new",
        },
        overwrite=True,
    )
    # Latest annotator submission == the Round-1 submission until the annotator resubmits.
    write_snapshot(
        JOB_ID,
        "S1_LATEST",
        s1_rows,
        {
            "captured_at": TS_S1,
            "trigger": "submission",
            "user": users["annotator"].username,
            "job_stage": "validation",
            "job_state": "new",
        },
        overwrite=True,
    )
    _write_clean_qc_event_log(
        TASK_ID,
        task.project_id,
        users,
        r1_inspect_tids=all_track_ids,
        r2_track_frames=r2_track_frames,
    )
    ch_stats = _scrub_and_seed_clickhouse(TASK_ID, task.project_id, users)
    clear_roster_cache()
    clear_issue_category_cache()

    return {
        "task_id": TASK_ID,
        "job_id": JOB_ID,
        "restored_live_items": restored_tracks,
        "total_issues": Issue.objects.filter(job_id=JOB_ID).count(),
        "resolved_issues": Issue.objects.filter(job_id=JOB_ID, resolved=True).count(),
        "open_issues": Issue.objects.filter(job_id=JOB_ID, resolved=False).count(),
        "snapshots": sorted(p.stem for p in _job_dir(JOB_ID).glob("S[0-3].json")),
        "clickhouse": ch_stats,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed Round-2 demo baseline on Task #14 / Job #15")
    parser.add_argument("--dry-run", action="store_true", help="Compute snapshot hashes without mutating DB")
    args = parser.parse_args(argv)
    summary = seed_demo_job15(dry_run=args.dry_run)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
