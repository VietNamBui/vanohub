"""4-role Playwright E2E checks: RBAC guards, 404 isolation, confirm-qc2, and QC2 pass."""

from __future__ import annotations

from collections.abc import Callable

from playwright.sync_api import Page, expect

from e2e.conftest import LiveStack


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
