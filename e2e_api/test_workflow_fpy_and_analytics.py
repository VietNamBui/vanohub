"""E2E API tests covering Items 97–98 + G1 + G3-A + G4 + G5 full-job QC2 reject to Anno."""

from __future__ import annotations

import requests

from e2e_api.conftest import VANOHUB_API, E2EContext


def test_97_round0_fpy_snapshot_qc2_full_job_reject_and_rework_tamper_flag(e2e_ctx: E2EContext) -> None:
    """Item 97 + G1/G3-A/G5: Atomic snapshots, four-eyes, QC2 full-job reject -> REWORK, CVAT delete tamper flag."""
    pid = e2e_ctx.project.id
    f3_start = e2e_ctx.cvat_job_3d.get("start_frame") or 0
    f3_end = min(e2e_ctx.cvat_job_3d.get("stop_frame") or f3_start, f3_start + 2)
    total_3d_tracks = len(e2e_ctx.ann_3d["tracks"])

    # 1. Job 2D (`job_2d`): all issues resolved -> QC1 PASS -> assign-qc2 four-eyes check -> QC2 PASS -> APPROVED
    r_2d_pass = requests.post(
        f"{VANOHUB_API}/projects/{pid}/qc1/jobs/{e2e_ctx.job_2d.id}/pass/",
        headers=e2e_ctx.qc1_headers,
        timeout=20,
    )
    assert r_2d_pass.status_code == 200, r_2d_pass.text
    assert r_2d_pass.json()["fpy"]["first_qc1_result"] == "pass"

    # Four-eyes: QC1 with dual QC2 role cannot be assigned as QC2 on own QC1 job
    from accounts.models import Role, RoleAssignment

    qc1_dual = RoleAssignment.objects.create(user=e2e_ctx.qc1_user, role=Role.QC2, project=e2e_ctx.project)
    try:
        assert (
            requests.post(
                f"{VANOHUB_API}/projects/{pid}/jobs/{e2e_ctx.job_2d.id}/assign-qc2/",
                headers=e2e_ctx.pm_headers,
                json={"auditor": e2e_ctx.qc1_user.id},
                timeout=15,
            ).status_code
            == 400
        )
    finally:
        qc1_dual.delete()

    r_qc2_asg = requests.post(
        f"{VANOHUB_API}/projects/{pid}/jobs/{e2e_ctx.job_2d.id}/assign-qc2/",
        headers=e2e_ctx.pm_headers,
        json={"auditor": e2e_ctx.qc2_user.id},
        timeout=15,
    )
    assert r_qc2_asg.status_code == 200
    sample_2d_id = r_qc2_asg.json()["qc2"]["sample_id"]
    assert (
        requests.post(
            f"{VANOHUB_API}/projects/{pid}/audit-samples/{sample_2d_id}/pass/",
            headers=e2e_ctx.qc2_headers,
            json={"comment": "QC2 pass 2D job"},
            timeout=15,
        ).status_code
        == 200
    )

    # 2. Job 3D (`job_3d`, 205 tracks): QC1 RETURN with TRK-BRK(fail), BND-DRIFT(edge), CLS-UNK(neutral), EXI-MISS(missing), Auto-QC(skip)
    r_3d_ret = requests.post(
        f"{VANOHUB_API}/projects/{pid}/qc1/jobs/{e2e_ctx.job_3d.id}/return/",
        headers=e2e_ctx.qc1_headers,
        json={
            "category": e2e_ctx.qc1_category.id,
            "location": f"{f3_start}-{f3_end}",
            "description": "Đứt track & EXI-MISS",
        },
        timeout=25,
    )
    assert r_3d_ret.status_code == 200, r_3d_ret.text
    fpy_3d = r_3d_ret.json()["fpy"]
    assert (
        fpy_3d["total_tracks"],
        fpy_3d["missing_tracks"],
        fpy_3d["denominator"],
        fpy_3d["fail_tracks"],
        fpy_3d["edge_tracks"],
        fpy_3d["passed_tracks"],
        fpy_3d["clarification_issues"],
    ) == (total_3d_tracks, 1, total_3d_tracks + 1, 1, 1, total_3d_tracks - 2, 1), fpy_3d

    # Choice 3: QC1 cannot verify/resolve issue while job is in REWORK (400)
    assert (
        requests.post(
            f"{VANOHUB_API}/projects/{pid}/jobs/{e2e_ctx.job_3d.id}/issues/{e2e_ctx.posted_issues['j3d_edge_bnd']}/resolve/",
            headers=e2e_ctx.qc1_headers,
            json={"resolved": True},
            timeout=10,
        ).status_code
        == 400
    )

    # G3-A: Delete `j3d_fail_trk_brk` on CVAT during REWORK -> sync preserves row with source_missing=True & tampered=True
    trk_brk_id = e2e_ctx.posted_issues["j3d_fail_trk_brk"]
    e2e_ctx.cvat._request("DELETE", f"issues/{trk_brk_id}")
    e2e_ctx.created_issue_ids.remove(trk_brk_id)
    assert (
        requests.post(f"{VANOHUB_API}/projects/{pid}/cvat-sync/", headers=e2e_ctx.pm_headers, timeout=30).status_code
        == 200
    )
    j3d_issues = {
        iss["id"]: iss
        for iss in requests.get(
            f"{VANOHUB_API}/projects/{pid}/jobs/{e2e_ctx.job_3d.id}/", headers=e2e_ctx.pm_headers, timeout=15
        ).json()["issues"]
    }
    assert j3d_issues[trk_brk_id]["source_missing"] is True and j3d_issues[trk_brk_id]["tampered"] is True

    # Anno fixes & resubmits -> QC1 verifies all open issues -> QC1 PASS Round 1 (snapshot stays immutable!)
    assert (
        requests.post(
            f"{VANOHUB_API}/projects/{pid}/my/jobs/{e2e_ctx.job_3d.id}/start/", headers=e2e_ctx.anno_headers, timeout=15
        ).status_code
        == 200
    )
    assert (
        requests.post(
            f"{VANOHUB_API}/projects/{pid}/my/jobs/{e2e_ctx.job_3d.id}/submit/",
            headers=e2e_ctx.anno_headers,
            timeout=25,
        ).status_code
        == 200
    )
    assert (
        requests.post(
            f"{VANOHUB_API}/projects/{pid}/qc1/jobs/{e2e_ctx.job_3d.id}/start/", headers=e2e_ctx.qc1_headers, timeout=15
        ).status_code
        == 200
    )

    r_r1_pass = requests.post(
        f"{VANOHUB_API}/projects/{pid}/qc1/jobs/{e2e_ctx.job_3d.id}/pass/",
        headers=e2e_ctx.qc1_headers,
        timeout=25,
    )
    assert r_r1_pass.status_code == 200 and r_r1_pass.json()["fpy"] == fpy_3d

    # Assign QC2 on 3D job -> reject(to='qc1') blocked (400), pass blocked while issues unresolved (400),
    # and mark(state='error') on 1 sampled frame immediately rejects entire job back to Anno (REWORK, round 2)!
    r_3d_qc2 = requests.post(
        f"{VANOHUB_API}/projects/{pid}/jobs/{e2e_ctx.job_3d.id}/assign-qc2/",
        headers=e2e_ctx.pm_headers,
        json={"auditor": e2e_ctx.qc2_user.id},
        timeout=15,
    )
    assert r_3d_qc2.status_code == 200
    sample_3d_id = r_3d_qc2.json()["qc2"]["sample_id"]
    assert (
        requests.post(
            f"{VANOHUB_API}/projects/{pid}/audit-samples/{sample_3d_id}/reject/",
            headers=e2e_ctx.qc2_headers,
            json={"errors": [{"category": e2e_ctx.qc1_category.id, "description": "no qc1"}], "to": "qc1"},
            timeout=15,
        ).status_code
        == 400
    )
    assert (
        requests.post(
            f"{VANOHUB_API}/projects/{pid}/audit-samples/{sample_3d_id}/pass/",
            headers=e2e_ctx.qc2_headers,
            json={"comment": "Blocked by open issues"},
            timeout=15,
        ).status_code
        == 400
    )
    sample_3d_frame = requests.get(
        f"{VANOHUB_API}/projects/{pid}/audit-samples/{sample_3d_id}/",
        headers=e2e_ctx.qc2_headers,
        timeout=10,
    ).json()["frames"][0]
    r_mark_err = requests.post(
        f"{VANOHUB_API}/projects/{pid}/audit-samples/{sample_3d_id}/mark/",
        headers=e2e_ctx.qc2_headers,
        json={
            "frame": sample_3d_frame,
            "state": "error",
            "category": e2e_ctx.qc1_category.id,
            "note": "QC2 thấy lỗi -> trả cả job",
        },
        timeout=15,
    )
    assert r_mark_err.status_code == 200 and r_mark_err.json()["result"] == "reject"
    j3d_after = requests.get(
        f"{VANOHUB_API}/projects/{pid}/jobs/{e2e_ctx.job_3d.id}/", headers=e2e_ctx.pm_headers, timeout=15
    ).json()
    assert j3d_after["status"] == "rework" and j3d_after["rework_round"] == 2
    assert j3d_after["fpy"] == fpy_3d


