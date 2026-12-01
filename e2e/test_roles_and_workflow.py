"""4-role Playwright E2E checks: RBAC guards, 404 isolation, confirm-qc2, and QC2 pass."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from playwright.sync_api import Page, expect

from e2e.conftest import DEMO_PASSWORD, LiveStack


def _api_json(
    method: str,
    url: str,
    *,
    token: str | None = None,
    payload: dict[str, Any] | None = None,
) -> Any:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise AssertionError(f"{method} {url} -> HTTP {exc.code}: {body}") from exc


def _jwt(api_base: str, username: str) -> str:
    body = _api_json("POST", f"{api_base}/auth/token/", payload={"username": username, "password": DEMO_PASSWORD})
    return str(body["access"])


def test_pm_confirm_qc2_and_implied_qc2_access(
    live_stack: LiveStack,
    page_with_guard: Page,
    login_as: Callable[[Page, str], None],
) -> None:
    page = page_with_guard
    pid = live_stack.project_id
    login_as(page, "pm_demo")

    page.goto(f"{live_stack.ui_base}/projects/{pid}/data/tasks", wait_until="networkidle")
    b04_row = page.locator("tr", has_text="B04-QC1-Ready")
    expect(b04_row).to_be_visible()
    b04_row.get_by_role("button", name="Xác nhận QC2").click()

    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Xác nhận QC2 cho B04-QC1-Ready")
    dialog.get_by_role("button", name="Xác nhận QC2").click()

    expect(page.get_by_text("Đã xác nhận chuyển B04-QC1-Ready sang QC2")).to_be_visible()
    expect(b04_row).to_contain_text("Chờ QC2: 4")

    # PM retains access to settings and implied QC2 audit work
    page.goto(f"{live_stack.ui_base}/projects/{pid}/config/general", wait_until="networkidle")
    expect(page.get_by_text("Bạn không có quyền xem trang này")).to_have_count(0)
    page.goto(f"{live_stack.ui_base}/projects/{pid}/qc2/audits", wait_until="networkidle")
    expect(page.get_by_role("table")).to_be_visible()


def test_qc2_pass_flow_and_pm_route_guard(
    live_stack: LiveStack,
    page_with_guard: Page,
    login_as: Callable[[Page, str], None],
) -> None:
    page = page_with_guard
    pid = live_stack.project_id
    login_as(page, "qc2_demo")

    page.goto(f"{live_stack.ui_base}/projects/{pid}/qc2/audits", wait_until="networkidle")
    audit_row = page.locator("tbody tr", has_text="B01").first
    expect(audit_row).to_be_visible()
    audit_row.click()

    pass_btn = page.get_by_role("button", name="Đạt mẫu")
    expect(pass_btn).to_be_visible()
    pass_btn.click()
    expect(page.get_by_text("Đã Pass", exact=False)).to_be_visible()

    # QC2 must not imply PM capabilities
    page.goto(f"{live_stack.ui_base}/projects/{pid}/config/general", wait_until="networkidle")
    expect(page.get_by_text("Bạn không có quyền xem trang này")).to_be_visible()


def test_qc1_and_annotator_capability_guards(
    live_stack: LiveStack,
    page_with_guard: Page,
    login_as: Callable[[Page, str], None],
) -> None:
    page = page_with_guard
    pid = live_stack.project_id

    login_as(page, "qc1_demo")
    page.goto(f"{live_stack.ui_base}/projects/{pid}/qc1/queue", wait_until="networkidle")
    expect(page.get_by_text("Bạn không có quyền xem trang này")).to_have_count(0)

    for forbidden in ("qc2/audits", "config/general", "delivery"):
        page.goto(f"{live_stack.ui_base}/projects/{pid}/{forbidden}", wait_until="networkidle")
        expect(page.get_by_text("Bạn không có quyền xem trang này")).to_be_visible()

    # Log out and verify pure Annotator isolation
    page.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
    login_as(page, "ann1_demo")
    page.goto(f"{live_stack.ui_base}/projects/{pid}/anno/dashboard", wait_until="networkidle")
    expect(page.get_by_text("Bạn không có quyền xem trang này")).to_have_count(0)

    for forbidden in ("qc1/queue", "qc2/audits", "config/general"):
        page.goto(f"{live_stack.ui_base}/projects/{pid}/{forbidden}", wait_until="networkidle")
        expect(page.get_by_text("Bạn không có quyền xem trang này")).to_be_visible()


def test_non_member_project_returns_404_isolation(
    live_stack: LiveStack,
    page_with_guard: Page,
    login_as: Callable[[Page, str], None],
) -> None:
    page = page_with_guard
    login_as(page, "ann1_demo")

    with page.expect_response(
        lambda resp: resp.url.rstrip("/") == f"{live_stack.api_base}/projects/999999"
        and resp.request.method == "GET"
    ) as resp_info:
        page.goto(f"{live_stack.ui_base}/projects/999999/dashboard", wait_until="networkidle")

    assert resp_info.value.status == 404
    expect(page.get_by_text("Không tìm thấy organization hoặc bạn không có quyền truy cập")).to_be_visible()


def test_annotator_to_pm_full_lifecycle_fe_be_integration(
    live_stack: LiveStack,
    page_with_guard: Page,
    login_as: Callable[[Page, str], None],
) -> None:
    """Full FE+BE E2E lifecycle on isolated job N01-001: Annotator -> QC1 -> QC2 -> PM."""
    page = page_with_guard
    pid = live_stack.project_id
    api = f"{live_stack.api_base}/projects/{pid}"
    ui = f"{live_stack.ui_base}/projects/{pid}"

    pm_token = _jwt(live_stack.api_base, "pm_demo")
    ann_token = _jwt(live_stack.api_base, "ann1_demo")
    qc1_token = _jwt(live_stack.api_base, "qc1_demo")

    # Locate unassigned demo job N01-001 (untouched by other E2E tests) & member IDs
    members = _api_json("GET", f"{api}/members/", token=pm_token)
    user_id = {m["user"]["username"]: int(m["user"]["id"]) for m in members}
    jobs_res = _api_json("GET", f"{api}/jobs/?page_size=500", token=pm_token)
    target = next(j for j in jobs_res["results"] if j["name"] == "N01-001")
    job_id = int(target["id"])
    job_code = str(target["code"])
    batch_id = int(target["batch"])

    # 1. PM assigns N01-001 to ann1_demo + qc1_demo -> Annotator verifies UI & submits -> Đã nộp
    assigned = _api_json(
        "POST",
        f"{api}/jobs/bulk-assign/",
        token=pm_token,
        payload={"ids": [job_id], "annotator": user_id["ann1_demo"], "qc1_reviewer": user_id["qc1_demo"]},
    )
    assert assigned["updated"] == 1

    login_as(page, "ann1_demo")
    page.goto(f"{ui}/anno/dashboard", wait_until="networkidle")
    expect(page.get_by_text("Bạn không có quyền xem trang này")).to_have_count(0)

    page.goto(f"{ui}/anno/jobs", wait_until="networkidle")
    anno_row = page.locator("tbody tr", has_text=job_code).first
    expect(anno_row).to_be_visible()
    anno_row.click()
    expect(page.get_by_text(f"Job {job_code}")).to_be_visible()
    expect(page.get_by_role("heading", name="Lịch sử")).to_be_visible()

    _api_json("POST", f"{api}/my/jobs/{job_id}/start/", token=ann_token, payload={})
    submitted = _api_json("POST", f"{api}/my/jobs/{job_id}/submit/", token=ann_token, payload={"object_count": 24})
    assert submitted["status"] == "pending_qc1"

    page.goto(f"{ui}/anno/jobs?tab=submitted", wait_until="networkidle")
    expect(page.locator("tbody tr", has_text=job_code).first).to_be_visible()

    # 2. QC1: verify UI (/qc1/dashboard, /qc1/queue, Qc1JobDrawer) -> start & pass -> linear pending_qc2 + AuditSample
    page.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
    login_as(page, "qc1_demo")
    page.goto(f"{ui}/qc1/dashboard", wait_until="networkidle")
    expect(page.get_by_text("Bạn không có quyền xem trang này")).to_have_count(0)

    page.goto(f"{ui}/qc1/queue", wait_until="networkidle")
    qc1_row = page.locator("tbody tr", has_text=job_code).first
    expect(qc1_row).to_be_visible()
    qc1_row.click()
    expect(page.get_by_text(f"Job {job_code}")).to_be_visible()

    _api_json("POST", f"{api}/qc1/jobs/{job_id}/start/", token=qc1_token, payload={})
    passed = _api_json("POST", f"{api}/qc1/jobs/{job_id}/pass/", token=qc1_token, payload={"comment": "E2E QC1 pass"})
    assert passed["status"] == "pending_qc2"

    page.goto(f"{ui}/qc1/queue?tab=done", wait_until="networkidle")
    expect(page.locator("tbody tr", has_text=job_code).first).to_be_visible()

    # 3. QC2: PM assigns auto-created sample to qc2_demo -> QC2 marks frame & clicks "Đạt mẫu" in browser UI
    qc2_user_id = user_id["qc2_demo"]
    samples = _api_json("GET", f"{api}/audit-samples/", token=pm_token)
    sample = next(s for s in samples if s["job"]["id"] == job_id and s["result"] == "pending")
    sample_id = int(sample["id"])
    audit_id = int(sample["audit"])
    _api_json("POST", f"{api}/audit-samples/{sample_id}/assign/", token=pm_token, payload={"auditor": qc2_user_id})

    page.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
    login_as(page, "qc2_demo")
    page.goto(f"{ui}/qc2/dashboard", wait_until="networkidle")
    expect(page.get_by_text("Bạn không có quyền xem trang này")).to_have_count(0)

    page.goto(f"{ui}/qc2/audits/{audit_id}?sample={sample_id}", wait_until="networkidle")
    expect(page.get_by_text(f"Frame mẫu · {job_code}")).to_be_visible()

    # Mark first frame "Đã xem" via FrameDialog in the UI
    first_frame = int(sample["frames"][0])
    page.get_by_role("button", name=re.compile(rf"^#{first_frame}\b")).click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text(f"Frame #{first_frame}")
    dialog.get_by_role("button", name="Đánh dấu đã xem").click()
    expect(page.get_by_text("Đã xem 1/", exact=False)).to_be_visible()

    # Pass sample directly in the UI
    page.get_by_role("button", name="Đạt mẫu").click()
    expect(page.get_by_text(f"Đã Pass {job_code}", exact=False)).to_be_visible()
    expect(page.get_by_text("Đã chấm: Đạt mẫu.")).to_be_visible()

    # 4. PM: verify dashboard, task/job views, deliver approved job, and verify activity log in browser UI
    page.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
    login_as(page, "pm_demo")
    page.goto(f"{ui}/dashboard", wait_until="networkidle")
    expect(page.get_by_text("Bạn không có quyền xem trang này")).to_have_count(0)

    page.goto(f"{ui}/data/jobs?task={batch_id}", wait_until="networkidle")
    expect(page.locator("tbody tr", has_text=job_code).first).to_be_visible()

    delivered = _api_json("POST", f"{api}/jobs/deliver/", token=pm_token, payload={"ids": [job_id]})
    assert delivered["delivered"] == 1

    page.goto(f"{ui}/activity", wait_until="networkidle")
    expect(page.get_by_text("Bạn không có quyền xem trang này")).to_have_count(0)
    expect(page.get_by_text("N01-001").first).to_be_visible()
    expect(page.get_by_text("sub_action: job.deliver", exact=False).first).to_be_visible()
