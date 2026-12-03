"""E2E API tests covering Items 90–96 + G2 + G3-A + Choice 3 Resolve RBAC."""

from __future__ import annotations

from typing import Any

import requests

from e2e_api.conftest import VANOHUB_API, E2EContext


def test_90_to_95_one_way_sync_parses_all_14_codes_and_3d_targets(e2e_ctx: E2EContext) -> None:
    """Items 90–95: Sync live CVAT issues into VanoHub mock DB and verify parsed taxonomy & 3D bindings."""
    assert e2e_ctx.posted_issues, "Requires test_84_to_89 to post live CVAT issues first"
    pid = e2e_ctx.project.id

    sync_r = requests.post(f"{VANOHUB_API}/projects/{pid}/cvat-sync/", headers=e2e_ctx.pm_headers, timeout=30)
    assert sync_r.status_code == 200, sync_r.text

    for j_obj in (e2e_ctx.job_3d, e2e_ctx.job_2d):
        asg_r = requests.post(
            f"{VANOHUB_API}/projects/{pid}/jobs/{j_obj.id}/assign/",
            headers=e2e_ctx.pm_headers,
            json={"annotator": e2e_ctx.anno_user.id, "qc1_reviewer": e2e_ctx.qc1_user.id},
            timeout=15,
        )
        assert asg_r.status_code == 200, asg_r.text

    all_synced: dict[int, dict[str, Any]] = {}
    for j_obj in (e2e_ctx.job_3d, e2e_ctx.job_2d):
        jr = requests.get(f"{VANOHUB_API}/projects/{pid}/jobs/{j_obj.id}/", headers=e2e_ctx.pm_headers, timeout=15)
        assert jr.status_code == 200
        for iss in jr.json()["issues"]:
            all_synced[iss["id"]] = iss

    tracks = e2e_ctx.ann_3d["tracks"]
    t_fail, t_edge, t_cls = tracks[0]["id"], tracks[1]["id"], tracks[2]["id"]

    expected_taxonomy = [
        ("j3d_exi_miss", "EXI-MISS", "E1", "major", None, None),
        ("tax_cls_wrg_2d_poly16", "CLS-WRG", "E2", "major", None, None),
        ("j3d_cls_unk", "CLS-UNK", "E2", "major", t_cls, None),
        ("tax_cls_uncl", "CLS-UNCL", "E2", "major", None, None),
        ("tax_geo_hdg", "GEO-HDG", "E3", "major", None, None),
        ("tax_pos_shift", "POS-SHIFT", "E3", "major", None, None),
        ("tax_dim_size", "DIM-SIZE", "E3", "critical", None, None),
        ("tax_rot_yaw_shape", "ROT-YAW", "E3", "major", None, 888),
        ("j3d_edge_bnd", "BND-DRIFT", "E3", "major", t_edge, None),
        ("tax_exi_fp_minor", "EXI-FP", "E4", "minor", None, None),
        ("tax_atr_wrg", "ATR-WRG", "E5", "major", None, None),
        ("pass_resolved_occ", "OCC-WRG", "E5", "minor", 502, None),
        ("tax_trk_idsw", "TRK-IDSW", "E6", "major", 901, None),
        ("j3d_fail_trk_brk", "TRK-BRK", "E6", "major", t_fail, None),
    ]
    for key, exp_code, exp_cat, exp_sev, exp_tid, exp_sid in expected_taxonomy:
        row = all_synced[e2e_ctx.posted_issues[key]]
        assert (row["defect_code"], row["primary_category"], row["severity"], row["track_id"], row["shape_id"]) == (
            exp_code,
            exp_cat,
            exp_sev,
            exp_tid,
            exp_sid,
        ), f"{key}: {row}"

    manual_row = all_synced[e2e_ctx.posted_issues["manual_plain"]]
    assert (manual_row["defect_code"], manual_row["primary_category"], manual_row["severity"]) == ("", "", "minor")
    assert e2e_ctx.posted_issues["auto_qc"] not in all_synced


def test_96_choice3_resolve_rbac_blocks_pm_outsider_anno_and_other_qc1(e2e_ctx: E2EContext) -> None:
    """Item 96 + Choice 3: Outsider->404, Anno->403, PM->403, OtherQC1->403, Assigned QC1 in QC1 stage->200."""
    pid = e2e_ctx.project.id
    manual_id = e2e_ctx.posted_issues["manual_plain"]
    res_url = f"{VANOHUB_API}/projects/{pid}/jobs/{e2e_ctx.job_2d.id}/issues/{manual_id}/resolve/"

    assert (
        requests.post(res_url, headers=e2e_ctx.outsider_headers, json={"resolved": True}, timeout=10).status_code == 404
    )
    assert requests.post(res_url, headers=e2e_ctx.anno_headers, json={"resolved": True}, timeout=10).status_code == 403
    assert requests.post(res_url, headers=e2e_ctx.pm_headers, json={"resolved": True}, timeout=10).status_code == 403
    assert (
        requests.post(res_url, headers=e2e_ctx.other_qc1_headers, json={"resolved": True}, timeout=10).status_code
        == 403
    )

    ok_res = requests.post(res_url, headers=e2e_ctx.qc1_headers, json={"resolved": True}, timeout=10)
    assert ok_res.status_code == 200 and ok_res.json()["resolved"] is True