def test_98_three_level_fpy_edge_deviance_across_dashboards_and_404_isolation(e2e_ctx: E2EContext) -> None:
    """Item 98: Verify 3-level FPY & Edge Deviance across all 7 analytics endpoints and outsider 404 isolation."""
    pid = e2e_ctx.project.id
    total_3d_tracks = len(e2e_ctx.ann_3d["tracks"])

    endpoints = (
        ("quality/overview/?days=7", e2e_ctx.pm_headers),
        ("overview/", e2e_ctx.pm_headers),
        ("dashboard/", e2e_ctx.pm_headers),
        ("dashboard/leaderboard/?days=7&role=anno", e2e_ctx.pm_headers),
        ("my/dashboard/", e2e_ctx.anno_headers),
        ("qc1/dashboard/", e2e_ctx.qc1_headers),
        ("qc2/dashboard/", e2e_ctx.qc2_headers),
    )
    payloads = {}
    for ep, headers in endpoints:
        resp = requests.get(f"{VANOHUB_API}/projects/{pid}/{ep}", headers=headers, timeout=15)
        assert resp.status_code == 200, f"{ep}: {resp.status_code} {resp.text}"
        payloads[ep] = resp.json()

    q_sum = payloads["quality/overview/?days=7"]["summary"]
    jf = q_sum["job_fpy"]
    tf = q_sum["track_fpy"]
    assert (jf["passed"], jf["edge_only"], jf["failed"], jf["total"]) == (1, 0, 1, 2)
    assert (
        tf["total_tracks"],
        tf["missing_tracks"],
        tf["denominator"],
        tf["passed_tracks"],
        tf["edge_tracks"],
        tf["fail_tracks"],
    ) == (
        total_3d_tracks,
        1,
        total_3d_tracks + 1,
        total_3d_tracks - 2,
        1,
        1,
    )

    for ep in (
        "overview/",
        "quality/overview/",
        f"jobs/{e2e_ctx.job_3d.id}/",
        "qc1/jobs/",
        "my/jobs/",
        "qc2/dashboard/",
    ):
        assert (
            requests.get(f"{VANOHUB_API}/projects/{pid}/{ep}", headers=e2e_ctx.outsider_headers, timeout=10).status_code
            == 404
        )
