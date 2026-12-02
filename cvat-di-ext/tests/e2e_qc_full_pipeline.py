#!/usr/bin/env python3
"""Full-pipeline Playwright E2E for Task #14 / Job #15 against the CURRENT simplified QC UI.

Drives the real 3D UI as each rostered role (separate browser contexts) and cross-checks every
UI capability against the backend so neither can leak:

  Annotator  -> Start, mark seeded defects Fixed, step faulty-track frames, Submit to L1 QC
  L1 QC      -> open/expand issues, QA/QC rework diff (S1->Now) on cards, Flag Defect modal and
                right-click menu with READ-ONLY definition severity, edit the annotator's job
                (label change in UI + geometry via API), QC-Fix / Verify & Accept / adjudicate
                issues, Closed filter + reopen, Approve L1 -> L2
  L2 QC      -> sees S2 snapshot + Outcomes & Lineage, opens issues, flags a defect,
                Return L1 (round trip) then L1 re-approves, L2 Approve -> Dept Head
  Dept Head  -> Sign Off -> completed; everything frozen afterwards
  Backend    -> RBAC/step matrix: out-of-turn create/resolve/edit/annotation writes are 403,
                client-supplied severity is ignored (definition wins), admin rostered as L1
                resolves to L1 (regression: "QC can't open issues").

Job #15 is re-seeded (scripts/seed_demo_job15.py) before and after the run.

Usage: python3 tests/e2e_qc_full_pipeline.py [--headed] [--url http://localhost:8080]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from playwright.sync_api import APIResponse, Browser, BrowserContext, Page, sync_playwright

REPO_DIR = Path(__file__).resolve().parents[1]
SEED_SCRIPT = REPO_DIR / "scripts" / "seed_demo_job15.py"
CVAT_BASE_DIR = REPO_DIR.parent / "cvat-base"
TASK_ID = 14
JOB_ID = 15
USERS = {
    "annotator": ("e2e_annotator", "pass1234"),
    "l1_qc": ("e2e_l1_qc", "pass1234"),
    "l2_qc": ("e2e_l2_qc", "pass1234"),
    "dept_head": ("e2e_dept_head", "pass1234"),
}
ADMIN_USER = (os.getenv("CVAT_ADMIN_USER", "lechibang"), os.getenv("CVAT_ADMIN_PASSWORD", "1212"))

# Seeded open defects the annotator must fix in Round 2.
SEEDED_TO_FIX = (1268, 1266, 1267, 1338)
# Raw lifecycle / storage markers must never be rendered to users.
RAW_MARKERS = ("[PARAMS:", "[ADDRESSED]", "[RESOLVED]", "[REOPENED]", "[DISPUTE]", "[REF:", "[FRAMES:")
SEV_RE = re.compile(r"^\[(?P<code>[A-Z0-9-]+)\]\[(?P<sev>minor|major|critical)\]")
VI_SEV = {"minor": "nhẹ", "major": "nặng", "critical": "nghiêm trọng"}


# --------------------------------------------------------------------------------------------
# Infrastructure
# --------------------------------------------------------------------------------------------
class StopEarly(Exception):
    """Raised at a phase boundary when --until says to stop there (not a failure)."""


class Results:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.t0 = time.time()

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        elapsed = round(time.time() - self.t0)
        self.items.append({"name": name, "ok": bool(ok), "detail": detail, "t": elapsed})
        print(f"[{'PASS' if ok else 'FAIL'}] {elapsed:>4}s {name}" + (f" :: {detail}" if detail else ""), flush=True)
        return bool(ok)

    def require(self, name: str, ok: bool, detail: str = "") -> None:
        if not self.check(name, ok, detail):
            raise RuntimeError(f"Blocking step failed: {name}: {detail}")

    @property
    def failed(self) -> list[dict[str, Any]]:
        return [r for r in self.items if not r["ok"]]


def run_seed() -> dict[str, Any]:
    with SEED_SCRIPT.open("rb") as fh:
        proc = subprocess.run(
            ["docker", "exec", "-i", "cvat_server", "/opt/venv/bin/python", "-"],
            stdin=fh, check=True, capture_output=True,
        )
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    return json.loads(out[out.find("{"):])


def django_shell(code: str) -> str:
    proc = subprocess.run(
        ["docker", "exec", "cvat_server", "python3", "/opt/cvat/manage.py", "shell", "-c", code],
        check=True, capture_output=True, text=True,
    )
    return proc.stdout


def login(browser: Browser, url: str, user: str, pwd: str) -> BrowserContext:
    ctx = browser.new_context(viewport={"width": 1600, "height": 1000})
    r = ctx.request.post(
        f"{url}/api/auth/login",
        data=json.dumps({"username": user, "password": pwd}),
        headers={"Content-Type": "application/json"},
    )
    if not r.ok:
        raise RuntimeError(f"login {user} failed: HTTP {r.status}")
    return ctx


def api(ctx: BrowserContext, url: str, method: str, path: str, data: Any = None) -> APIResponse:
    csrf = next((str(c.get("value") or "") for c in ctx.cookies() if c.get("name") == "csrftoken"), "")
    return ctx.request.fetch(
        f"{url}/api/{path}",
        method=method,
        data=json.dumps(data) if data is not None else None,
        headers={"Content-Type": "application/json", "X-CSRFToken": csrf},
        fail_on_status_code=False,
    )


def jget(resp: APIResponse) -> Any:
    try:
        return resp.json()
    except Exception:
        return {"_text": resp.text()[:300]}


def first_comment(ctx: BrowserContext, url: str, issue_id: int) -> str:
    data = jget(api(ctx, url, "GET", f"comments?issue_id={issue_id}&sort=id"))
    rows = data.get("results", []) if isinstance(data, dict) else []
    rows.sort(key=lambda c: c.get("id", 0))
    return str(rows[0]["message"]) if rows else ""


def open_job(page: Page, url: str, issue_id: int | None = None) -> None:
    suffix = f"?issueId={issue_id}" if issue_id else ""
    page.goto(f"{url}/tasks/{TASK_ID}/jobs/{JOB_ID}{suffix}")
    page.locator("canvas[data-frame-number]").first.wait_for(timeout=120_000)
    page.locator(".cvat-qc-console-header").first.wait_for(timeout=30_000)
    page.wait_for_timeout(1500)


def issues_tab(page: Page) -> None:
    page.locator(".cvat-objects-sidebar-tabs [data-node-key='issues']").first.click()
    page.wait_for_timeout(500)


def card(page: Page, issue_id: int):
    return page.locator(f"#cvat-objects-sidebar-issue-item-{issue_id}")


def expand_card(page: Page, issue_id: int) -> bool:
    c = card(page, issue_id)
    if c.count() == 0:
        return False
    c.scroll_into_view_if_needed()
    if c.locator(".cvat-qc-issue-expanded").count() == 0:
        c.locator(".cvat-qc-row-summary").first.click()
        page.wait_for_timeout(500)
    return c.locator(".cvat-qc-issue-expanded").count() == 1


def click_card_action(page: Page, issue_id: int, label: str, url_part: str | None = None) -> APIResponse | None:
    expand_card(page, issue_id)
    btn = card(page, issue_id).locator("button", has_text=label).first
    if btn.count() == 0:
        return None
    if url_part is None:
        btn.click()
        page.wait_for_timeout(800)
        return None
    with page.expect_response(lambda r: url_part in r.url and r.request.method in ("POST", "PATCH", "PUT"), timeout=20_000) as resp:
        btn.click()
    page.wait_for_timeout(700)
    return resp.value


def card_menu_action(page: Page, issue_id: int, label: str, url_part: str = "/api/") -> APIResponse | None:
    """Secondary card actions (Reopen / Edit / Delete / Escalate) live in the card's ⋯ menu."""
    expand_card(page, issue_id)
    more = card(page, issue_id).locator("button:has(.anticon-more)")
    if more.count() == 0:
        return None
    more.first.click()
    item = page.locator(".ant-dropdown:visible .ant-dropdown-menu-item", has_text=label)
    try:
        item.first.wait_for(timeout=3_000)
    except Exception:  # noqa: BLE001
        page.keyboard.press("Escape")
        return None
    with page.expect_response(
        lambda r: url_part in r.url and r.request.method in ("POST", "PATCH", "PUT", "DELETE")
        and "/api/events" not in r.url and "/qc-events" not in r.url,
        timeout=20_000,
    ) as resp:
        item.first.click()
    page.wait_for_timeout(700)
    return resp.value


