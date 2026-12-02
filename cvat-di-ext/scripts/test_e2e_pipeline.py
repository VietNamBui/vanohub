#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
End-to-End DRF / API Check for the 4-Role / 5-Tier 3D Defect Management Pipeline:
pre_qc ---> annotator <==> l1_qc <==> l2_qc <==> dept_head ---> completed
(CVAT stages: annotation -> validation -> l2_qc -> acceptance -> completed)

Validates:
  - Pre-QC switch-case tool dispatcher ('demo' + 'external_findings' via ErrorTaxonomy)
  - Privacy-safe 3D metadata issues (zero screenshots / sensor data URIs)
  - Forced 100% cuboid & track-frame inspection gates for Annotator and L1 QC (Q1),
    with configurable L2 QC & Dept Head thresholds (l1_configurable=False)
  - Max annotator rework cap = 1 (1st L1->Annotator rework allowed; 2nd rework &
    L2 return_to_annotator blocked; rework blocked at 100% completion with 0 open issues;
    rejection_note suppressed once step reaches 100% or completed)
  - L2 -> L1 round-trip rework when L2 flags an open defect
  - Dept Head defect-flagging RBAC at dept_head step + full freeze after completed
  - S0 -> S1 -> S2 -> S3 snapshot lineage & outcomes telemetry

Runs inside an atomic rollback transaction + isolated temp directories so live Job #15
data, snapshots, and logs are never mutated or wiped.

Usage:
    docker exec -i cvat_server /opt/venv/bin/python - < scripts/test_e2e_pipeline.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import django

if not os.environ.get("DJANGO_SETTINGS_MODULE"):
    os.environ["DJANGO_SETTINGS_MODULE"] = "cvat.settings.production"
django.setup()

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import transaction
from django.test.utils import override_settings
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from cvat.apps.engine.models import (
    Comment,
    Issue,
    Job,
    LabeledShape,
    LabeledTrack,
    StageChoice,
    StateChoice,
)
from cvat_ext.issue_category import clear_issue_category_cache, ensure_issue_category_meta
from cvat_ext.issue_gate import (
    _RECENT_QC_CLIENT_EVENTS,
    check_user_can_change_issue_resolution,
    check_user_can_create_issue,
    check_user_can_mutate_annotations,
)
from cvat_ext.job_roster import (
    clear_roster_cache,
    get_job_annotator_rework_count,
    get_job_pipeline_step,
    get_job_rejection_note,
    get_job_work_state,
    save_job_roster,
    set_job_pipeline_step,
)
from cvat_ext.models import IssueCategoryMeta, JobPipelineState, JobQcInspectionState

User = get_user_model()


def log_step(name: str) -> None:
    print(f"\n{'=' * 68}\n>>> {name}\n{'=' * 68}")


def inspect_100_percent(client: APIClient, job: Job, mode: str = "e2e_full_audit") -> int:
    """Posts 100% cuboid + frame + faulty-track checkpoint inspections via /qc-events."""
    seg = job.segment
    start_f = int(getattr(seg, "start_frame", 0) or 0)
    stop_f = int(getattr(seg, "stop_frame", start_f) or start_f)
    frames = list(range(start_f, stop_f + 1)) or [0]

    tids = sorted(int(t) for t in LabeledTrack.objects.filter(job=job).values_list("id", flat=True))
    sids = sorted(int(s) for s in LabeledShape.objects.filter(job=job).values_list("id", flat=True))

    events: list[dict] = []
    t_chunks = [tids[i : i + 8] for i in range(0, len(tids), 8)] or [[]]
    s_chunks = [sids[i : i + 8] for i in range(0, len(sids), 8)]
    n_slots = max(len(frames), len(t_chunks), len(s_chunks), 1)

    for idx in range(n_slots):
        ev: dict = {
            "event_type": "qc_cuboid_inspect",
            "frame": frames[idx % len(frames)],
            "inspection_mode": mode,
            "dwell_ms": 800,
        }
        if idx < len(t_chunks) and t_chunks[idx]:
            ev["focused_track_ids"] = t_chunks[idx]
        elif tids:
            ev["focused_track_ids"] = tids[:2]
        if idx < len(s_chunks) and s_chunks[idx]:
            ev["focused_shape_ids"] = s_chunks[idx]
        events.append(ev)

    # Include any explicit faulty-track frame checkpoints reported by qc-sampling-status
    st_resp = client.get(f"/api/server/qc-sampling-status?job_id={job.id}")
    if st_resp.status_code == 200 and isinstance(st_resp.data, dict):
        for tc in st_resp.data.get("faulty_track_checks") or []:
            tid = tc.get("track_id")
            for mf in tc.get("missing_frames") or []:
                events.append(
                    {
                        "event_type": "qc_cuboid_inspect",
                        "frame": int(mf),
                        "focused_track_ids": [int(tid)],
                        "inspection_mode": "faulty_track_frame_step",
                        "dwell_ms": 1200,
                    }
                )

    written = 0
    for offset in range(0, len(events), 80):
        batch = events[offset : offset + 80]
        r = client.post(f"/api/jobs/{job.id}/qc-events", {"events": batch}, format="json")
        assert r.status_code == 200, f"qc-events failed: {r.status_code}: {r.data}"
        written += int(r.data.get("written_count", len(batch)))
    return written


