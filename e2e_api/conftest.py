"""Pytest fixtures for live CVAT <-> VanoHub E2E REST API tests on a persistent mock PostgreSQL 17 DB."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
EXT_ROOT = REPO_ROOT / "cvat-di-ext"
PYTHON_BIN = REPO_ROOT / ".venv" / "bin" / "python"

CVAT_URL = os.environ.get("CVAT_UI_URL", "http://localhost:8080").rstrip("/")
VANOHUB_API = os.environ.get("VANOHUB_E2E_URL", "http://127.0.0.1:8001/api").rstrip("/")

PG_CONTAINER = os.environ.get("E2E_PG_CONTAINER", "vanohub-e2e-pg17")
PG_PORT = os.environ.get("E2E_PG_PORT", "55433")
PG_DB = os.environ.get("E2E_PG_DB", "vanohub_e2e")
PG_USER = os.environ.get("E2E_PG_USER", "vanohub")
PG_PASSWORD = os.environ.get("E2E_PG_PASSWORD", "vanohub_e2e_pw")
TEST_USER_PASSWORD = os.environ.get("E2E_TEST_PASSWORD", "Demo@12345")


def _http_reachable(url: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status < 500
    except urllib.error.HTTPError as exc:
        return exc.code < 500
    except OSError:
        return False


def _ensure_mock_postgres_running() -> dict[str, str]:
    """Start (or create) persistent Docker Postgres 17 mock DB container and keep it running after tests."""
    inspect = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Running}}", PG_CONTAINER],
        capture_output=True,
        text=True,
        check=False,
    )
    if inspect.returncode != 0:
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                PG_CONTAINER,
                "-e",
                f"POSTGRES_DB={PG_DB}",
                "-e",
                f"POSTGRES_USER={PG_USER}",
                "-e",
                f"POSTGRES_PASSWORD={PG_PASSWORD}",
                "-p",
                f"127.0.0.1:{PG_PORT}:5432",
                "postgres:17",
            ],
            check=True,
        )
    elif inspect.stdout.strip().lower() != "true":
        subprocess.run(["docker", "start", PG_CONTAINER], check=True)

    for _ in range(30):
        ready = subprocess.run(
            ["docker", "exec", PG_CONTAINER, "pg_isready", "-U", PG_USER, "-d", PG_DB],
            capture_output=True,
            check=False,
        )
        if ready.returncode == 0:
            break
        time.sleep(0.5)
    else:
        raise RuntimeError(f"Mock PostgreSQL container {PG_CONTAINER} failed readiness check")

    return {
        "POSTGRES_DB": PG_DB,
        "POSTGRES_USER": PG_USER,
        "POSTGRES_PASSWORD": PG_PASSWORD,
        "POSTGRES_HOST": "127.0.0.1",
        "POSTGRES_PORT": PG_PORT,
    }


def _configure_django(db_env: dict[str, str]) -> None:
    for key, val in db_env.items():
        os.environ[key] = val
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    import django
    from django.conf import global_settings, settings
    from dotenv import load_dotenv

    load_dotenv(BACKEND_DIR / ".env", override=False)
    django.setup()
    # `config.settings` clears CVAT_URL and switches PASSWORD_HASHERS when pytest is imported;
    # restore live CVAT settings and standard hashers because e2e_api tests against live CVAT & `:8001`.
    settings.CVAT_URL = os.getenv("CVAT_URL") or CVAT_URL
    settings.CVAT_PUBLIC_URL = os.getenv("CVAT_PUBLIC_URL") or settings.CVAT_URL
    settings.PASSWORD_HASHERS = list(global_settings.PASSWORD_HASHERS)


@dataclass
class E2EContext:
    """Shared handles, JWT auth headers, and dynamically synced CVAT/VanoHub jobs."""

    cvat: Any
    cvat_me: dict[str, Any]
    project: Any
    pm_user: Any
    qc2_user: Any
    qc1_user: Any
    anno_user: Any
    other_qc1_user: Any
    outsider_user: Any
    pm_headers: dict[str, str]
    qc2_headers: dict[str, str]
    qc1_headers: dict[str, str]
    other_qc1_headers: dict[str, str]
    anno_headers: dict[str, str]
    outsider_headers: dict[str, str]
    qc1_category: Any
    job_3d: Any
    job_2d: Any
    cvat_job_3d: dict[str, Any]
    cvat_job_2d: dict[str, Any]
    ann_3d: dict[str, Any]
    created_issue_ids: list[int]
    posted_issues: dict[str, int]


def jwt_headers(username: str, password: str = TEST_USER_PASSWORD) -> dict[str, str]:
    """Authenticate against live VanoHub E2E JWT endpoint."""
    resp = requests.post(
        f"{VANOHUB_API}/auth/token/",
        json={"username": username, "password": password},
        timeout=10,
    )
    assert resp.status_code == 200, f"JWT login failed for {username}: {resp.status_code} {resp.text}"
    return {"Authorization": f"Bearer {resp.json()['access']}"}


def plugin_build_batch(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Compile (if needed) and invoke cvat-di-ext pure TypeScript helpers via Node."""
    build_core = EXT_ROOT / "tests" / ".build" / "utils" / "quick-issue-logger-core.cjs"
    if not build_core.exists():
        subprocess.run(["node", str(EXT_ROOT / "tests" / "run-tests.mjs")], check=True, cwd=str(REPO_ROOT))
    node_code = """
    const path = require('node:path');
    const core = require(path.join(process.argv[1], 'tests/.build/utils/quick-issue-logger-core.cjs'));
    const resMod = require(path.join(process.argv[1], 'tests/.build/utils/issue-resolution.cjs'));
    const items = JSON.parse(process.argv[2]);
    const results = items.map((item) => {
        const bound = core.resolveBoundObjectForQuickLogger(
            item.activatedStateID,
            item.states,
            item.dimension,
        );
        const payload = core.buildQuickIssuePayload({ ...item, boundObject: bound });
        return { id: item.id, bound, payload };
    });
    const err403 = core.formatQuickSubmissionError({
        response: { status: 403, data: { detail: 'You do not have permission to perform this action.' } },
    });
    const slider2d = core.shouldShowQuickIssueSliderTrigger('2d');
    const slider3d = core.shouldShowQuickIssueSliderTrigger('3d');
    const sliderAudio = core.shouldShowQuickIssueSliderTrigger('audio');
    const lockAnnotation = core.shouldLockAnnotationsForStage('annotation');
    const lockValidation = core.shouldLockAnnotationsForStage('validation');
    const lockAcceptance = core.shouldLockAnnotationsForStage('acceptance');
    const qcFixedRemoved =
        typeof resMod.isIssueQcFixed === 'undefined' && typeof resMod.QC_FIXED_MARKER === 'undefined';
    process.stdout.write(JSON.stringify({
        results,
        err403,
        slider2d,
        slider3d,
        sliderAudio,
        lockAnnotation,
        lockValidation,
        lockAcceptance,
        qcFixedRemoved,
    }));
    """
    proc = subprocess.run(
        ["node", "-e", node_code, str(EXT_ROOT), json.dumps(items)],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


@pytest.fixture(scope="session")
def mock_db_env() -> dict[str, str]:
    """Ensure the persistent PostgreSQL 17 mock DB container is up and migrated."""
    db_env = _ensure_mock_postgres_running()
    py_exe = str(PYTHON_BIN if PYTHON_BIN.exists() else Path(sys.executable))
    subprocess.run(
        [py_exe, str(BACKEND_DIR / "manage.py"), "migrate", "--noinput"],
        cwd=str(BACKEND_DIR),
        env={**os.environ, **db_env},
        check=True,
    )
    _configure_django(db_env)
    return db_env


@pytest.fixture(scope="session")
def vanohub_server(mock_db_env: dict[str, str]) -> Any:
    """Verify live CVAT and live VanoHub E2E API server (starts :8001 on mock DB if not already up)."""
    if not _http_reachable(f"{CVAT_URL}/api/server/about"):
        pytest.fail(f"Live CVAT is not reachable at {CVAT_URL}")

    target_base = VANOHUB_API.removesuffix("/api")
    spawned_proc: subprocess.Popen[bytes] | None = None
    if not _http_reachable(f"{VANOHUB_API}/auth/token/"):
        py_exe = str(PYTHON_BIN if PYTHON_BIN.exists() else Path(sys.executable))
        host_port = target_base.removeprefix("http://").removeprefix("https://")
        spawned_proc = subprocess.Popen(
            [py_exe, str(BACKEND_DIR / "manage.py"), "runserver", host_port, "--noreload"],
            cwd=str(BACKEND_DIR),
            env={**os.environ, **mock_db_env},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(30):
            if _http_reachable(f"{VANOHUB_API}/auth/token/"):
                break
            time.sleep(0.5)
        else:
            spawned_proc.terminate()
            raise RuntimeError(f"VanoHub E2E server failed to start at {VANOHUB_API}")

    try:
        yield VANOHUB_API
    finally:
        if spawned_proc is not None:
            spawned_proc.terminate()
            spawned_proc.wait(timeout=5)


@pytest.fixture(scope="session")
def e2e_ctx(vanohub_server: str) -> Any:
    """Provision deterministic 4-role test data in the persistent mock DB and restore CVAT state after run."""
    from accounts.models import Role, RoleAssignment, User
    from cvat_integration.client import CvatClient
    from cvat_integration.models import CvatAccount
    from cvat_integration.sync import sync_organization, sync_organizations
    from jobs.models import CvatIssue, Job, JobStatus
    from projects.models import ActivityLog, Project
    from quality.models import Audit, AuditSample, ErrorCategory, ReviewError, Severity

    cvat = CvatClient()
    cvat_me = cvat.get_self()

    def ensure_user(username: str, role: str | None, proj: Project) -> User:
        user, _ = User.objects.get_or_create(username=username, defaults={"first_name": username})
        user.set_password(TEST_USER_PASSWORD)
        user.save()
        RoleAssignment.objects.filter(user=user, project=proj).delete()
        if role is not None:
            RoleAssignment.objects.create(user=user, role=role, project=proj)
        return user

    bootstrap_pm, _ = User.objects.get_or_create(username="api_pm", defaults={"first_name": "api_pm"})
    CvatAccount.objects.filter(cvat_user_id=cvat_me["id"]).delete()
    CvatAccount.objects.update_or_create(
        user=bootstrap_pm,
        defaults={"cvat_user_id": cvat_me["id"], "cvat_username": cvat_me.get("username", "")},
    )

    orgs = cvat.list_organizations()
    assert orgs, "Expected at least one organization on live CVAT"
    target_org_slug = orgs[0]["slug"]

    project = Project.objects.filter(cvat_org_slug=target_org_slug).first()
    if project is None:
        sync_organizations(actor=bootstrap_pm, client=cvat)
        project = Project.objects.get(cvat_org_slug=target_org_slug)

    # Prune stale jobs in mock DB from prior CVAT resets before syncing live CVAT jobs
    live_cvat_jobs = cvat._get_all("jobs", {"org": target_org_slug})
    live_ids = {j["id"] for j in live_cvat_jobs if j.get("type", "annotation") == "annotation"}
    Job.objects.filter(project=project).exclude(cvat_job_id__in=live_ids).delete()
    sync_organization(project, actor=bootstrap_pm, client=cvat)

    pm_user = ensure_user("api_pm", Role.PROJECT_MANAGER, project)
    qc2_user = ensure_user("api_qc2", Role.QC2, project)
    qc1_user = ensure_user("api_qc1", Role.QC1, project)
    anno_user = ensure_user("api_anno", Role.ANNOTATOR, project)
    other_qc1_user = ensure_user("api_qc1_other", Role.QC1, project)
    outsider_user = ensure_user("api_outsider", None, project)

    # Map qc1_user to CVAT admin account (`cvat_me`) so newly posted issues belong to api_qc1;
    # map qc2_demo (120) -> qc2_user and ann1_demo (122) -> anno_user when present.
    CvatAccount.objects.filter(cvat_user_id__in=[cvat_me["id"], 120, 122]).delete()
    CvatAccount.objects.update_or_create(
        user=qc1_user,
        defaults={"cvat_user_id": cvat_me["id"], "cvat_username": cvat_me.get("username", "")},
    )
    members_by_id = {
        (m.get("user") or {}).get("id"): (m.get("user") or {}).get("username", "")
        for m in cvat.list_memberships(orgs[0]["id"])
    }
    if 120 in members_by_id:
        CvatAccount.objects.update_or_create(
            user=qc2_user, defaults={"cvat_user_id": 120, "cvat_username": members_by_id[120]}
        )
    if 122 in members_by_id:
        CvatAccount.objects.update_or_create(
            user=anno_user, defaults={"cvat_user_id": 122, "cvat_username": members_by_id[122]}
        )

    qc1_category, _ = ErrorCategory.objects.get_or_create(
        project=project,
        name="API E3 - Sai hình học 3D",
        defaults={"severity": Severity.MAJOR},
    )

    # Reset prior E2E state in mock DB so FPY aggregates start clean and reproducible
    AuditSample.objects.filter(audit__project=project).delete()
    Audit.objects.filter(project=project).delete()
    ReviewError.objects.filter(job__project=project).delete()
    CvatIssue.objects.filter(job__project=project).delete()
    ActivityLog.objects.filter(project=project).delete()
    Job.objects.filter(project=project).update(
        status=JobStatus.PENDING_ANNOTATION,
        first_qc1_result="",
        first_qc1_decided_at=None,
        first_qc1_fpy_snapshot=None,
        rework_round=0,
        is_escalated=False,
        is_locked=False,
    )

    job_3d = None
    cvat_job_3d = None
    ann_3d = None
    job_2d = None
    cvat_job_2d = None
    for j in Job.objects.filter(project=project, cvat_job_id__isnull=False).order_by("id"):
        tj = cvat._get(f"jobs/{j.cvat_job_id}")
        dim = tj.get("dimension")
        if dim == "3d" and job_3d is None:
            ann = cvat.get_job_annotations(j.cvat_job_id)
            if len(ann.get("tracks", [])) >= 3:
                job_3d, cvat_job_3d, ann_3d = j, tj, ann
        elif dim == "2d" and job_2d is None:
            job_2d, cvat_job_2d = j, tj

    assert job_3d is not None and cvat_job_3d is not None and ann_3d is not None, (
        "Need a live 3D CVAT job with >= 3 tracks"
    )
    assert job_2d is not None and cvat_job_2d is not None, "Need a live 2D CVAT job"

    saved_cvat_jobs = [
        (tj["id"], tj.get("stage"), tj.get("state"), (tj.get("assignee") or {}).get("id"))
        for tj in (cvat_job_3d, cvat_job_2d)
    ]

    ctx = E2EContext(
        cvat=cvat,
        cvat_me=cvat_me,
        project=project,
        pm_user=pm_user,
        qc2_user=qc2_user,
        qc1_user=qc1_user,
        anno_user=anno_user,
        other_qc1_user=other_qc1_user,
        outsider_user=outsider_user,
        pm_headers=jwt_headers("api_pm"),
        qc2_headers=jwt_headers("api_qc2"),
        qc1_headers=jwt_headers("api_qc1"),
        other_qc1_headers=jwt_headers("api_qc1_other"),
        anno_headers=jwt_headers("api_anno"),
        outsider_headers=jwt_headers("api_outsider"),
        qc1_category=qc1_category,
        job_3d=job_3d,
        job_2d=job_2d,
        cvat_job_3d=cvat_job_3d,
        cvat_job_2d=cvat_job_2d,
        ann_3d=ann_3d,
        created_issue_ids=[],
        posted_issues={},
    )

    try:
        yield ctx
    finally:
        # Clean up temporary CVAT issues & restore CVAT job stage/state/assignee;
        # intentionally preserve VanoHub mock DB (`vanohub-e2e-pg17`) for further inspection/testing.
        for iid in list(ctx.created_issue_ids):
            with contextlib.suppress(Exception):
                cvat._request("DELETE", f"issues/{iid}")
        for jid, stg, stt, asg in saved_cvat_jobs:
            with contextlib.suppress(Exception):
                cvat.update_job(jid, stage=stg, state=stt, assignee=asg)