def ghost_box_names(page: Page) -> list[str]:
    """Names of QA/QC 'prior pose' ghost wireframes in the 3D scene (scene-graph read, no pixels)."""
    return page.evaluate(
        """() => {
            const root = document.getElementById('root');
            const key = root && Object.keys(root).find((k) => k.startsWith('__reactContainer$'));
            if (!key) return [];
            const queue = [root[key]]; const seen = new Set(); let store = null;
            while (queue.length && !store) {
                const n = queue.shift();
                if (!n || seen.has(n)) continue; seen.add(n);
                if (n.memoizedProps && n.memoizedProps.store && n.memoizedProps.store.getState) { store = n.memoizedProps.store; break; }
                if (n.child) queue.push(n.child); if (n.sibling) queue.push(n.sibling);
            }
            const canvas = store && store.getState().annotation.canvas.instance;
            const scene = canvas && canvas.view && canvas.view.views && canvas.view.views.perspective && canvas.view.views.perspective.scene;
            const g = scene && scene.getObjectByName('issueGhostBoxes');
            return g ? (g.children || []).map((c) => c.name) : [];
        }"""
    )


def select_issue_and_wait_ghost(page: Page, issue_id: int, timeout_ms: int = 8_000) -> list[str]:
    """Select an issue card (single header click selects it) and poll the 3D scene for its ghost box."""
    c = card(page, issue_id)
    c.scroll_into_view_if_needed()
    # Opening (expanding) a card selects its issue; collapse first if it is already open.
    if c.locator(".cvat-qc-issue-expanded").count() > 0:
        c.locator(".cvat-qc-row-summary").first.click()
        page.wait_for_timeout(300)
    c.locator(".cvat-qc-row-summary").first.click()
    deadline = time.time() + timeout_ms / 1000
    names: list[str] = []
    while time.time() < deadline:
        names = ghost_box_names(page)
        if any(str(issue_id) in n for n in names):
            break
        page.wait_for_timeout(300)
    expand_card(page, issue_id)
    return names


DPOS_RE = re.compile(r"(?P<label>[^\n:]+):\s*Δpos\s*(?P<dpos>[0-9.]+)m")


def diff_lines(page: Page, issue_id: int) -> dict[str, float]:
    """{label: Δpos metres} for every QA/QC diff pill on an issue card."""
    out: dict[str, float] = {}
    for txt in card(page, issue_id).locator(".cvat-qc-rework-diff-pill").all_inner_texts():
        m = DPOS_RE.search(txt)
        if m:
            out[m.group("label").strip()] = float(m.group("dpos"))
        elif ": no change" in txt or ": không đổi" in txt or ": không thay đổi" in txt:
            out[txt.split(":")[0].strip()] = 0.0
    return out


def quick_filter(page: Page, label: str) -> None:
    page.locator(".cvat-qc-filter-pill", has_text=label).first.click()
    page.wait_for_timeout(500)


def press_start_if_needed(page: Page) -> None:
    start = page.locator(".cvat-qc-console-header button", has_text="Bắt đầu")
    if start.count() > 0 and start.first.is_enabled():
        with page.expect_response(lambda r: "qc-stage-transition" in r.url, timeout=20_000):
            start.first.click()
        page.wait_for_timeout(1500)


def sidebar_text(page: Page) -> str:
    return page.locator(".cvat-objects-sidebar").first.inner_text()


def raw_leaks(text: str) -> list[str]:
    return [m for m in RAW_MARKERS if m in text]


def transition(page: Page, button: Callable[[], Any], confirm_labels: tuple[str, ...] = ()) -> dict[str, Any]:
    with page.expect_response(
        lambda r: f"/api/jobs/{JOB_ID}/qc-stage-transition" in r.url and r.request.method == "POST",
        timeout=30_000,
    ) as resp:
        button()
        page.wait_for_timeout(700)
        for lbl in confirm_labels:
            b = page.locator(".ant-modal-confirm-btns button, .ant-modal-footer button", has_text=lbl)
            if b.count() > 0 and b.first.is_visible():
                b.first.click()
                break
    data = jget(resp.value)
    data["_status"] = resp.value.status
    return data


def taxonomy_severity(ctx: BrowserContext, url: str) -> dict[str, str]:
    data = jget(api(ctx, url, "GET", f"server/issue-taxonomy?job_id={JOB_ID}"))
    return {c["code"]: c["severity"] for c in data.get("codes", [])}


def caps(ctx: BrowserContext, url: str) -> dict[str, Any]:
    return jget(api(ctx, url, "GET", f"server/issue-taxonomy?job_id={JOB_ID}"))


def step_of(ctx: BrowserContext, url: str) -> str:
    return str(jget(api(ctx, url, "GET", f"jobs/{JOB_ID}/qc-roster")).get("pipeline_step"))


