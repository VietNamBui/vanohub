#!/usr/bin/env python3
"""Prepare the Task #14 / Job #15 demo so it starts at the L1 QC step.

Re-seeds the Round-2 baseline (scripts/seed_demo_job15.py), then performs the annotator's
round as `e2e_annotator` through the SAME public API the UI uses — so every server gate still
applies (nothing is written to the DB directly):

  1. Start work
  2. Step required keyframe/boundary checkpoints of every faulty track (what "Check Track Frame" does)
  3. Mark the 4 seeded defects "Fixed (Full Track)"  ([ADDRESSED] comment)
  4. Submit to L1 QC

Result: Job #15 at `l1_qc`, assigned to e2e_l1_qc, with S1 diff data for the QA/QC view.

Usage: python3 scripts/demo_job15_ready_for_l1.py [--url http://localhost:8080] [--seed-only]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from playwright.sync_api import APIRequestContext, sync_playwright

REPO_DIR = Path(__file__).resolve().parents[1]
SEED_SCRIPT = REPO_DIR / "scripts" / "seed_demo_job15.py"
JOB_ID = 15
ANNOTATOR = ("e2e_annotator", "pass1234")
SEEDED_TO_FIX = (1268, 1266, 1267, 1338)


def seed() -> dict[str, Any]:
    with SEED_SCRIPT.open("rb") as fh:
        proc = subprocess.run(
            ["docker", "exec", "-i", "cvat_server", "/opt/venv/bin/python", "-"],
            stdin=fh, check=True, capture_output=True,
        )
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    return json.loads(out[out.find("{"):])


def call(req: APIRequestContext, method: str, path: str, data: Any = None) -> tuple[int, Any]:
    state = req.storage_state()
    csrf = next((c["value"] for c in state["cookies"] if c["name"] == "csrftoken"), "")
    r = req.fetch(
        f"/api/{path}", method=method,
        data=json.dumps(data) if data is not None else None,
        headers={"Content-Type": "application/json", "X-CSRFToken": csrf},
        fail_on_status_code=False,
    )
    try:
        body = r.json()
    except Exception:  # noqa: BLE001
        body = r.text()[:300]
    return r.status, body


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--url", default=os.getenv("CVAT_URL", "http://localhost:8080"))
    ap.add_argument("--seed-only", action="store_true", help="only reset to the annotator-step baseline")
    args = ap.parse_args()

    s = seed()
    print(f"seeded: {s.get('open_issues')} open / {s.get('total_issues')} issues, step=annotator")
    if args.seed_only:
        return 0

    with sync_playwright() as pw:
        req = pw.request.new_context(base_url=args.url)
        st, _ = call(req, "POST", "auth/login", {"username": ANNOTATOR[0], "password": ANNOTATOR[1]})
        if st != 200:
            print(f"annotator login failed: HTTP {st}")
            return 1

        st, body = call(req, "POST", f"jobs/{JOB_ID}/qc-stage-transition", {"action": "start_work"})
        print(f"start_work: HTTP {st}")

        _, sampling = call(req, "GET", f"server/qc-sampling-status?job_id={JOB_ID}")
        n_frames = 0
        for tc in sampling.get("faulty_track_checks") or []:
            for f in tc.get("missing_frames") or []:
                st, _ = call(req, "POST", f"jobs/{JOB_ID}/qc-events", {
                    "event_type": "qc_cuboid_inspect", "frame": f, "focused_track_ids": [tc["track_id"]],
                    "inspection_mode": "faulty_track_frame_step", "dwell_ms": 1500,
                })
                n_frames += int(st < 300)
        print(f"track frames checked: {n_frames}")

        for iid in SEEDED_TO_FIX:
            st, body = call(
                req,
                "POST",
                "comments",
                {
                    "issue": iid,
                    "message": "[ADDRESSED] Đã kiểm tra các mốc keyframe và hiệu chỉnh hình học 3D toàn bộ track",
                },
            )
            print(f"#{iid} Fixed (Full Track): HTTP {st}" + ("" if st < 300 else f" {body}"))
            if st >= 300:
                return 1

        st, body = call(req, "POST", f"jobs/{JOB_ID}/qc-stage-transition", {"action": "submit_for_review"})
        step = body.get("pipeline_step") if isinstance(body, dict) else None
        print(f"submit_for_review: HTTP {st} -> step={step}")
        for w in (body.get("warnings") or []) if isinstance(body, dict) else []:
            print(f"  warning: {w}")
        req.dispose()
        if step != "l1_qc":
            print(f"FAILED: {body}")
            return 1
    print("Job #15 is ready at L1 QC. Log in as e2e_l1_qc / pass1234 and open /tasks/14/jobs/15")
    return 0


if __name__ == "__main__":
    sys.exit(main())
