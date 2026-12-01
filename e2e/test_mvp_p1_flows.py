"""Playwright E2E tests covering P1 MVP UI flows: Delivery, Members RBAC/Offboard, ConfigPages, Auto-Assign, Unclear filter & JobIssuesPanel."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from playwright.sync_api import Page, expect

from e2e.conftest import BACKEND_DIR, DEMO_PASSWORD, LiveStack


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


def _run_manage_shell(code: str) -> str:
    return subprocess.check_output(
        [sys.executable, str(BACKEND_DIR / "manage.py"), "shell", "-c", code],
        cwd=BACKEND_DIR,
        env={**os.environ, "DJANGO_DEBUG": "True"},
        text=True,
    )


def test_delivery_create_and_reopen_flow(
    live_stack: LiveStack,
    page_with_guard: Page,
    login_as: Callable[[Page, str], None],
) -> None:
    """PM creates a delivery for an approved batch, verifies history, then reopens it via ReopenDeliveryDialog."""
    page = page_with_guard
    pid = live_stack.project_id

    # Prepare an isolated 1-job APPROVED batch ready for delivery
    _run_manage_shell(
        f"""
from jobs.models import Job, JobStatus
from projects.models import Batch, Dataset, Project

project = Project.objects.get(pk={pid})
dataset = Dataset.objects.filter(project=project).first()
assert dataset is not None
batch, _ = Batch.objects.get_or_create(project=project, dataset=dataset, name="B-E2E-Deliver")
Job.objects.filter(batch=batch).delete()
Job.objects.create(
    project=project,
    dataset=dataset,
    batch=batch,
    name="B-E2E-Deliver-001",
    status=JobStatus.APPROVED,
    frame_count=20,
    object_count=15,
)
"""
    )

    login_as(page, "pm_demo")
    page.goto(f"{live_stack.ui_base}/projects/{pid}/delivery", wait_until="networkidle")

    candidate_row = page.locator("tr", has_text="B-E2E-Deliver").first
    expect(candidate_row).to_be_visible(timeout=15_000)
    expect(candidate_row).to_contain_text("Đủ điều kiện")
    candidate_row.get_by_role("button", name="Tạo delivery").click()

    deliver_dialog = page.get_by_role("dialog")
    expect(deliver_dialog).to_contain_text("Bàn giao B-E2E-Deliver")
    deliver_dialog.get_by_label("Người nhận / Khách hàng").fill("Client E2E QA")
    deliver_dialog.get_by_label("Đường dẫn đầu ra / Link bàn giao").fill("s3://vanohub-e2e/b-deliver")
    deliver_dialog.get_by_role("button", name="Bàn giao").click()

    history_table = page.get_by_role("grid", name="Lịch sử bàn giao")
    history_row = history_table.locator("tr", has_text="B-E2E-Deliver").first
    expect(history_row).to_be_visible(timeout=15_000)
    expect(history_row).to_contain_text("Client E2E QA")

    history_row.get_by_role("button", name="Mở lại").click()
    reopen_dialog = page.get_by_role("dialog")
    expect(reopen_dialog).to_contain_text("Mở lại bàn giao B-E2E-Deliver")
    reopen_dialog.get_by_label("Lý do mở lại bàn giao *").fill("Khách hàng yêu cầu bổ sung nhãn frame 10")
    reopen_dialog.get_by_role("button", name="Xác nhận mở lại").click()

    expect(history_row).to_contain_text("Đã mở lại", timeout=15_000)


def test_members_rbac_drawer_and_offboard_flow(
    live_stack: LiveStack,
    page_with_guard: Page,
    login_as: Callable[[Page, str], None],
) -> None:
    """PM inspects PermissionMatrixDrawer and offboards a disposable member with zero active jobs."""
    page = page_with_guard
    pid = live_stack.project_id
    api = f"{live_stack.api_base}/projects/{pid}"
    pm_token = _jwt(live_stack.api_base, "pm_demo")

    created = _api_json(
        "POST",
        f"{api}/members/",
        token=pm_token,
        payload={"full_name": "E2E Temp Offboard", "roles": ["annotator"]},
    )
    temp_username = str(created["username"])

    login_as(page, "pm_demo")
    page.goto(f"{live_stack.ui_base}/projects/{pid}/people/members", wait_until="networkidle")

    # 1. PermissionMatrixDrawer
    page.get_by_role("button", name="Phân quyền (RBAC)").click()
    matrix_drawer = page.get_by_role("dialog")
    expect(matrix_drawer).to_contain_text("Ma trận phân quyền (RBAC)")
    expect(matrix_drawer).to_contain_text("Kế thừa")
    matrix_drawer.get_by_role("button", name="Đóng").click()
    expect(matrix_drawer).to_have_count(0)

    # 2. Open MemberDrawer for disposable member -> OffboardMemberDialog -> Confirm
    member_row = page.locator("tbody tr", has_text=temp_username).first
    expect(member_row).to_be_visible(timeout=15_000)
    member_row.click()

    member_drawer = page.get_by_role("dialog").first
    expect(member_drawer).to_contain_text("E2E Temp Offboard")
    member_drawer.get_by_role("button", name="Nghỉ việc").click()

    offboard_modal = page.get_by_role("dialog").last
    expect(offboard_modal).to_contain_text("Xác nhận nghỉ việc")
    offboard_modal.get_by_role("button", name="Xác nhận nghỉ việc").click()

    expect(page.locator("tbody tr", has_text=temp_username)).to_have_count(0, timeout=15_000)


def test_config_pages_render_and_toggle_issue_gate(
    live_stack: LiveStack,
    page_with_guard: Page,
    login_as: Callable[[Page, str], None],
) -> None:
    """PM traverses all 5 ConfigPages tabs and saves/restores issue_gate_enabled cleanly."""
    page = page_with_guard
    pid = live_stack.project_id
    ui = f"{live_stack.ui_base}/projects/{pid}"

    login_as(page, "pm_demo")
    page.goto(f"{ui}/config/general", wait_until="networkidle")
    expect(page.get_by_text("Thông tin Organization")).to_be_visible()
    expect(page.get_by_text("Cổng chặn CVAT Issue")).to_be_visible()

    gate_toggle = page.get_by_role("switch", name="Bật cổng chặn CVAT Issue")
    initial_checked = gate_toggle.get_attribute("aria-checked") == "true"
    gate_toggle.click()
    page.get_by_role("button", name="Lưu thay đổi").click()
    expect(page.get_by_text("Đã lưu thay đổi")).to_be_visible(timeout=10_000)

    page.reload(wait_until="networkidle")
    expected_after = "false" if initial_checked else "true"
    expect(page.get_by_role("switch", name="Bật cổng chặn CVAT Issue")).to_have_attribute(
        "aria-checked", expected_after
    )

    # Restore original toggle value so subsequent tests keep default state
    page.get_by_role("switch", name="Bật cổng chặn CVAT Issue").click()
    page.get_by_role("button", name="Lưu thay đổi").click()
    expect(page.get_by_text("Đã lưu thay đổi")).to_be_visible(timeout=10_000)

    for subroute, expected_heading in (
        ("config/kpi", "KPI & Ngưỡng"),
        ("config/audit", "Audit"),
        ("config/errors", "Danh mục lỗi"),
        ("config/cvat", "Tích hợp CVAT"),
    ):
        page.goto(f"{ui}/{subroute}", wait_until="networkidle")
        expect(page.get_by_text("Bạn không có quyền xem trang này")).to_have_count(0)
        expect(page.get_by_text(expected_heading).first).to_be_visible(timeout=10_000)


def test_jobs_page_auto_assign_unclear_filter_and_issues_panel(
    live_stack: LiveStack,
    page_with_guard: Page,
    login_as: Callable[[Page, str], None],
) -> None:
    """PM runs Auto-Assign preview/apply, filters by ?status=unclear, and rules an issue in JobIssuesPanel."""
    page = page_with_guard
    pid = live_stack.project_id
    ui = f"{live_stack.ui_base}/projects/{pid}"

    # Seed one UNCLEAR JobIssue on an active demo job for ?status=unclear + JobIssuesPanel UI test
    target_job_name = _run_manage_shell(
        f"""
