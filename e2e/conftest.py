"""Playwright E2E fixtures launching isolated Django + Vite servers against seed_demo."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_DIR = REPO_ROOT / "frontend"
DEMO_PASSWORD = os.getenv("E2E_DEMO_PASSWORD", "Demo@12345")


@dataclass(frozen=True)
class LiveStack:
    api_base: str
    ui_base: str
    project_id: int


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_http(url: str, *, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                if resp.status < 500:
                    return
        except (urllib.error.URLError, OSError) as exc:
            last_err = exc
        time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {url}: {last_err}")


def _terminate_process(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


@pytest.fixture(scope="session")
def live_stack() -> Iterator[LiveStack]:
    api_port = _free_port()
    ui_port = _free_port()
    ui_base = f"http://127.0.0.1:{ui_port}"
    api_base = f"http://127.0.0.1:{api_port}/api"

    be_env = {
        **os.environ,
        "DJANGO_DEBUG": "True",
        "DJANGO_ALLOWED_HOSTS": "127.0.0.1,localhost",
        "DJANGO_SECURE_SSL_REDIRECT": "False",
        "CORS_ALLOWED_ORIGINS": ui_base,
        "DJANGO_THROTTLE_ANON": "1000/minute",
        "DJANGO_THROTTLE_USER": "5000/minute",
    }

    subprocess.run(
        [sys.executable, str(BACKEND_DIR / "manage.py"), "migrate", "--noinput"],
        cwd=BACKEND_DIR,
        env=be_env,
        check=True,
    )
    subprocess.run(
        [sys.executable, str(BACKEND_DIR / "manage.py"), "seed_demo", "--reset"],
        cwd=BACKEND_DIR,
        env=be_env,
        check=True,
    )
    project_id_raw = subprocess.check_output(
        [
            sys.executable,
            str(BACKEND_DIR / "manage.py"),
            "shell",
            "-c",
            "from projects.models import Project; "
            "print(Project.objects.get(name='[DEMO] Robotaxi 3D Cuboid').id)",
        ],
        cwd=BACKEND_DIR,
        env=be_env,
        text=True,
    ).strip()
    project_id = int(project_id_raw.splitlines()[-1])

    api_proc = subprocess.Popen(
        [
            sys.executable,
            str(BACKEND_DIR / "manage.py"),
            "runserver",
            f"127.0.0.1:{api_port}",
            "--noreload",
        ],
        cwd=BACKEND_DIR,
        env=be_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    fe_env = {
        **os.environ,
        "VITE_API_BASE_URL": api_base,
    }
    fe_proc = subprocess.Popen(
        [
            "npm",
            "run",
            "dev",
            "--",
            "--host",
            "127.0.0.1",
            "--port",
            str(ui_port),
            "--strictPort",
        ],
        cwd=FRONTEND_DIR,
        env=fe_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        _wait_http(f"{api_base}/health/")
        _wait_http(f"{ui_base}/login")
        yield LiveStack(api_base=api_base, ui_base=ui_base, project_id=project_id)
    finally:
        _terminate_process(fe_proc)
        _terminate_process(api_proc)


@pytest.fixture(scope="session")
def browser() -> Iterator[Browser]:
    with sync_playwright() as p:
        explicit = os.getenv("PLAYWRIGHT_CHROME_PATH")
        chrome_path = explicit or (
            "/usr/bin/google-chrome"
            if Path("/usr/bin/google-chrome").exists() and not os.getenv("CI")
            else None
        )
        b = (
            p.chromium.launch(headless=True, executable_path=chrome_path)
            if chrome_path
            else p.chromium.launch(headless=True)
        )
        try:
            yield b
        finally:
            b.close()


@pytest.fixture()
def page_with_guard(browser: Browser) -> Iterator[Page]:
    """Fresh browser context per test that fails on uncaught console/page/5xx errors."""
    context: BrowserContext = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    errors: list[str] = []

    page.on("pageerror", lambda err: errors.append(f"pageerror: {err}"))
    page.on(
        "console",
        lambda msg: errors.append(f"console.error: {msg.text}")
        if msg.type == "error" and "404" not in msg.text
        else None,
    )
    page.on(
        "response",
        lambda resp: errors.append(f"HTTP {resp.status}: {resp.url}")
        if resp.status >= 500
        else None,
    )

    yield page
    context.close()
    assert not errors, f"Browser runtime errors detected: {errors}"


@pytest.fixture()
def login_as(live_stack: LiveStack) -> Callable[[Page, str], None]:
    def _login(page: Page, username: str) -> None:
        page.goto(f"{live_stack.ui_base}/login", wait_until="networkidle")
        page.locator('input[name="username"]').fill(username)
        page.locator('input[name="password"]').fill(DEMO_PASSWORD)
        page.get_by_role("button", name="Đăng nhập").click()
        page.wait_for_url(lambda url: "/login" not in url, timeout=15_000)

    return _login