def try_create_issue(ctx: BrowserContext, url: str, message: str, frame: int = 0) -> APIResponse:
    return api(ctx, url, "POST", "issues", {
        "job": JOB_ID, "frame": frame,
        "position": [12.0, -3.0, 0.2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
        "message": message,
    })


def bound_track_id(issue: dict[str, Any]) -> int | None:
    pos = issue.get("position") or []
    # 3D issue positions carry (track_id + 1) at slot 10 (see issue_domain.decode_3d_binding)
    if len(pos) >= 11 and float(pos[10]) > 0:
        return int(pos[10]) - 1
    return issue.get("bound_track_id")


# --------------------------------------------------------------------------------------------
# Main scenario
# --------------------------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--url", default=os.getenv("CVAT_URL", "http://localhost:8080"))
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--keep", action="store_true", help="do not re-seed Job #15 at the end")
    ap.add_argument("--until", choices=("l1", "l2", "full"), default="full",
                    help="stop early: l1 = after L1 approval, l2 = after L2's first diff/ghost checks")
    ap.add_argument("--from-l1", action="store_true",
                    help="demo rehearsal: prepare the annotator round with scripts/demo_job15_ready_for_l1.py, start at L1")
    ap.add_argument("--out", default=str(REPO_DIR / "tests" / "output" / f"qc_full_{time.strftime('%Y%m%d_%H%M%S')}"))
    args = ap.parse_args()
    url = args.url
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    R = Results()

    crashes: list[str] = []

    def shot(page: Page, name: str) -> None:
        page.screenshot(path=str(out / f"{name}.png"))
        if page.locator("text=Oops, something went wrong").count() > 0:
            crashes.append(f"{name}: {page.locator('.ant-collapse-content, pre, code').first.inner_text()[:160] if page.locator('.ant-collapse-content, pre, code').count() else 'crash page'}")

    seed = run_seed()
    R.require("Seed Job #15 Round-2 baseline", seed.get("job_id") == JOB_ID, json.dumps(seed)[:160])

    errors: dict[str, list[str]] = {k: [] for k in USERS}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=not args.headed)
        ctx: dict[str, BrowserContext] = {}
        try:
            ctx = {role: login(browser, url, *USERS[role]) for role in USERS}
            tax = taxonomy_severity(ctx["l1_qc"], url)
            R.require("Taxonomy severities loaded", len(tax) > 10, f"{len(tax)} codes")

            if args.from_l1:
                prep = subprocess.run([sys.executable, str(REPO_DIR / "scripts" / "demo_job15_ready_for_l1.py"), "--url", url],
                                      capture_output=True, text=True)
                R.require("Demo prep script brings Job #15 to L1 QC via the public API",
                          prep.returncode == 0 and step_of(ctx["l1_qc"], url) == "l1_qc", prep.stdout[-200:])
            else:
                # ---------------------------------------------------------------- 0. backend matrix @ annotator
                R.check("Job starts at annotator step", step_of(ctx["l1_qc"], url) == "annotator")
                r = try_create_issue(ctx["annotator"], url, "[EXI-MISS] missing car")
                R.check("API: annotator cannot flag a QC defect (EXI-MISS) -> 403", r.status == 403, f"HTTP {r.status}")
                r = api(ctx["l1_qc"], url, "POST", f"jobs/{JOB_ID}/qc-stage-transition", {"action": "advance"})
                R.check("API: L1 cannot approve while job is at annotator step", r.status in (400, 403), f"HTTP {r.status}")
                r = api(ctx["annotator"], url, "POST", f"jobs/{JOB_ID}/qc-stage-transition", {"action": "submit_for_review"})
                R.check("API: annotator submit blocked server-side while defects are open", r.status == 400, f"HTTP {r.status}")
                c_l1 = caps(ctx["l1_qc"], url)
                c_l2 = caps(ctx["l2_qc"], url)
                R.check("Capabilities: L1/L2 resolved to their rostered roles",
                        c_l1.get("user_role") == "l1_qc" and c_l2.get("user_role") == "l2_qc",
                        f"l1={c_l1.get('user_role')} l2={c_l2.get('user_role')}")

                # ---------------------------------------------------------------- 1. annotator UI
                ap_ = ctx["annotator"].new_page()
                ap_.on("pageerror", lambda e: errors["annotator"].append(str(e)))
                open_job(ap_, url, SEEDED_TO_FIX[0])
                issues_tab(ap_)
                rej_banner0 = ap_.locator(".cvat-qc-rejection-banner")
                rej_txt0 = rej_banner0.first.inner_text() if rej_banner0.count() else ""
                R.check("Annotator (<100%): Rework banner ('Yêu cầu sửa lại') & rejected stepper shown while defects open",
                        rej_banner0.count() == 1
                        and "Yêu cầu sửa lại" in rej_txt0
                        and "QC L1: Sửa 3 lỗi hình học" in rej_txt0
                        and ap_.locator(".cvat-qc-stepper-step.rejected").count() == 1,
                        rej_txt0[:140])
                press_start_if_needed(ap_)
                ann_text = sidebar_text(ap_)
                R.check("Annotator: no QC-only controls (+ Flag Defect, More menu, Approve, Return, Closed filter)",
                        ap_.locator(".cvat-qc-create-defect-btn").count() == 0
                        and ap_.locator(".cvat-qc-header-more-btn").count() == 0
                        and ap_.locator(".cvat-qc-reviewer-panel").count() == 0
                        and "Duyệt QC1" not in ann_text,
                        "")
                R.check("Annotator: no raw storage markers or taxonomy sub-codes rendered",
                        not raw_leaks(ann_text) and ap_.locator(".cvat-issue-code-mono-pill").count() == 0,
                        str(raw_leaks(ann_text)))
                ap_.locator("canvas[data-frame-number]").first.click(button="right", position={"x": 200, "y": 200})
                ap_.wait_for_timeout(500)
                menu = ap_.locator(".cvat-qc-simple-context-menu")
                R.check("Annotator: right-click shows no severity control",
                        menu.count() == 0 or (
                            menu.locator(".cvat-qc-severity-readonly, .cvat-qc-simple-chip", has_text="nghiêm trọng").count() == 0
                            and menu.locator(".cvat-qc-severity-readonly, .cvat-qc-simple-chip", has_text="critical").count() == 0
                        ))
                if menu.count():
                    ap_.keyboard.press("Escape")

                fixed_ok = []
                for iid in SEEDED_TO_FIX:
                    resp = click_card_action(ap_, iid, "Đã sửa", "/api/")
                    fixed_ok.append(bool(resp and resp.ok))
                R.check("Annotator: marks 4 seeded defects Fixed ('Đã sửa') via card buttons", all(fixed_ok), str(fixed_ok))
                expand_card(ap_, 1267)
                R.check("Annotator: never sees QA/QC diff pills, severity pills, or 3D ghost boxes",
                        ap_.locator(".cvat-qc-rework-diff-pill").count() == 0
                        and ap_.locator(".cvat-issue-severity-pill").count() == 0
                        and not ghost_box_names(ap_),
                        f"pills={ap_.locator('.cvat-qc-rework-diff-pill').count()} ghosts={ghost_box_names(ap_)}")
                sub0 = ap_.locator(".cvat-qc-annotator-panel button", has_text="Gửi QC Lv1").first
                chk_btn = ap_.locator("button", has_text="Duyệt frame track")
                chk_txt = chk_btn.first.inner_text() if chk_btn.count() else ""
                chk_m = re.search(r"\((\d+)\)", chk_txt)
                chk_n = int(chk_m.group(1)) if chk_m else 9999
                R.check("Annotator (Demo Fix #1): Submit stays locked until keyframe-scoped faulty-track checks complete (1 <= chk_n <= 10)",
                        sub0.count() == 1 and not sub0.is_enabled()
                        and chk_btn.count() == 1 and 1 <= chk_n <= 10,
                        chk_txt)
                shot(ap_, "00_annotator_fixed_track_check_pending")

                # Faulty-track frame checks: 3 via the UI button, the rest via the same qc-events API
                ui_steps = 0
                for _ in range(3):
                    b = ap_.locator("button", has_text="Duyệt frame track")
                    if b.count() == 0:
                        break
                    with ap_.expect_response(lambda r: "/qc-events" in r.url, timeout=20_000):
                        b.first.click()
                    ui_steps += 1
                    ap_.wait_for_timeout(600)
                R.check("Annotator: 'Duyệt frame track' steps through faulty-track frames", ui_steps >= 1, f"{ui_steps} UI steps")
                sampling = jget(api(ctx["annotator"], url, "GET", f"server/qc-sampling-status?job_id={JOB_ID}"))
                for tc in sampling.get("faulty_track_checks") or []:
                    for f in tc.get("missing_frames") or []:
                        api(ctx["annotator"], url, "POST", f"jobs/{JOB_ID}/qc-events", {
                            "event_type": "qc_cuboid_inspect", "frame": f, "focused_track_ids": [tc["track_id"]],
                            "inspection_mode": "faulty_track_frame_step", "dwell_ms": 1500,
                        })
                open_job(ap_, url)
                issues_tab(ap_)
                submit = ap_.locator(".cvat-qc-annotator-panel button", has_text="Gửi QC Lv1").first
                R.check("Annotator: Submit to QC Lv1 ('Gửi QC Lv1') unlocked after fixes + track checks", submit.count() == 1 and submit.is_enabled())
                R.check("Annotator (100%): Rework banner ('Yêu cầu sửa lại') & rejected stepper hidden once completion hits 100%",
                        ap_.locator(".cvat-qc-rejection-banner").count() == 0
                        and ap_.locator(".cvat-qc-stepper-step.rejected").count() == 0)
                shot(ap_, "01_annotator_ready_to_submit")
                res = transition(ap_, submit.click, ())
                R.require("Annotator submits -> l1_qc", res.get("pipeline_step") == "l1_qc", f"HTTP {res['_status']} {str(res)[:200]}")
                ap_.close()

            # ---------------------------------------------------------------- 2. backend matrix @ l1_qc
            preqc_demo = api(ctx["l1_qc"], url, "POST", f"jobs/{JOB_ID}/preqc-ingest", {
                "runner": "demo", "capture_s0": False, "auto_file_issues": False,
            })
            preqc_data = jget(preqc_demo) if preqc_demo.ok else {}
            R.check("API: Pre-QC switch-case demo runner returns ErrorTaxonomy preliminary_eval",
                    preqc_demo.ok and preqc_data.get("runner") == "demo"
                    and isinstance((preqc_data.get("preliminary_eval") or {}).get("by_code"), dict),
                    f"HTTP {preqc_demo.status} {str(preqc_data)[:200]}")
            preqc_ext = api(ctx["l1_qc"], url, "POST", f"jobs/{JOB_ID}/preqc-ingest", {
                "runner": "external_findings",
                "capture_s0": False,
                "auto_file_issues": False,
                "external_findings": [
                    {"finding_type": "FLOATING_OBJECT", "frame": 0, "track_id": 259, "message": "e2e external finding"}
                ],
            })
            preqc_ext_eval = (jget(preqc_ext).get("preliminary_eval") or {}) if preqc_ext.ok else {}
            R.check("API: Pre-QC switch-case external_findings maps FLOATING_OBJECT -> GEO-GND (symbol Z)",
                    preqc_ext.ok
                    and (preqc_ext_eval.get("by_code") or {}).get("GEO-GND") == 1
                    and (preqc_ext_eval.get("matrix_symbols") or {}).get("Z") == 1,
                    f"HTTP {preqc_ext.status} {str(preqc_ext_eval)[:200]}")
            thresh_meta = jget(api(ctx["l1_qc"], url, "GET", f"jobs/{JOB_ID}/defect-matrix/thresholds"))
            R.check("API: Thresholds report l1_configurable=False (Annotator & Q1 locked 100%, L2/DH configurable)",
                    thresh_meta.get("l1_configurable") is False,
                    str(thresh_meta.get("l1_configurable")))
            r = try_create_issue(ctx["annotator"], url, "[CLS-UNK] unknown thing")
            R.check("API: annotator cannot open issues once job left annotator step", r.status == 403, f"HTTP {r.status}")
            anns = jget(api(ctx["annotator"], url, "GET", f"jobs/{JOB_ID}/annotations"))
            r = api(ctx["annotator"], url, "PATCH", f"jobs/{JOB_ID}/annotations?action=update", {
                "version": anns.get("version", 0), "tags": [], "shapes": [], "tracks": anns.get("tracks", [])[:1],
            })
            R.check("API: annotator cannot write annotations at l1_qc step", r.status == 403, f"HTTP {r.status}")
            r = try_create_issue(ctx["l1_qc"], url, "[GEO-YAW][critical] client tries to escalate severity")
            sev_ok = False
            if r.status == 201:
                iid = int(jget(r)["id"])
                msg = first_comment(ctx["l1_qc"], url, iid)
                m = SEV_RE.match(msg)
                sev_ok = bool(m and m.group("sev") == tax.get("GEO-YAW"))
                api(ctx["l1_qc"], url, "DELETE", f"issues/{iid}")
            R.check("API: client-supplied [critical] ignored -> severity from definition (GEO-YAW)", sev_ok,
                    f"HTTP {r.status}, expected {tax.get('GEO-YAW')}")
            r = api(ctx["l1_qc"], url, "POST", f"jobs/{JOB_ID}/issues/bulk-create", {"issues": [{
                "code": "GEO-TILT", "severity": "critical", "frame": 0, "message": "bulk sev probe",
                "position": [11.0, -2.0, 0.2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
            }]})
            if r.status in (200, 201):
                ids = jget(r).get("issue_ids") or []
                if ids:
                    m = SEV_RE.match(first_comment(ctx["l1_qc"], url, int(ids[0])))
                    R.check("API bulk: client severity ignored -> definition severity (GEO-TILT)",
                            bool(m and m.group("sev") == tax.get("GEO-TILT")), m.group(0) if m else "no prefix")
                    for i in ids:
                        api(ctx["l1_qc"], url, "DELETE", f"issues/{i}")

            # ---------------------------------------------------------------- 3. L1 QC UI
            l1 = ctx["l1_qc"].new_page()
            l1.on("pageerror", lambda e: errors["l1_qc"].append(str(e)))
            open_job(l1, url)
            issues_tab(l1)
            press_start_if_needed(l1)
            l1_text = sidebar_text(l1)
            R.check("L1: role header shows QC Lv1, reviewer panel + Flag Defect enabled",
                    "QC Lv1" in l1.locator(".cvat-qc-console-header").inner_text()
                    and l1.locator(".cvat-qc-reviewer-panel").count() == 1
                    and l1.locator(".cvat-qc-create-defect-btn").first.is_enabled())
            R.check("L1 (start of R2, open issues exist): 'Trả lại' already hidden because rework_count == max_rework_count (1)",
                    l1.locator(".cvat-qc-reviewer-panel button", has_text="Trả lại").count() == 0)
            R.check("L1: no raw storage markers / root-cause option dump in sidebar",
                    not raw_leaks(l1_text) and "Root causes:" not in l1_text, str(raw_leaks(l1_text)))

            # Open (expand) issues + QA/QC rework diff on cards
            opened = [iid for iid in (1263, 1265, 1268) if expand_card(l1, iid)]
            R.check("L1: can open (expand) issue cards", len(opened) == 3, f"opened={opened}")
            c1265 = card(l1, 1265).inner_text()
            l1_ghosts = select_issue_and_wait_ghost(l1, 1265)
            l1_diffs = diff_lines(l1, 1265)
            R.check("L1 diff: 'Đã sửa so với lần nộp 1' on reworked #1265, no L1/L2-only lines",
                    "Đã sửa so với lần nộp 1" in l1_diffs
                    and not any(k in l1_diffs for k in ("Chỉnh sửa của QC Lv1", "Sau khi QC Lv1 duyệt")), str(l1_diffs))
            R.check("L1 diff: selecting the issue draws the annotator's prior pose as a 3D ghost box",
                    any("1265" in n for n in l1_ghosts), str(l1_ghosts))
            R.check("Layout: pipeline stepper shown once (toolbar), not duplicated in the sidebar",
                    l1.locator(".cvat-objects-sidebar .cvat-qc-stepper").count() == 0
                    and l1.locator(".cvat-qc-stepper").count() >= 1)
            R.check("L1: QA/QC diff pill (S1 Δpos/Δyaw/Δdim) + Micro-edit badge on reworked #1265",
                    "Δpos" in c1265 and card(l1, 1265).locator(".cvat-qc-micro-edit-badge").count() == 1, c1265[:160])
            sel_1263 = card(l1, 1263).locator(".ant-select").all_inner_texts()
            R.check("L1: issue card has no editable severity selector",
                    card(l1, 1263).locator(".ant-select").count() == 0
                    or not any("Nặng" in t or "Major" in t for t in sel_1263))
            shot(l1, "02_l1_issue_open_diff")

            # Flag Defect modal: severity is read-only and equals definition
            l1.locator(".cvat-qc-create-defect-btn").first.click()
            modal = l1.locator(".cvat-qc-create-defect-modal .ant-modal-content").first
            modal.wait_for(timeout=15_000)
            modal.locator(".cvat-qc-modal-subdefect-item", has_text="Lệch góc hướng").first.click()
            l1.wait_for_timeout(150)
            for _ in range(15):
                prec_box = modal.locator(".cvat-qc-precedent-suggest-box")
                ptxt = prec_box.inner_text() if prec_box.count() else ""
                if "đang tìm" not in ptxt.lower() and "PREC-0001" in ptxt:
                    break
                l1.wait_for_timeout(200)
            prec_txt = modal.locator(".cvat-qc-precedent-suggest-box").inner_text()
            R.check("L1 modal (Demo Fix #5): Auto-Matched Precedents surfaces seeded Task #14 precedent on GEO-YAW",
                    "PREC-" in prec_txt and "Tiền lệ khớp tự động (0)" not in prec_txt,
                    prec_txt.splitlines()[0] if prec_txt else "missing")
            ro = modal.locator(".cvat-qc-modal-severity-readonly")
            expected_yaw_sev = VI_SEV.get(tax.get("GEO-YAW", ""), tax.get("GEO-YAW", ""))
            R.check("L1 modal: severity is read-only and taken from definition (GEO-YAW)",
                    ro.count() == 1 and ro.inner_text().strip().lower() == expected_yaw_sev
                    and modal.locator(".ant-select", has_text="Nặng").count() == 0
                    and modal.locator(".ant-select", has_text="Major").count() == 0,
                    ro.inner_text() if ro.count() else "missing")
            modal.locator("textarea").last.fill("e2e yaw check")
            with l1.expect_response(lambda r: r.url.split("?")[0].endswith("/api/issues") and r.request.method == "POST") as cr:
                sub_btn = modal.locator(".ant-modal-footer button.ant-btn-primary")
                if sub_btn.count():
                    sub_btn.first.click()
                else:
                    modal.locator(".ant-modal-footer button").last.click()
            modal_issue = jget(cr.value)
            mi_id = int(modal_issue.get("id", 0))
            m = SEV_RE.match(first_comment(ctx["l1_qc"], url, mi_id)) if mi_id else None
            R.check("L1 modal: '+ Báo lỗi' opens a new issue (POST /api/issues 201) with definition severity",
                    cr.value.status == 201 and bool(m and m.group("sev") == tax.get("GEO-YAW")),
                    f"#{mi_id} {m.group(0) if m else ''}")
            shot(l1, "03_l1_flag_defect_created")

            # Right-click point menu: read-only severity, opens issue
            l1.locator("canvas[data-frame-number]").first.click(button="right", position={"x": 300, "y": 300})
            menu = l1.locator(".cvat-qc-simple-context-menu")
            menu.wait_for(timeout=15_000)
            R.check("L1 right-click: no minor/major/critical picker, read-only severity shown",
                    menu.locator(".cvat-qc-simple-chip", has_text="nghiêm trọng").count() == 0
                    and menu.locator(".cvat-qc-simple-chip", has_text="critical").count() == 0
                    and menu.locator(".cvat-qc-severity-readonly").count() == 1,
                    menu.inner_text().replace("\n", " | ")[:200])
            chip = menu.locator(".cvat-qc-simple-chip", has_text="Vehicle")
            if chip.count():
                chip.first.click()
            with l1.expect_response(lambda r: r.url.split("?")[0].endswith("/api/issues") and r.request.method == "POST") as pr:
                menu.locator("button", has_text="Báo lỗi").click()
            pin_id = int(jget(pr.value).get("id", 0))
            R.check("L1 right-click: opens Missing Object issue (201)", pr.value.status == 201, f"#{pin_id}")

            # L1 edits the annotator's job: geometry of a defect-bound track via annotations API
            issue_1263 = jget(api(ctx["l1_qc"], url, "GET", "issues/1263"))
            tid = bound_track_id(issue_1263)
            anns = jget(api(ctx["l1_qc"], url, "GET", f"jobs/{JOB_ID}/annotations"))
            track = next((t for t in anns.get("tracks", []) if t.get("id") == tid), None)
            edit_ok = False
            if track:
                for s in track["shapes"]:
                    s["points"][2] = float(s["points"][2]) - 0.6  # pull the floating box down
                r = api(ctx["l1_qc"], url, "PATCH", f"jobs/{JOB_ID}/annotations?action=update",
                        {"version": anns.get("version", 0), "tags": [], "shapes": [], "tracks": [track]})
                edit_ok = r.ok
            R.check("L1 edits annotator's job: geometry fix on track bound to #1263 saved (PATCH 200)", edit_ok, f"track={tid}")

            # L1 edits issues: QC Fixed on the issue it fixed itself, Verify & Accept the rest
            open_job(l1, url)
            issues_tab(l1)
            resp = click_card_action(l1, 1263, "Xác nhận đạt", "/api/")
            R.check("L1: Verify & Accept ('Xác nhận đạt') on annotator-fixed #1263", bool(resp and resp.ok), f"{resp.status if resp else 'no button'}")
            accepted = []
            for iid in (1265, 1266, 1267, 1268, 1338):
                resp = click_card_action(l1, iid, "Xác nhận đạt", "/api/")
                accepted.append((iid, resp.status if resp else None))
            R.check("L1: Verify & Accept remaining fixed issues", all(s and s < 300 for _, s in accepted), str(accepted))

            # Open items left: escalations / dispute + the 2 new issues; resolve via card actions
            # Clean up L1's own new issues: QC-fix majors; minors must go back to the annotator, so delete
            cleanup = []
            for iid in (mi_id, pin_id):
                expand_card(l1, iid)
                if card(l1, iid).locator("button", has_text="QC tự sửa").count():
                    resp = click_card_action(l1, iid, "QC tự sửa", "/api/")
                    cleanup.append((iid, "qc_fixed", resp.status if resp else None))
                else:
                    resp = card_menu_action(l1, iid, "Xóa lỗi", f"/api/issues/{iid}")
                    cleanup.append((iid, "deleted", resp.status if resp else None))
            R.check("L1: can QC-fix (major) or delete (minor) its own new issues via card actions",
                    all(s is not None and s < 300 for _, _, s in cleanup), str(cleanup))
            R.check("L1: minor defect offers no 'QC tự sửa' (annotator must fix minors)",
                    not any(kind == "qc_fixed" and iid == mi_id for iid, kind, _ in cleanup))
            if expand_card(l1, 1411):
                ruling_btn = card(l1, 1411).locator("button", has_text="Ban hành phán quyết")
                if ruling_btn.count():
                    ruling_btn.first.click()
                    r_mod = l1.locator(".ant-modal-content", has_text="Ban hành phán quyết — Lỗi #1411").last
                    r_mod.wait_for(timeout=10_000)
                    r_txt = r_mod.inner_text()
                    R.check("L1 Ruling Modal (#1411): simplified 'Nhãn chốt' shown & 'Trả ngay về Annotator' hidden at rework_count=1",
                            "Nhãn chốt" in r_txt
                            and r_mod.locator("label", has_text="Trả ngay về Annotator").count() == 0,
                            r_txt[:120].replace("\n", " | "))
                    l1.keyboard.press("Escape")
                    l1.wait_for_timeout(400)

            for iid in (1411, 1251):
                expand_card(l1, iid)
                for lbl in ("Chốt hộp", "Bác bỏ lỗi", "Xác nhận đạt"):
                    b = card(l1, iid).locator("button", has_text=lbl)
                    if b.count():
                        b.first.click()
                        l1.wait_for_timeout(900)
                        for ok_lbl in ("Ban hành phán quyết", "OK", "Xác nhận"):
                            ok_b = l1.locator(".ant-modal-footer button, .ant-popover:visible button", has_text=ok_lbl)
                            if ok_b.count() and ok_b.first.is_visible():
                                ok_b.first.click()
                                l1.wait_for_timeout(900)
                                break
                        break

            # Closed filter: open a closed issue and reopen it, then accept again
            quick_filter(l1, "Đã đóng")
            closed_cards = l1.locator("[id^='cvat-objects-sidebar-issue-item-']")
            n_closed = closed_cards.count()
            R.check("L1: 'Đã đóng' quick filter lists closed issues", n_closed >= 5, f"{n_closed} closed shown")
            reopen_ok = False
            if expand_card(l1, 1263):
                resp = card_menu_action(l1, 1263, "Mở lại lỗi đã đóng", "/api/")
                reopen_ok = bool(resp and resp.ok)
            R.check("L1: can open a closed issue and Reopen it ('Mở lại lỗi đã đóng')", reopen_ok)
            quick_filter(l1, "Tất cả")
            if reopen_ok:
                expand_card(l1, 1263)
                for lbl in ("QC tự sửa", "Xác nhận đạt"):
                    if card(l1, 1263).locator("button", has_text=lbl).count():
                        click_card_action(l1, 1263, lbl, "/api/")
                        break
            shot(l1, "04_l1_after_triage")

            # No reload needed: the sidebar is live; verify Duyệt L1 stays LOCKED at <100% cuboids/frames
            # even when 0 open issues remain, then click 'Hộp tiếp' to hit 100% and unlock Duyệt L1.
            quick_filter(l1, "Tất cả")
            approve = l1.locator(".cvat-qc-reviewer-panel button", has_text="Duyệt QC1").first
            l1.wait_for_timeout(800)
            empty_msg = l1.locator(".cvat-qc-empty-state").inner_text() if l1.locator(".cvat-qc-empty-state").count() else ""
            R.check("L1: active 'Tất cả' empty state explains all active issues resolved (not 'Chưa có lỗi nào')",
                    "Đã xử lý hết lỗi đang mở" in empty_msg and "Chưa có lỗi nào" not in empty_msg,
                    empty_msg)
            open_left = [t for t in l1.locator("[id^='cvat-objects-sidebar-issue-item-']").all_inner_texts()]
            R.check("L1: Duyệt L1 stays LOCKED (<100% cuboids/frames) even after closing all open issues",
                    len(open_left) == 0 and not approve.is_enabled(),
                    f"enabled={approve.is_enabled()} cards={len(open_left)}")
            next_cuboid_btn = l1.locator(".cvat-qc-reviewer-panel button", has_text="Hộp tiếp").first
            if next_cuboid_btn.count() and not approve.is_enabled():
                with l1.expect_response(lambda r: "/qc-events" in r.url, timeout=20_000):
                    next_cuboid_btn.click()
                for _ in range(20):
                    if approve.is_enabled():
                        break
                    l1.wait_for_timeout(400)
            R.check("L1: Duyệt L1 unlocked once 100% cuboids & frames inspected via 'Hộp tiếp'",
                    approve.is_enabled(),
                    f"{len(open_left)} cards left: {[t.splitlines()[2] if len(t.splitlines())>2 else t for t in open_left][:6]}")
            R.check("L1: Rework button ('Trả lại') hidden at rework_count=1 & 100% completion",
                    l1.locator(".cvat-qc-reviewer-panel button", has_text="Trả lại").count() == 0)
            rw_cap_r = api(ctx["l1_qc"], url, "POST", f"jobs/{JOB_ID}/qc-stage-transition", {"action": "reject", "reason": "blocked second rework"})
            R.check("API: 2nd annotator rework blocked (HTTP 400) once rework_count == max_rework_count (1)",
                    rw_cap_r.status == 400, f"HTTP {rw_cap_r.status}")
            if approve.is_enabled():
                res = transition(l1, approve.click, ())
            else:
                res = jget(api(ctx["l1_qc"], url, "POST", f"jobs/{JOB_ID}/qc-stage-transition", {"action": "advance"}))
                res["_status"] = "api"
            R.require("L1 approves -> l2_qc", res.get("pipeline_step") == "l2_qc", f"{res.get('_status')} {str(res)[:300]}")
            l1.close()
            if args.until == "l1":
                raise StopEarly("l1")

            # ---------------------------------------------------------------- 4. backend matrix @ l2_qc
            r = try_create_issue(ctx["l1_qc"], url, "[GEO-POS] L1 out of turn")
            R.check("API: L1 cannot open issues once job is at L2", r.status == 403, f"HTTP {r.status}")
            r = api(ctx["l1_qc"], url, "PATCH", f"jobs/{JOB_ID}/annotations?action=update",
                    {"version": 0, "tags": [], "shapes": [], "tracks": [track] if track else []})
            R.check("API: L1 cannot edit annotations once job is at L2", r.status == 403, f"HTTP {r.status}")
            r = api(ctx["l1_qc"], url, "PATCH", "issues/1265", {"resolved": False})
            R.check("API: L1 cannot reopen issues once job is at L2", r.status == 403, f"HTTP {r.status}")
            c_l1 = caps(ctx["l1_qc"], url)
            R.check("Capabilities: L1 can_flag_defects/can_resolve false at L2 step",
                    c_l1.get("can_flag_defects") is False and c_l1.get("can_resolve") is False,
                    f"{ {k: c_l1.get(k) for k in ('can_flag_defects', 'can_resolve')} }")
            snaps = jget(api(ctx["l2_qc"], url, "GET", f"jobs/{JOB_ID}/snapshots")).get("snapshots", {})
            s2 = snaps.get("S2", {})
            R.check("QA/QC diff: S2 captured live on THIS L1 approval (not a seeded snapshot)",
                    s2.get("user") == "e2e_l1_qc" and s2.get("trigger") == "l1_acceptance"
                    and str(s2.get("captured_at", "")) >= time.strftime("%Y-%m-%d", time.gmtime(time.time() - 86400)),
                    f"user={s2.get('user')} trigger={s2.get('trigger')} at={s2.get('captured_at')}")

            # ---------------------------------------------------------------- 5. L2 QC UI
            l2 = ctx["l2_qc"].new_page()
            l2.on("pageerror", lambda e: errors["l2_qc"].append(str(e)))
            open_job(l2, url)
            issues_tab(l2)
            press_start_if_needed(l2)
            R.check("L2: header QC Lv2, Flag Defect enabled, Duyệt QC2 present",
                    "QC Lv2" in l2.locator(".cvat-qc-console-header").inner_text()
                    and l2.locator(".cvat-qc-create-defect-btn").first.is_enabled()
                    and l2.locator(".cvat-qc-reviewer-panel button", has_text="Duyệt QC2").count() == 1)
            R.check("L2: Rework buttons ('Trả Anno' / 'Trả QC1') hidden when 0 open issues & rework_count=1",
                    l2.locator(".cvat-qc-reviewer-panel button", has_text="Trả Anno").count() == 0
                    and l2.locator(".cvat-qc-reviewer-panel button", has_text="Trả QC1").count() == 0)
            quick_filter(l2, "Đã đóng")
            R.check("L2: can open closed issues ('Đã đóng' filter + expand #1265)", expand_card(l2, 1265))
            l2_ghosts = select_issue_and_wait_ghost(l2, 1263)
            l2_diffs = diff_lines(l2, 1263)
            R.check("L2 diff: 'Chỉnh sửa của QC Lv1' isolates L1's own 0.6 m fix on #1263 (annotator rework excluded)",
                    abs(l2_diffs.get("Chỉnh sửa của QC Lv1", -1) - 0.6) < 0.05
                    and abs(l2_diffs.get("So với bản Annotator nộp", -1) - 0.6) < 0.05
                    and "Sau khi QC Lv1 duyệt" not in l2_diffs, str(l2_diffs))
            R.check("L2 diff: 3D ghost box (annotator's submitted pose) drawn for selected #1263",
                    any("1263" in n for n in l2_ghosts), str(l2_ghosts))
            shot(l2, "05a_l2_diff_l1_review")
            quick_filter(l2, "Tất cả")
            if args.until == "l2":
                raise StopEarly("l2")

            # Outcomes & Lineage (QA/QC diff view — Demo Fix #2) + simplified 'Thêm' menu & Thresholds Modal
            l2.locator(".cvat-qc-console-header button", has_text="Thêm").first.click()
            l2.wait_for_timeout(250)
            dd_txt = l2.locator(".ant-dropdown:visible").inner_text() if l2.locator(".ant-dropdown:visible").count() else ""
            R.check("L2 'Thêm' menu: simplified Vietnamese labels ('Kết quả QC', 'Công cụ tự động', 'Phân công', 'Ngưỡng lấy mẫu')",
                    all(lbl in dd_txt for lbl in ("Kết quả QC", "Công cụ tự động", "Phân công", "Ngưỡng lấy mẫu")),
                    dd_txt.replace("\n", " | ")[:160])
            l2.locator(".ant-dropdown-menu-item", has_text="Kết quả QC").first.click()
            out_modal = l2.locator(".ant-modal-content").last
            out_modal.wait_for(timeout=15_000)
            # The lineage diff is computed server-side; wait for the spinner to clear, not a fixed delay
            try:
                out_modal.locator(".ant-spin-spinning").first.wait_for(state="detached", timeout=45_000)
            except Exception:  # noqa: BLE001
                pass
            l2.wait_for_timeout(300)
            out_txt = out_modal.inner_text()
            R.check("L2 (Demo Fix #2): Outcomes & Lineage modal shows S1/S2 lineage, non-zero Đúng/Báo nhầm counts, and positive Làm tốt",
                    "S1" in out_txt and "S2" in out_txt
                    and "0 Đúng · 0 Báo nhầm" not in out_txt and "Đúng ·" in out_txt
                    and "Làm tốt: 0" not in out_txt and "Làm tốt:" in out_txt,
                    out_txt[:220].replace("\n", " | "))
            shot(l2, "05_l2_outcomes_lineage")
            l2.keyboard.press("Escape")
            l2.wait_for_timeout(400)

            # Thresholds Modal ('Ngưỡng kiểm tra QC'): Annotator & Q1 locked at 100%, L2 & Dept Head editable
            l2.locator(".cvat-qc-console-header button", has_text="Thêm").first.click()
            l2.locator(".ant-dropdown-menu-item", has_text="Ngưỡng lấy mẫu").first.click()
            th_modal = l2.locator(".ant-modal-content", has_text="Ngưỡng kiểm tra QC").last
            th_modal.wait_for(timeout=15_000)
            l2.wait_for_timeout(400)
            th_txt = th_modal.inner_text()
            disabled_inputs = th_modal.locator("input[disabled]").count()
            enabled_num_inputs = th_modal.locator("input[type='number']:not([disabled])").count()
            R.check("L2 Thresholds Modal ('Ngưỡng kiểm tra QC'): Annotator & QC Lv1 inputs disabled at 100%, QC Lv2 & PM editable",
                    "Annotator & QC Lv1 cố định 100%" in th_txt
                    and disabled_inputs >= 5
                    and enabled_num_inputs >= 2,
                    f"disabled={disabled_inputs} enabled_num={enabled_num_inputs}")
            l2.keyboard.press("Escape")
            l2.wait_for_timeout(400)

            l2_rta_r = api(ctx["l2_qc"], url, "POST", f"jobs/{JOB_ID}/qc-stage-transition",
                           {"action": "return_to_annotator", "reason": "blocked direct rework at cap=1"})
            R.check("API: L2 return_to_annotator blocked (HTTP 400) at rework_count == max_rework_count (1)",
                    l2_rta_r.status == 400, f"HTTP {l2_rta_r.status}")

            # API Checks for Demo Fixes #3 & #4
            act_r = api(ctx["l2_qc"], url, "GET", f"server/qc-activity-analytics?task_id={TASK_ID}&days=30")
            act_body = jget(act_r)
            act_subs = (act_body.get("totals") or {}).get("submissions", act_body.get("submissions", 9999))
            R.check("API (Demo Fix #3): ClickHouse qc-activity-analytics scrubbed on seed (submissions < 10)",
                    act_r.status == 200 and int(act_subs) < 10,
                    f"HTTP {act_r.status} submissions={act_subs}")

            tw_r = api(ctx["l2_qc"], url, "GET", f"server/three-way-analytics?task_id={TASK_ID}")
            tw_body = jget(tw_r)
            tw_diff = tw_body.get("three_way_diff") or {}
            tw_good = (tw_diff.get("counts") or {}).get("good_work", 0)
            R.check("API (Demo Fix #4): three-way-analytics evaluates Task #14 with positive good_work",
                    tw_r.status == 200 and (tw_diff.get("jobs_evaluated") or 0) >= 1 and int(tw_good) > 0,
                    f"HTTP {tw_r.status} jobs={tw_diff.get('jobs_evaluated')} good_work={tw_good}")

            # L2 opens an issue
            l2.locator(".cvat-qc-create-defect-btn").first.click()
            modal = l2.locator(".cvat-qc-create-defect-modal .ant-modal-content").first
            modal.wait_for(timeout=15_000)
            modal.locator(".cvat-qc-modal-subdefect-item", has_text="Chạm mặt đất").first.click()
            modal.locator("textarea").last.fill("e2e L2 ground check")
            with l2.expect_response(lambda r: r.url.split("?")[0].endswith("/api/issues") and r.request.method == "POST") as cr:
                sub_btn = modal.locator(".ant-modal-footer button.ant-btn-primary")
                if sub_btn.count():
                    sub_btn.first.click()
                else:
                    modal.locator(".ant-modal-footer button").last.click()
            l2_issue = int(jget(cr.value).get("id", 0))
            R.check("L2: '+ Báo lỗi' opens issue at l2_qc step (201)", cr.value.status == 201, f"#{l2_issue}")
            l2.wait_for_timeout(500)
            R.check("L2 (with open issue): 'Trả L1' unlocked while 'Trả GN' stays hidden at rework_count=1",
                    l2.locator(".cvat-qc-reviewer-panel button", has_text="Trả L1").count() == 1
                    and l2.locator(".cvat-qc-reviewer-panel button", has_text="Trả GN").count() == 0)

            # Return to L1 (round trip)
            l2.locator(".cvat-qc-reviewer-panel button", has_text="Trả L1").first.click()
            rej = l2.locator(".ant-modal-content", has_text="Trả Job về làm lại").first
            rej.wait_for(timeout=10_000)
            rej.locator("textarea").fill("e2e: L2 found ground-contact defect, please fix")
            res = transition(l2, lambda: rej.locator(".ant-modal-footer button", has_text="Trả làm lại").click())
            R.require("L2 returns job -> l1_qc", res.get("pipeline_step") == "l1_qc", f"{res['_status']} {str(res)[:200]}")
            l2.close()

            # L1 fixes the L2 defect (QC Fixed) and re-approves
            l1 = ctx["l1_qc"].new_page()
            l1.on("pageerror", lambda e: errors["l1_qc"].append(str(e)))
            open_job(l1, url, l2_issue)
            issues_tab(l1)
            press_start_if_needed(l1)
            R.check("L1 (round 2): can open L2's issue card", expand_card(l1, l2_issue))
            resp = click_card_action(l1, l2_issue, "QC tự sửa", "/api/")
            R.check("L1 (round 2): QC Fixed ('QC tự sửa') on L2's major defect", bool(resp and resp.ok), f"{resp.status if resp else 'no button'}")
            anns = jget(api(ctx["l1_qc"], url, "GET", f"jobs/{JOB_ID}/annotations"))
            track = next((t_ for t_ in anns.get("tracks", []) if t_.get("id") == tid), None)
            r2_edit = False
            if track:
                for s in track["shapes"]:
                    s["points"][2] = float(s["points"][2]) - 0.3
                r2_edit = api(ctx["l1_qc"], url, "PATCH", f"jobs/{JOB_ID}/annotations?action=update",
                              {"version": anns.get("version", 0), "tags": [], "shapes": [], "tracks": [track]}).ok
            R.check("L1 (round 2): edits track bound to #1263 again after L2's return", r2_edit)
            # Round 3 requires a fresh 100% cuboid + 100% frame audit after L2 returned the job
            approve = l1.locator(".cvat-qc-reviewer-panel button", has_text="Duyệt QC1").first
            R.check("L1 (round 2): Duyệt L1 stays locked until Round-3 100% cuboids & frames checked", not approve.is_enabled())
            all_tids_r3 = [int(t_["id"]) for t_ in anns.get("tracks", []) if t_.get("id") is not None]
            r3_events = []
            for f_num in range(80):
                chunk = all_tids_r3[f_num * 3 : (f_num + 1) * 3] if f_num * 3 < len(all_tids_r3) else []
                r3_events.append({
                    "event_type": "qc_cuboid_inspect",
                    "frame": f_num,
                    "focused_track_ids": chunk[:8],
                    "inspection_mode": "round3_audit",
                    "dwell_ms": 800,
                })
            for idx_b in range(0, len(r3_events), 80):
                api(ctx["l1_qc"], url, "POST", f"jobs/{JOB_ID}/qc-events", {"events": r3_events[idx_b : idx_b + 80]})
            open_job(l1, url)
            issues_tab(l1)
            approve = l1.locator(".cvat-qc-reviewer-panel button", has_text="Duyệt QC1").first
            for _ in range(15):
                if approve.is_enabled():
                    break
                l1.wait_for_timeout(300)
            res = transition(l1, approve.click, ())
            R.require("L1 re-approves -> l2_qc", res.get("pipeline_step") == "l2_qc", f"{res['_status']} {str(res)[:200]}")
            l1.close()

            l2 = ctx["l2_qc"].new_page()
            l2.on("pageerror", lambda e: errors["l2_qc"].append(str(e)))
            open_job(l2, url)
            issues_tab(l2)
            press_start_if_needed(l2)
            quick_filter(l2, "Đã đóng")
            select_issue_and_wait_ghost(l2, 1263)
            l2_diffs2 = diff_lines(l2, 1263)
            R.check("L2 diff (round 2): 'Sau khi QC Lv1 duyệt' = L1's 0.3 m round-2 edit; 'Chỉnh sửa của QC Lv1' still 0.6 m",
                    abs(l2_diffs2.get("Sau khi QC Lv1 duyệt", -1) - 0.3) < 0.05
                    and abs(l2_diffs2.get("Chỉnh sửa của QC Lv1", -1) - 0.6) < 0.05, str(l2_diffs2))
            shot(l2, "06_l2_diff_since_l1_approval")
            quick_filter(l2, "Tất cả")
            approve = l2.locator(".cvat-qc-reviewer-panel button", has_text="Duyệt QC2").first
            res = transition(l2, approve.click, ("Vẫn duyệt",))
            R.require("L2 approves -> dept_head", res.get("pipeline_step") == "dept_head", f"{res['_status']} {str(res)[:200]}")
            l2.close()

            r = try_create_issue(ctx["l2_qc"], url, "[GEO-POS] L2 out of turn")
            R.check("API: L2 cannot open issues once job is at PM", r.status == 403, f"HTTP {r.status}")

            # ---------------------------------------------------------------- 6. PM (Dept Head)
            dh = ctx["dept_head"].new_page()
            dh.on("pageerror", lambda e: errors["dept_head"].append(str(e)))
            open_job(dh, url)
            issues_tab(dh)
            press_start_if_needed(dh)
            R.check("PM: 'Trả QC2' & 'Trả Anno' rework buttons hidden when 0 open issues",
                    dh.locator(".cvat-qc-reviewer-panel button", has_text="Trả QC2").count() == 0
                    and dh.locator(".cvat-qc-reviewer-panel button", has_text="Trả Anno").count() == 0)
            sign = dh.locator(".cvat-qc-reviewer-panel button", has_text="Nghiệm thu").first
            res = transition(dh, sign.click, ("Vẫn duyệt",))
            R.require("Dept Head signs off -> completed", res.get("pipeline_step") == "completed", f"{res['_status']} {str(res)[:200]}")

            task_sum = jget(api(ctx["dept_head"], url, "GET", f"tasks/{TASK_ID}/qc-jobs-summary"))
            row15 = next((j for j in (task_sum.get("jobs") or []) if j.get("job_id") == JOB_ID), {})
            R.check("API: qc-jobs-summary reports Job #15 completed with can_request_rework=False",
                    row15.get("pipeline_step") == "completed"
                    and row15.get("work_state") == "completed"
                    and row15.get("can_request_rework") is False,
                    str({k: row15.get(k) for k in ("pipeline_step", "work_state", "rework_count", "can_request_rework")}))
            dh.goto(f"{url}/tasks/{TASK_ID}")
            job_row = dh.locator("tr", has_text=f"Job #{JOB_ID}").first
            job_row.wait_for(timeout=30_000)
            dh.wait_for_timeout(500)
            row_txt = job_row.inner_text()
            R.check("Task QC Dashboard (/tasks/14): Job #15 row shows 'Hoàn thành' with zero 'Làm lại' / 'Trả sửa lại' tag",
                    "Hoàn thành" in row_txt and "Mở:0" in row_txt
                    and "Làm lại" not in row_txt and "Trả sửa lại" not in row_txt,
                    row_txt.replace("\n", " | "))
            dh.close()

            for role in ("l1_qc", "l2_qc", "dept_head"):
                r = try_create_issue(ctx[role], url, "[GEO-POS] after completion")
                R.check(f"API: {role} cannot open issues on a completed job", r.status == 403, f"HTTP {r.status}")
            r = api(ctx["dept_head"], url, "PATCH", "issues/1265", {"resolved": False})
            R.check("API: completed job issues cannot be reopened", r.status == 403, f"HTTP {r.status}")

            # ---------------------------------------------------------------- 7. admin rostered as L1 regression
            run_seed()
            admin_id = int(django_shell(
                "from django.contrib.auth import get_user_model as g;"
                f"print(g().objects.get(username={ADMIN_USER[0]!r}).id)").strip().splitlines()[-1])
            ann_ctx = ctx["annotator"]
            roster = jget(api(ctx["dept_head"], url, "GET", f"jobs/{JOB_ID}/qc-roster"))
            django_shell(
                "from cvat_ext.job_roster import save_job_roster, set_job_pipeline_step\n"
                "from cvat.apps.engine.models import Job\n"
                f"j=Job.objects.get(id={JOB_ID})\n"
                f"save_job_roster({JOB_ID}, {{'l1_qc_id': {admin_id}}}, task_id=j.segment.task_id, apply_to_task=False)\n"
                "j.stage='validation'; j.state='in progress'; j.save()\n"
                f"set_job_pipeline_step({JOB_ID}, 'l1_qc', work_state='in progress')\n"
            )
            adm = login(browser, url, *ADMIN_USER)
            c_adm = caps(adm, url)
            R.check("Regression: admin rostered as L1 resolves to l1_qc (not dept_head)",
                    c_adm.get("user_role") == "l1_qc" and c_adm.get("can_flag_defects") is True,
                    f"role={c_adm.get('user_role')} flag={c_adm.get('can_flag_defects')}")
            r = try_create_issue(adm, url, "[GEO-POS] admin as L1")
            R.check("Regression: admin rostered as L1 can open issues (201)", r.status == 201, f"HTTP {r.status}")
            del ann_ctx, roster
            adm.close()
        except StopEarly as stop:
            print(f"-- stopped early after phase '{stop}' (--until)", flush=True)
        except Exception as exc:  # noqa: BLE001
            R.check("Scenario aborted", False, f"{type(exc).__name__}: {str(exc).splitlines()[0]}")
            for role, c in ctx.items():
                for i, pg in enumerate(c.pages):
                    try:
                        shot(pg, f"zz_abort_{role}_{i}")
                    except Exception:  # noqa: BLE001
                        pass
        finally:
            R.check("No React crash screen ('Oops, something went wrong') in any role", not crashes, "; ".join(crashes[:3]))
            for role, errs in errors.items():
                R.check(f"No uncaught JS errors for {role}", not errs, "; ".join(errs[:3]))
            if not args.keep:
                try:
                    run_seed()
                    if "l2_qc" in ctx:
                        tw0_r = api(ctx["l2_qc"], url, "GET", f"server/three-way-analytics?task_id={TASK_ID}")
                        tw0_body = jget(tw0_r)
                        tw0_diff = tw0_body.get("three_way_diff") or {}
                        tw0_good = (tw0_diff.get("counts") or {}).get("good_work", 0)
                        R.check(
                            "Post-seed (Demo Fix #4): three-way-analytics works cleanly on Round-2 baseline before S2 exists",
                            tw0_r.status == 200 and (tw0_diff.get("jobs_evaluated") or 0) >= 1 and int(tw0_good) > 0,
                            f"HTTP {tw0_r.status} jobs={tw0_diff.get('jobs_evaluated')} good_work={tw0_good}",
                        )
                except Exception as exc:  # noqa: BLE001
                    print(f"WARN: re-seed failed: {exc}")
            browser.close()

    (out / "results.json").write_text(json.dumps(R.items, indent=2))
    print(f"\n{len(R.items) - len(R.failed)}/{len(R.items)} checks passed; screenshots in {out}")
    for f in R.failed:
        print(f"  FAIL: {f['name']} :: {f['detail']}")
    return 1 if R.failed else 0


if __name__ == "__main__":
    sys.exit(main())