def run_e2e_test(job_id: int = 15) -> None:
    pre_issue_count = Issue.objects.filter(job_id=job_id).count()
    pre_job = Job.objects.get(id=job_id)
    pre_stage, pre_state, pre_assignee_id = pre_job.stage, pre_job.state, pre_job.assignee_id

    tmp_root = tempfile.TemporaryDirectory()
    tmp_path = Path(tmp_root.name)
    snap_dir = tmp_path / "snapshots"
    log_dir = tmp_path / "logs"
    thresholds_file = tmp_path / "thresholds.json"
    snap_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    prev_snap_env = os.environ.get("CVAT_EXT_SNAPSHOT_ROOT")
    prev_log_env = os.environ.get("CVAT_EXT_LOG_ROOT")
    os.environ["CVAT_EXT_SNAPSHOT_ROOT"] = str(snap_dir)
    os.environ["CVAT_EXT_LOG_ROOT"] = str(log_dir)
    _RECENT_QC_CLIENT_EVENTS.clear()

    try:
        with override_settings(DEFECT_MATRIX_THRESHOLDS_FILE=str(thresholds_file)):
            with transaction.atomic():
                try:
                    _execute_pipeline_assertions(job_id)
                finally:
                    transaction.set_rollback(True)
                    _RECENT_QC_CLIENT_EVENTS.clear()
                    clear_roster_cache()
                    clear_issue_category_cache()
    finally:
        if prev_snap_env is None:
            os.environ.pop("CVAT_EXT_SNAPSHOT_ROOT", None)
        else:
            os.environ["CVAT_EXT_SNAPSHOT_ROOT"] = prev_snap_env
        if prev_log_env is None:
            os.environ.pop("CVAT_EXT_LOG_ROOT", None)
        else:
            os.environ["CVAT_EXT_LOG_ROOT"] = prev_log_env
        tmp_root.cleanup()

    post_job = Job.objects.get(id=job_id)
    post_issue_count = Issue.objects.filter(job_id=job_id).count()
    assert post_issue_count == pre_issue_count, (
        f"Rollback safety check failed: issues {post_issue_count} != {pre_issue_count}"
    )
    assert (post_job.stage, post_job.state, post_job.assignee_id) == (
        pre_stage,
        pre_state,
        pre_assignee_id,
    ), "Rollback safety check failed: job state mutated"
    print(
        f"✓ Atomic rollback verified: Job #{job_id} untouched "
        f"(issues={post_issue_count}, stage={post_job.stage}, state={post_job.state})"
    )