from accounts.models import User
from jobs.models import Job, JobStatus
from projects.models import Project
from quality.models import JobIssue

project = Project.objects.get(pk={pid})
job = Job.objects.filter(project=project, status=JobStatus.ANNOTATING).first()
assert job is not None
ann = job.annotator or User.objects.get(username="ann1_demo")
JobIssue.objects.update_or_create(
    job=job,
    cvat_issue_id=99001,
    defaults={{
        "project": project,
        "defect_code": "CLS-UNK",
        "primary_category": "",
        "severity": "major",
        "source": JobIssue.Source.CLARIFICATION,
        "is_clarification": True,
        "frame_number": 5,
        "message": "E2E clarification issue for unclear filter",
        "author": ann,
        "author_stage": JobIssue.AuthorStage.ANNOTATOR,
        "authority_status": JobIssue.AuthorityStatus.VALID,
        "status": JobIssue.Status.UNCLEAR,
    }},
)
print(f"JOB_CODE:J-{{job.cvat_job_id or job.id}}")
"""
    )
    job_code = next(
        line.split(":", 1)[1] for line in target_job_name.splitlines() if line.startswith("JOB_CODE:")
    ).strip()

    login_as(page, "pm_demo")

    # 1. Auto-Assign Dialog preview & confirm
    page.goto(f"{ui}/data/jobs", wait_until="networkidle")
    page.get_by_role("button", name="Phân bổ tự động").click()
    auto_modal = page.get_by_role("dialog")
    expect(auto_modal).to_contain_text("Phân bổ tự động")
    auto_modal.get_by_role("button", name="Xem trước").click()
    expect(auto_modal).to_contain_text("Dự kiến phân bổ:", timeout=10_000)
    auto_modal.get_by_role("button", name="Xác nhận phân bổ").click()
    expect(auto_modal).to_have_count(0, timeout=10_000)

    # 2. ?status=unclear URL filter -> open JobDrawer -> JobIssuesPanel -> PM ruling
    page.goto(f"{ui}/data/jobs?status=unclear", wait_until="networkidle")
    unclear_row = page.locator("tbody tr", has_text=job_code).first
    expect(unclear_row).to_be_visible(timeout=15_000)
    unclear_row.click()

    drawer = page.get_by_role("dialog").first
    expect(drawer).to_contain_text("#99001", timeout=15_000)
    issue_card = drawer.locator("li", has_text="#99001").first
    issue_card.get_by_role("button", name="Phán quyết").click()

    rule_dialog = page.get_by_role("dialog").last
    expect(rule_dialog).to_contain_text("Phán quyết PM — Issue #99001")
    rule_dialog.get_by_role("button", name="Quyết định *").click()
    page.get_by_role("option", name="Xác nhận đã xử lý").click()
    rule_dialog.get_by_role("button", name="Lưu phán quyết").click()
    expect(issue_card).to_contain_text("Đã xử lý", timeout=10_000)
