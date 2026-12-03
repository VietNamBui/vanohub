"""E2E API tests covering Items 83–89: CVAT plugin isolation, 2D/3D binding, severity floors, and live CVAT POST."""

from __future__ import annotations

import re

import requests

from e2e_api.conftest import CVAT_URL, E2EContext, plugin_build_batch


def _build_taxonomy_batch(ctx: E2EContext) -> dict:
    tracks = ctx.ann_3d["tracks"]
    t_fail = tracks[0]["id"]
    t_edge = tracks[1]["id"]
    t_cls = tracks[2]["id"]

    f3_start = ctx.cvat_job_3d.get("start_frame") or 0
    f3_end = min(ctx.cvat_job_3d.get("stop_frame") or f3_start, f3_start + 2)
    f2_start = ctx.cvat_job_2d.get("start_frame") or 0
    f2_end = min(ctx.cvat_job_2d.get("stop_frame") or f2_start, f2_start + 1)

    batch_inputs = [
        # 3D job (`job_3d`) issues exercising FPY Fail, Edge, Resolved-skip, Missing-object, and CLS-UNK
        {
            "id": "j3d_fail_trk_brk",
            "dimension": "3d",
            "activatedStateID": 1,
            "states": [
                {"clientID": 1, "objectType": "track", "serverID": t_fail, "points": [1, 1, 0, 0, 0, 0, 4, 2, 1.5]}
            ],
            "frameNumber": f3_start,
            "mode": "defect",
            "code": "TRK-BRK",
            "severity": "minor",  # clamps to major
            "description": "Track split across frames",
            "frameStart": f3_start,
            "frameEnd": f3_end,
        },
        {
            "id": "j3d_edge_bnd",
            "dimension": "3d",
            "activatedStateID": 2,
            "states": [
                {"clientID": 2, "objectType": "track", "serverID": t_edge, "points": [1, 2, 0.5, 0, 0, 0, 4, 2, 1.5]}
            ],
            "frameNumber": f3_start,
            "mode": "defect",
            "code": "BND-DRIFT",
            "severity": "minor",  # clamps to major
            "verdict": "edge",
            "description": "Edge drift on 3D track",
            "frameStart": f3_start,
            "frameEnd": f3_end,
        },
        {
            "id": "j3d_cls_unk",
            "dimension": "3d",
            "activatedStateID": 3,
            "states": [
                {"clientID": 3, "objectType": "track", "serverID": t_cls, "points": [5, 6, 0.5, 0, 0, 0, 2, 2, 1.5]}
            ],
            "frameNumber": f3_start,
            "mode": "clarification",
            "code": "CLS-UNK",
            "severity": "minor",  # clamps to major
            "description": f"Ambiguous 3D cluster on track #{t_cls}",
        },
        {
            "id": "j3d_exi_miss",
            "dimension": "3d",
            "activatedStateID": 1,  # bound cuboid MUST be stripped for EXI-MISS!
            "states": [
                {"clientID": 1, "objectType": "track", "serverID": t_fail, "points": [1, 1, 0, 0, 0, 0, 4, 2, 1.5]}
            ],
            "frameNumber": f3_start + 1,
            "mode": "defect",
            "code": "EXI-MISS",
            "severity": "minor",  # clamps to major
            "verdict": "edge",  # ignored on EXI-MISS
            "description": "Missed motorbike in pointcloud",
        },
        # 2D job (`job_2d`) issues covering the rest of the 14 taxonomy codes + 3D shape/unsaved + 2D 16-pt poly
        {
            "id": "pass_resolved_occ",
            "dimension": "3d",
            "activatedStateID": 4,
            "states": [
                {"clientID": 4, "objectType": "track", "serverID": 502, "points": [2, 2, 0.5, 0, 0, 0, 4, 2, 1.5]}
            ],
            "frameNumber": f2_start,
            "mode": "defect",
            "code": "OCC-WRG",
            "severity": "minor",  # kept minor!
            "verdict": "fail",
            "description": "Occlusion flag resolved before pass",
        },
        {
            "id": "tax_rot_yaw_shape",
            "dimension": "3d",
            "activatedStateID": 5,
            "states": [
                {"clientID": 5, "objectType": "shape", "serverID": 888, "points": [3, 1, 0.5, 0, 0, 0.2, 4, 2, 1.5]}
            ],
            "frameNumber": f2_start,
            "mode": "defect",
            "code": "ROT-YAW",
            "severity": "minor",
            "verdict": "edge",
            "description": "Borderline yaw angle on 3D shape",
            "frameStart": f2_start,
            "frameEnd": f2_end,
        },
        {
            "id": "tax_cls_wrg_2d_poly16",
            "dimension": "2d",
            "activatedStateID": 10,
            "states": [
                {
                    "clientID": 10,
                    "objectType": "shape",
                    "serverID": 55,
                    "shapeType": "polygon",
                    "points": [10, 10, 50, 10, 90, 20, 95, 60, 80, 90, 41, 95, 15, 80, 5, 40],
                    "rotation": 0,
                }
            ],
            "frameNumber": f2_start,
            "mode": "defect",
            "code": "CLS-WRG",
            "severity": "minor",
            "description": "2D polygon wrong class",
        },
        {
            "id": "tax_cls_uncl",
            "dimension": "3d",
            "activatedStateID": 12,
            "states": [{"clientID": 12, "objectType": "track", "points": [1, 2, 3]}],  # unsaved fallback!
            "frameNumber": f2_start,
            "mode": "clarification",
            "code": "CLS-UNCL",
            "unclearAspect": "attribute",
            "severity": "minor",
            "description": "Unsaved cuboid unclear attribute",
        },
        {
            "id": "tax_geo_hdg",
            "dimension": "2d",
            "activatedStateID": None,
            "states": [],
            "frameNumber": f2_start,
            "mode": "defect",
            "code": "GEO-HDG",
            "severity": "minor",
            "description": "Heading 180 flip",
        },
        {
            "id": "tax_pos_shift",
            "dimension": "2d",
            "activatedStateID": None,
            "states": [],
            "frameNumber": f2_start,
            "mode": "defect",
            "code": "POS-SHIFT",
            "severity": "minor",
            "description": "Center shifted",
        },
        {
            "id": "tax_dim_size",
            "dimension": "2d",
            "activatedStateID": None,
            "states": [],
            "frameNumber": f2_start,
            "mode": "defect",
            "code": "DIM-SIZE",
            "severity": "critical",
            "description": "Box way too big",
        },
        {
            "id": "tax_exi_fp_minor",
            "dimension": "2d",
            "activatedStateID": None,
            "states": [],
            "frameNumber": f2_start,
            "mode": "defect",
            "code": "EXI-FP",
            "severity": "minor",
            "description": "Ghost box on noise",
        },
        {
            "id": "tax_atr_wrg",
            "dimension": "2d",
            "activatedStateID": None,
            "states": [],
            "frameNumber": f2_start,
            "mode": "defect",
            "code": "ATR-WRG",
            "severity": "minor",
            "description": "Wrong parked attribute",
        },
        {
            "id": "tax_trk_idsw",
            "dimension": "3d",
            "activatedStateID": 20,
            "states": [
                {"clientID": 20, "objectType": "track", "serverID": 901, "points": [1, 2, 0.5, 0, 0, 0, 4, 2, 1.5]}
            ],
            "frameNumber": f2_start,
            "mode": "defect",
            "code": "TRK-IDSW",
            "severity": "minor",
            "description": "ID switch between two cars",
        },
    ]
    return plugin_build_batch(batch_inputs)