def _execute_pipeline_assertions(job_id: int) -> None:
    log_step(f"SETUP: Initializing isolated E2E state for Job #{job_id}")
    job = Job.objects.select_related("segment", "segment__task").get(id=job_id)

    users = {}
    for role in ("annotator", "l1_qc", "l2_qc", "dept_head"):
        username = f"e2e_{role}"
        u, _ = User.objects.get_or_create(username=username, defaults={"is_active": True})
        u.set_password("pass1234")
        u.is_superuser = False
        u.is_staff = False
        u.save()
        user_grp = Group.objects.filter(name="user").first()
        if user_grp:
            u.groups.set([user_grp])
        users[role] = u

    Issue.objects.filter(job=job).delete()
    JobQcInspectionState.objects.filter(job_id=job.id).delete()

    roster_slots = {
        "annotator_id": users["annotator"].id,
        "l1_qc_id": users["l1_qc"].id,
        "l2_qc_id": users["l2_qc"].id,
        "dept_head_id": users["dept_head"].id,
    }
    save_job_roster(job.id, roster_slots, task_id=job.segment.task_id)
    set_job_pipeline_step(job.id, "pre_qc", work_state="new", clear_rejection_note=True)
    JobPipelineState.objects.filter(job_id=job.id).update(review_round=1, round_started_at=None)
    clear_roster_cache()
    clear_issue_category_cache()

    job.assignee = users["l1_qc"]
    job.stage = StageChoice.ANNOTATION
    job.state = StateChoice.NEW
    job.save()

    jps = JobPipelineState.objects.get(job_id=job.id)
    assert (
        jps.pipeline_step == "pre_qc"
        and jps.work_state == "new"
        and get_job_annotator_rework_count(job) == 0
    )
    print("✓ JobPipelineState initialized at step='pre_qc', work_state='new', rework_count=0")

    def get_client(role: str) -> APIClient:
        c = APIClient()
        c.force_authenticate(user=users[role])
        return c

    c_annotator = get_client("annotator")
    c_l1 = get_client("l1_qc")
    c_l2 = get_client("l2_qc")
    c_dh = get_client("dept_head")

    first_tid = (
        LabeledTrack.objects.filter(job=job).order_by("id").values_list("id", flat=True).first()
        or 1
    )

    # ==========================================================================
    # STEP 0: PRE-QC SWITCH-CASE DISPATCHER, S0 BASELINE & RELEASE
    # ==========================================================================
    log_step("STEP 0: Pre-QC switch-case dispatcher ('external_findings' & 'demo') + release")

    resp_ext = c_l1.post(
        f"/api/jobs/{job.id}/preqc-ingest",
        {
            "runner": "external_findings",
            "capture_s0": False,
            "auto_file_issues": False,
            "external_findings": [
                {
                    "finding_type": "FLOATING_OBJECT",
                    "frame": 0,
                    "track_id": int(first_tid),
                    "message": "External tool detected floating cuboid",
                }
            ],
        },
        format="json",
    )
    assert resp_ext.status_code == 200, f"external_findings failed: {resp_ext.status_code}: {resp_ext.data}"
    ext_eval = resp_ext.data.get("preliminary_eval") or {}
    assert ext_eval.get("by_code", {}).get("GEO-GND") == 1, f"Unexpected by_code: {ext_eval}"
    assert ext_eval.get("matrix_symbols", {}).get("Z") == 1, f"Unexpected symbols: {ext_eval}"
    print("✓ Pre-QC 'external_findings' switch-case mapped FLOATING_OBJECT -> GEO-GND (symbol Z)")

    resp_demo = c_l1.post(
        f"/api/jobs/{job.id}/preqc-ingest",
        {"runner": "demo", "capture_s0": True, "auto_file_issues": False},
        format="json",
    )
    assert resp_demo.status_code == 200, f"demo preqc failed: {resp_demo.status_code}: {resp_demo.data}"
    assert resp_demo.data.get("runner") == "demo"
    assert isinstance((resp_demo.data.get("preliminary_eval") or {}).get("by_code"), dict)
    print("✓ Pre-QC 'demo' switch-case captured S0 & returned preliminary_eval")

    resp = c_l1.post(f"/api/jobs/{job.id}/qc-stage-transition", {"action": "advance"}, format="json")
    assert resp.status_code == 200, f"Pre-QC release failed: {resp.status_code}: {resp.data}"
    job.refresh_from_db()
    assert get_job_pipeline_step(job) == "annotator"
    assert get_job_work_state(job) == "new"
    assert job.assignee == users["annotator"]
    print("✓ Pre-QC -> Annotator released cleanly")

    resp_jump = c_annotator.patch(f"/api/jobs/{job.id}", {"stage": "acceptance"}, format="json")
    assert resp_jump.status_code in (400, 403)
    print(f"✓ Direct PATCH stage jump blocked (HTTP {resp_jump.status_code})")

    resp_sw = c_annotator.post(
        f"/api/jobs/{job.id}/qc-stage-transition", {"action": "start_work"}, format="json"
    )
    assert resp_sw.status_code == 200
    print("✓ Annotator start_work -> work_state='in progress'")

    # ==========================================================================
    # TIER 1: ANNOTATOR RBAC, PRIVACY-SAFE CLARIFICATION & FORCED 100% GATE
    # ==========================================================================
    log_step("TIER 1: Annotator RBAC, Prelabel FP dismissal & forced 100% coverage gate")
    req_annotator = SimpleNamespace(user=users["annotator"])
    check_user_can_mutate_annotations(req_annotator, job)
    for r_name in ("l1_qc", "l2_qc", "dept_head"):
        try:
            check_user_can_mutate_annotations(SimpleNamespace(user=users[r_name]), job)
            raise AssertionError(f"{r_name} should NOT mutate annotations at annotator step")
        except PermissionDenied:
            pass
    print("✓ Annotator can mutate cuboids; review roles blocked at annotator step")

    try:
        check_user_can_create_issue(req_annotator, job, message="[GEO-SIZE][major] Sai kích thước")
        raise AssertionError("Annotator should NOT flag QC defect codes")
    except PermissionDenied:
        print("✓ Annotator blocked from flagging QC defect codes")

    # Privacy-safe CLS-UNK clarification (metadata & 3D coords only, zero screenshots)
    cls_unk_msg = "[CLS-UNK][major] Đối tượng chưa rõ phân loại [PARAMS:sub_code=CLS-UNK]"
    check_user_can_create_issue(req_annotator, job, message=cls_unk_msg)
    unk_issue = Issue.objects.create(
        job=job, owner=users["annotator"], frame=0, position=[10.0, 20.0, 0.0]
    )
    Comment.objects.create(issue=unk_issue, owner=users["annotator"], message=cls_unk_msg)
    unk_meta = IssueCategoryMeta.objects.get(issue=unk_issue)
    assert unk_meta.category == "human_qc" and unk_meta.source == "clarification"
    print("✓ Privacy-safe CLS-UNK escalation persisted (category='human_qc', source='clarification')")

    prelabel_true_fp = Issue.objects.create(
        job=job, owner=users["l1_qc"], frame=0, position=[2.0, 2.0, 0.0]
    )
    Comment.objects.create(
        issue=prelabel_true_fp,
        owner=users["l1_qc"],
        message="[EXI-EXTRA][major][REF:preqc:0:track_1:ghost] Hộp dư do nhiễu mưa",
    )
    ensure_issue_category_meta(prelabel_true_fp, category="prelabel", source="preqc")

    prelabel_wrong_fp = Issue.objects.create(
        job=job, owner=users["l1_qc"], frame=0, position=[4.0, 4.0, 0.0]
    )
    Comment.objects.create(
        issue=prelabel_wrong_fp,
        owner=users["l1_qc"],
        message="[EXI-MISS][major][REF:preqc:0:cloud:miss] Thiếu cụm người đi xe đạp",
    )
    ensure_issue_category_meta(prelabel_wrong_fp, category="prelabel", source="preqc")

    defect_issue = Issue.objects.create(
        job=job,
        owner=users["l1_qc"],
        frame=0,
        position=[5.0, 5.0, 0.0, 0, 0, 0, 2.0, 1.5, 1.2],
    )
    Comment.objects.create(
        issue=defect_issue, owner=users["l1_qc"], message="[GEO-SIZE][major] Hộp hụt kích thước"
    )

    resp_patches = c_annotator.get(f"/api/jobs/{job.id}/tier1-patches")
    assert resp_patches.status_code == 200 and "patches" in resp_patches.data
    print("✓ Annotator queried GET /tier1-patches (HTTP 200)")

    resp_bad_fp = c_annotator.post(
        f"/api/issues/{defect_issue.id}/qc-transition",
        {"transition": "dismiss_prelabel_fp", "detail": "Thử bỏ qua lỗi QC"},
        format="json",
    )
    assert resp_bad_fp.status_code == 403
    print("✓ Annotator blocked from dismissing Human QC defect as FP (HTTP 403)")

    for fp_iss, reason in (
        (prelabel_true_fp, "Nhiễu phản xạ mặt đường"),
        (prelabel_wrong_fp, "Nhầm bụi cây ven đường"),
    ):
        r_fp = c_annotator.post(
            f"/api/issues/{fp_iss.id}/qc-transition",
            {"transition": "dismiss_prelabel_fp", "detail": reason},
            format="json",
        )
        assert r_fp.status_code == 200 and r_fp.data["is_dismissed_fp"] is True
    print("✓ Annotator dismissed 2 prelabel FPs via POST /issues/:id/qc-transition")

    # Blocked while human_qc defect is unaddressed
    resp_blk1 = c_annotator.post(
        f"/api/jobs/{job.id}/qc-stage-transition", {"action": "advance"}, format="json"
    )
    assert resp_blk1.status_code == 400
    print("✓ Submit blocked while unaddressed Human QC defect exists (HTTP 400)")

    resp_addr = c_annotator.post(
        f"/api/issues/{defect_issue.id}/qc-transition",
        {"transition": "addressed", "detail": "Đã chỉnh kích thước hộp 3D"},
        format="json",
    )
    assert resp_addr.status_code == 200

    # Forced 100% Annotator Cuboid/Track-Frame Gate: STILL blocked before 100% inspection!
    resp_blk_cov = c_annotator.post(
        f"/api/jobs/{job.id}/qc-stage-transition", {"action": "advance"}, format="json"
    )
    assert resp_blk_cov.status_code == 400, (
        f"Expected 400 before 100% annotator cuboid coverage, got {resp_blk_cov.status_code}"
    )
    print("✓ Forced 100% Annotator coverage gate blocked submit before full inspection (HTTP 400)")

    n_ev = inspect_100_percent(c_annotator, job, mode="annotator_r1_full")
    resp = c_annotator.post(
        f"/api/jobs/{job.id}/qc-stage-transition", {"action": "advance"}, format="json"
    )
    assert resp.status_code == 200, f"Annotator advance failed: {resp.status_code}: {resp.data}"
    job.refresh_from_db()
    assert resp.data["pipeline_step"] == "l1_qc" and job.stage == StageChoice.VALIDATION
    print(f"✓ Annotator inspected 100% ({n_ev} events) & submitted -> l1_qc (HTTP 200)")

    try:
        check_user_can_mutate_annotations(SimpleNamespace(user=users["annotator"]), job)
        raise AssertionError("Annotator must be locked out during L1 review")
    except PermissionDenied:
        print("✓ Annotator locked out of editing cuboids at l1_qc")

    # ==========================================================================
    # TIER 2: L1 QC FORCED 100% GATE, REWORK CAP = 1 & CONFIGURABLE L2/DH
    # ==========================================================================
    log_step("TIER 2: L1 QC forced 100% gate, rework cap = 1 (1st allowed, 2nd blocked)")

    # Verify threshold lock metadata + configurable L2/DH save
    th_get = c_l2.get(f"/api/jobs/{job.id}/defect-matrix/thresholds")
    assert th_get.status_code == 200
    assert th_get.data.get("l1_configurable") is False
    assert th_get.data["thresholds"].get("max_rework_count") == 1

    th_save = c_l2.put(
        f"/api/jobs/{job.id}/defect-matrix/thresholds",
        {
            "annotator_cuboid_rate": 0.25,  # must remain locked at 1.0!
            "qc_round_cuboid_rates": [0.3, 0.3, 0.3],  # must remain locked at [1.0, 1.0, 1.0]!
            "l2_qc_job_sample_rate": 1.0,
            "l2_qc_round_cuboid_rates": [1.0, 1.0],
            "dept_head_cuboid_rate": 0.5,
            "qc_round_policy": "warn",
        },
        format="json",
    )
    assert th_save.status_code == 200
    assert th_save.data["thresholds"]["dept_head_cuboid_rate"] == 0.5
    eff_st = c_l1.get(f"/api/server/qc-sampling-status?job_id={job.id}")
    assert eff_st.status_code == 200
    assert eff_st.data["l1_configurable"] is False
    assert eff_st.data["annotator_cuboid_rate"] == 1.0
    assert eff_st.data["l1_round_rates"] == [1.0]
    assert eff_st.data["policy"] == "block"
    assert eff_st.data["dept_head_cuboid_rate"] == 0.5
    print("✓ Sampling gate: Annotator & Q1 enforced at 100%, while L2 & Dept Head are configurable")

    c_l1.post(f"/api/jobs/{job.id}/qc-stage-transition", {"action": "start_work"}, format="json")
    roster_r1 = c_l1.get(f"/api/jobs/{job.id}/qc-roster")
    assert roster_r1.status_code == 200
    assert roster_r1.data["rework_count"] == 0 and roster_r1.data["can_request_rework"] is True

    # L1 QC reopens wrongly-dismissed prelabel -> promoted to human_qc
    reopen_resp = c_l1.post(
        f"/api/issues/{prelabel_wrong_fp.id}/qc-transition",
        {"transition": "reopen"},
        format="json",
    )
    assert reopen_resp.status_code == 200 and reopen_resp.data["issue_category"] == "human_qc"
    print("✓ L1 QC reopened dismissed prelabel -> promoted to 'human_qc'")

    # 1st Rework (0 -> 1): ALLOWED
    resp_rej1 = c_l1.post(
        f"/api/jobs/{job.id}/qc-stage-transition",
        {"action": "reject", "reason": f"Vẽ bổ sung hộp người đi xe đạp cho lỗi #{prelabel_wrong_fp.id}"},
        format="json",
    )
    assert resp_rej1.status_code == 200, f"1st rework failed: {resp_rej1.status_code}: {resp_rej1.data}"
    job.refresh_from_db()
    jps.refresh_from_db()
    assert jps.pipeline_step == "annotator" and jps.work_state == "rejected"
    assert get_job_annotator_rework_count(job) == 1
    assert get_job_rejection_note(job) is not None
    print("✓ 1st L1 -> Annotator rework succeeded (HTTP 200, rework_count=1/1)")

    # Annotator cannot re-dismiss promoted issue; fixes & inspects 100% in Round 2
    assert (
        c_annotator.post(
            f"/api/issues/{prelabel_wrong_fp.id}/qc-transition",
            {"transition": "dismiss_prelabel_fp", "detail": "Thử bỏ qua lần 2"},
            format="json",
        ).status_code
        == 403
    )
    c_annotator.post(
        f"/api/jobs/{job.id}/qc-stage-transition", {"action": "start_work"}, format="json"
    )
    assert (
        c_annotator.post(
            f"/api/issues/{prelabel_wrong_fp.id}/qc-transition",
            {
                "transition": "addressed",
                "detail": "Đã thêm track người đi xe đạp",
                "confirm_unchanged_reason": "Đã thêm track người đi xe đạp",
            },
            format="json",
        ).status_code
        == 200
    )
    inspect_100_percent(c_annotator, job, mode="annotator_r2_full")

    # Verify Annotator reached 100% completion on qc_round_status before submitting
    roster_ann_done = c_annotator.get(f"/api/jobs/{job.id}/qc-roster")
    assert roster_ann_done.status_code == 200
    assert roster_ann_done.data["qc_round_status"]["annotator_threshold_met"] is True
    assert roster_ann_done.data["qc_round_status"]["faulty_track_frames_complete"] is True
    print("✓ Annotator Round-2 sampling status reached 100% (annotator_threshold_met=True)")

    resp_sub2 = c_annotator.post(
        f"/api/jobs/{job.id}/qc-stage-transition", {"action": "advance"}, format="json"
    )
    assert resp_sub2.status_code == 200 and resp_sub2.data["pipeline_step"] == "l1_qc"
    print("✓ Annotator re-submitted Round 2 -> l1_qc (HTTP 200)")

    # 2nd Rework (1 >= 1): BLOCKED even while active issues exist, and rejection_note cleared on submit!
    c_l1.post(f"/api/jobs/{job.id}/qc-stage-transition", {"action": "start_work"}, format="json")
    roster_r2 = c_l1.get(f"/api/jobs/{job.id}/qc-roster")
    assert roster_r2.data["rejection_note"] is None
    assert roster_r2.data["rework_count"] == 1 and roster_r2.data["can_request_rework"] is False
    resp_rej2 = c_l1.post(
        f"/api/jobs/{job.id}/qc-stage-transition",
        {"action": "reject", "reason": "Thử trả sửa lại lần 2"},
        format="json",
    )
    assert resp_rej2.status_code == 400, f"2nd rework MUST fail with 400, got {resp_rej2.status_code}"
    resp_rta_l1 = c_l1.post(
        f"/api/jobs/{job.id}/qc-stage-transition",
        {"action": "return_to_annotator", "reason": "Thử return_to_annotator lần 2"},
        format="json",
    )
    assert resp_rta_l1.status_code == 400
    print("✓ 2nd Annotator rework & return_to_annotator strictly blocked at rework_count=1/1 (HTTP 400)")

    # L1 resolves all issues
    req_l1 = SimpleNamespace(user=users["l1_qc"])
    check_user_can_change_issue_resolution(req_l1, prelabel_wrong_fp)
    check_user_can_change_issue_resolution(req_l1, unk_issue)
    for iss_obj, msg in (
        (prelabel_wrong_fp, "Đã kiểm tra track xe đạp"),
        (defect_issue, "Kích thước hộp đạt"),
        (unk_issue, "Đã chốt phân loại"),
    ):
        r_res = c_l1.post(
            f"/api/issues/{iss_obj.id}/qc-transition",
            {"transition": "resolve", "detail": msg},
            format="json",
        )
        assert r_res.status_code == 200

    # Forced 100% L1 QC (Q1) Gate: blocked before 100% Round-2 cuboid & frame inspection!
    resp_l1_blk = c_l1.post(
        f"/api/jobs/{job.id}/qc-stage-transition", {"action": "advance"}, format="json"
    )
    assert resp_l1_blk.status_code == 400, (
        f"Expected 400 before 100% Q1 inspection, got {resp_l1_blk.status_code}"
    )
    print("✓ Forced 100% Q1 gate blocked L1 approval before 100% cuboid/frame audit (HTTP 400)")

    inspect_100_percent(c_l1, job, mode="l1_r2_full")
    assert c_l1.post(
        f"/api/jobs/{job.id}/qc-roster",
        {"annotator_id": users["annotator"].id, "l1_qc_id": users["l1_qc"].id},
        format="json",
    ).status_code == 200

    resp_l1_adv = c_l1.post(
        f"/api/jobs/{job.id}/qc-stage-transition", {"action": "advance"}, format="json"
    )
    assert resp_l1_adv.status_code == 200, f"L1 advance failed: {resp_l1_adv.status_code}: {resp_l1_adv.data}"
    job.refresh_from_db()
    assert resp_l1_adv.data["pipeline_step"] == "l2_qc" and str(job.stage) == "l2_qc"
    print("✓ L1 QC inspected 100% cuboids/frames & approved -> l2_qc (S2 captured)")

    # ==========================================================================
    # TIER 3: L2 QC 100%-COMPLETION REWORK BLOCK & L2 -> L1 ROUND-TRIP
    # ==========================================================================
    log_step("TIER 3: L2 QC rework guards (0 open issues vs open L2 defect) & round-trip")
    c_l2.post(f"/api/jobs/{job.id}/qc-stage-transition", {"action": "start_work"}, format="json")
    inspect_100_percent(c_l2, job, mode="l2_r2_full")

    # At 100% completion & 0 open issues: BOTH return_to_annotator AND reject->l1_qc are blocked!
    resp_l2_rta = c_l2.post(
        f"/api/jobs/{job.id}/qc-stage-transition",
        {"action": "return_to_annotator", "reason": "Thử trả về GN khi đã hết lượt"},
        format="json",
    )
    assert resp_l2_rta.status_code == 400
    resp_l2_rej_clean = c_l2.post(
        f"/api/jobs/{job.id}/qc-stage-transition",
        {"action": "reject", "reason": "Thử trả L1 khi 0 lỗi mở & đã đạt 100%"},
        format="json",
    )
    assert resp_l2_rej_clean.status_code == 400
    print("✓ L2 blocked from both return_to_annotator & reject when 100% complete with 0 open issues (HTTP 400)")

    # L2 flags an open major defect -> reject back to L1 QC is now allowed!
    r_l2_iss = c_l2.post(
        "/api/issues",
        {
            "job": job.id,
            "frame": 0,
            "position": [6.0, -2.0, 0.2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
            "message": "[GEO-GND][major] Hộp lơ lửng khỏi mặt đất",
        },
        format="json",
    )
    assert r_l2_iss.status_code == 201
    l2_iss_id = int(r_l2_iss.data["id"])

    resp_l2_rej = c_l2.post(
        f"/api/jobs/{job.id}/qc-stage-transition",
        {"action": "reject", "reason": "QC L1 tự sửa lỗi chạm đất GEO-GND"},
        format="json",
    )
    assert resp_l2_rej.status_code == 200 and resp_l2_rej.data["pipeline_step"] == "l1_qc"
    print("✓ L2 flagged GEO-GND & returned job -> l1_qc (HTTP 200)")

    # L1 Round-3 QC-Fix + fresh 100% inspection -> re-approve to L2
    c_l1.post(f"/api/jobs/{job.id}/qc-stage-transition", {"action": "start_work"}, format="json")
    assert (
        c_l1.post(
            f"/api/issues/{l2_iss_id}/qc-transition",
            {"transition": "qc_fixed", "detail": "QC L1 đã hạ Z chạm mặt đất"},
            format="json",
        ).status_code
        == 200
    )
    assert (
        c_l1.post(
            f"/api/jobs/{job.id}/qc-stage-transition", {"action": "advance"}, format="json"
        ).status_code
        == 400
    ), "Round-3 L1 advance must require fresh 100% inspection"
    inspect_100_percent(c_l1, job, mode="l1_r3_full")
    resp_l1_re = c_l1.post(
        f"/api/jobs/{job.id}/qc-stage-transition", {"action": "advance"}, format="json"
    )
    assert resp_l1_re.status_code == 200 and resp_l1_re.data["pipeline_step"] == "l2_qc"
    print("✓ L1 QC-fixed L2 defect, completed Round-3 100% audit & re-approved -> l2_qc")

    resp_l2_adv = c_l2.post(
        f"/api/jobs/{job.id}/qc-stage-transition", {"action": "advance"}, format="json"
    )
    assert resp_l2_adv.status_code == 200 and resp_l2_adv.data["pipeline_step"] == "dept_head"
    job.refresh_from_db()
    assert job.stage == StageChoice.ACCEPTANCE and job.assignee == users["dept_head"]
    print("✓ L2 QC approved -> dept_head (stage='acceptance')")

    # ==========================================================================
    # TIER 4: DEPT HEAD DEFECT-FLAGGING RBAC, SIGN-OFF & COMPLETED FREEZE
    # ==========================================================================
    log_step("TIER 4: Dept Head RBAC, final acceptance & completed freeze")
    req_dh = SimpleNamespace(user=users["dept_head"])
    check_user_can_create_issue(req_dh, job, message="[GEO-SIZE][major] Trưởng BP kiểm tra mẫu")
    for out_role in ("l1_qc", "l2_qc"):
        try:
            check_user_can_create_issue(
                SimpleNamespace(user=users[out_role]),
                job,
                message="[GEO-SIZE][major] Out-of-turn",
            )
            raise AssertionError(f"{out_role} should NOT flag issues at dept_head step")
        except PermissionDenied:
            pass
    print("✓ Dept Head allowed to flag defects at dept_head step; L1/L2 blocked out-of-turn")

    assert (
        c_l1.post(
            f"/api/jobs/{job.id}/qc-stage-transition", {"action": "accept_final"}, format="json"
        ).status_code
        == 403
    )
    assert (
        c_l2.post(
            f"/api/jobs/{job.id}/qc-stage-transition", {"action": "accept_final"}, format="json"
        ).status_code
        == 403
    )
    print("✓ Lower tiers (L1 & L2) blocked from accept_final (HTTP 403)")

    resp_final = c_dh.post(
        f"/api/jobs/{job.id}/qc-stage-transition", {"action": "accept_final"}, format="json"
    )
    assert resp_final.status_code == 200, f"accept_final failed: {resp_final.status_code}: {resp_final.data}"
    job.refresh_from_db()
    jps.refresh_from_db()
    assert jps.pipeline_step == "completed" and jps.work_state == "completed"
    assert job.state == StateChoice.COMPLETED
    assert get_job_rejection_note(job) is None
    print("✓ Dept Head accept_final -> pipeline_step='completed', rejection_note=None")

    for r_name, r_cli in (("annotator", c_annotator), ("l1_qc", c_l1), ("l2_qc", c_l2), ("dept_head", c_dh)):
        r_post_done = r_cli.post(
            "/api/issues",
            {
                "job": job.id,
                "frame": 0,
                "position": [3.0, 3.0, 0.2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
                "message": "[GEO-POS][major] After completion",
            },
            format="json",
        )
        assert r_post_done.status_code == 403, f"{r_name} expected 403 on completed job, got {r_post_done.status_code}"
    print("✓ Completed job strictly frozen: all 4 roles blocked from creating issues (HTTP 403)")

    out_resp = c_dh.get(f"/api/jobs/{job.id}/issue-outcomes")
    assert out_resp.status_code == 200
    assert out_resp.data["snapshots"] == ["S0", "S1", "S2", "S3"], f"Got: {out_resp.data['snapshots']}"
    s_meta = out_resp.data["snapshot_meta"]
    assert s_meta["S1"]["trigger"] == "submission"
    assert s_meta["S2"]["trigger"] == "l1_acceptance"
    assert s_meta["S3"]["trigger"] == "dept_head_final_acceptance"
    assert out_resp.data["s2_to_s3"] is not None
    print("✓ GET /issue-outcomes verified full S0 -> S1 -> S2 -> S3 lineage & S2 -> S3 telemetry")

    print("\n" + "=" * 68)
    print("✅ ALL DRF E2E PIPELINE, 100% GATES, REWORK CAP=1 & PRE-QC CHECKS PASSED!")
    print("=" * 68 + "\n")


if __name__ == "__main__":
    target_job_id = int(sys.argv[1]) if len(sys.argv) > 1 else 15
    run_e2e_test(target_job_id)