def test_83_cvat_stock_server_and_plugin_bundle_isolation(e2e_ctx: E2EContext) -> None:
    """Item 83 + Choice 1: Stock CVAT serves standalone UI bundle with read-only QC lock and zero VanoHub secrets."""
    about = e2e_ctx.cvat.about()
    assert about.get("name")
    html = requests.get(f"{CVAT_URL}/", timeout=10)
    assert html.status_code == 200
    js_paths = re.findall(r'src="(/assets/[^"]+\.js)"', html.text)
    assert js_paths, "Expected compiled JS bundles in CVAT UI HTML"
    bundle_txt = "".join(requests.get(f"{CVAT_URL}{path}", timeout=15).text for path in js_paths)
    assert "CVAT 2D/3D Issue Logger Extension" in bundle_txt
    assert "Chỉ đọc nhãn (QC)" in bundle_txt
    assert "QC tự sửa" not in bundle_txt
    for secret_name in ("VANOHUB_TOKEN", "CVAT_ACCESS_TOKEN", "DJANGO_SECRET_KEY", "VANOHUB_ACCESS_TOKEN"):
        assert secret_name not in bundle_txt


def test_84_to_89_issue_payloads_and_live_cvat_creation(e2e_ctx: E2EContext) -> None:
    """Items 84–89: 2D/3D triggers, slot binding, severity floors, frame spans, 403 guidance, live POST /api/issues."""
    built = _build_taxonomy_batch(e2e_ctx)
    assert built["slider2d"] is True and built["slider3d"] is True and built["sliderAudio"] is False
    assert built["lockAnnotation"] is False and built["lockValidation"] is True and built["lockAcceptance"] is True
    assert built["qcFixedRemoved"] is True
    assert "assignee" in built["err403"].lower() and "403" in built["err403"]

    bmap = {row["id"]: row for row in built["results"]}
    t_edge = e2e_ctx.ann_3d["tracks"][1]["id"]
    f3_start = e2e_ctx.cvat_job_3d.get("start_frame") or 0
    f3_end = min(e2e_ctx.cvat_job_3d.get("stop_frame") or f3_start, f3_start + 2)

    assert bmap["j3d_edge_bnd"]["payload"]["position"][10] == t_edge + 1
    assert bmap["j3d_edge_bnd"]["payload"]["position"][11] == 0
    assert bmap["tax_rot_yaw_shape"]["payload"]["position"][10] == 0
    assert bmap["tax_rot_yaw_shape"]["payload"]["position"][11] == 888 + 1
    assert bmap["tax_cls_uncl"]["bound"]["unsavedClientId"] == 12
    assert len(bmap["tax_cls_wrg_2d_poly16"]["payload"]["position"]) == 8
    assert bmap["tax_exi_fp_minor"]["payload"]["severity"] == "minor"
    assert bmap["pass_resolved_occ"]["payload"]["severity"] == "minor"
    assert bmap["tax_dim_size"]["payload"]["severity"] == "critical"
    assert f"[FRAMES:{f3_start}-{f3_end}]" in bmap["j3d_edge_bnd"]["payload"]["message"]

    for tj in (e2e_ctx.cvat_job_3d, e2e_ctx.cvat_job_2d):
        e2e_ctx.cvat.update_job(tj["id"], stage="validation", state="in progress", assignee=e2e_ctx.cvat_me["id"])

    target_job_for_item = {
        "j3d_fail_trk_brk": e2e_ctx.job_3d.cvat_job_id,
        "j3d_edge_bnd": e2e_ctx.job_3d.cvat_job_id,
        "j3d_cls_unk": e2e_ctx.job_3d.cvat_job_id,
        "j3d_exi_miss": e2e_ctx.job_3d.cvat_job_id,
    }
    for item_id, entry in bmap.items():
        cvat_jid = target_job_for_item.get(item_id, e2e_ctx.job_2d.cvat_job_id)
        created = e2e_ctx.cvat._request(
            "POST",
            "issues",
            params={"org": e2e_ctx.project.cvat_org_slug},
            json={
                "job": cvat_jid,
                "frame": entry["payload"]["frame"],
                "position": entry["payload"]["position"],
                "message": entry["payload"]["message"],
            },
        )
        e2e_ctx.created_issue_ids.append(created["id"])
        e2e_ctx.posted_issues[item_id] = created["id"]

    f2_start = e2e_ctx.cvat_job_2d.get("start_frame") or 0
    manual_iss = e2e_ctx.cvat._request(
        "POST",
        "issues",
        params={"org": e2e_ctx.project.cvat_org_slug},
        json={
            "job": e2e_ctx.job_2d.cvat_job_id,
            "frame": f2_start,
            "position": [20, 30],
            "message": "Viết tay không mẫu",
        },
    )
    e2e_ctx.created_issue_ids.append(manual_iss["id"])
    e2e_ctx.posted_issues["manual_plain"] = manual_iss["id"]

    auto_iss = e2e_ctx.cvat._request(
        "POST",
        "issues",
        params={"org": e2e_ctx.project.cvat_org_slug},
        json={
            "job": e2e_ctx.job_3d.cvat_job_id,
            "frame": f3_start,
            "position": [30, 40],
            "message": "[E3][major][REF:auto:lidar_precheck] Cảnh báo Auto-QC",
        },
    )
    e2e_ctx.created_issue_ids.append(auto_iss["id"])
    e2e_ctx.posted_issues["auto_qc"] = auto_iss["id"]

    # Resolve all issues on 2D job before PASS test, except manual_plain which tests QC1 resolve RBAC first
    for item_id, cvat_iid in e2e_ctx.posted_issues.items():
        if item_id not in target_job_for_item and item_id not in ("auto_qc", "manual_plain"):
            e2e_ctx.cvat._request("PATCH", f"issues/{cvat_iid}", json={"resolved": True})
    assert len(e2e_ctx.posted_issues) == 16
