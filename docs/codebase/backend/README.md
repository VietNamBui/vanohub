# Backend Comprehension Guide

The backend is a **Django 6 + Django REST Framework + PostgreSQL 17** service rooted at [`backend/`](../../../backend/). It owns organization configuration, 4-role RBAC, team capacity, workflow state transitions, QC2 frame sampling, FPY/KPI analytics, and CVAT synchronization.

---

## 1. Backend Reading Order

1. **[01 — Architecture, RBAC & Security](./01-architecture-rbac-and-security.md)** — CVAT ownership boundaries, SimpleJWT + Fernet credentials, log redaction, flat 4-role model (`PM → QC2`), 16-capability matrix, `404` project isolation, four-eyes enforcement, and row locking.
2. **[02 — Modules & Data Model](./02-modules-and-data-model.md)** — Complete ER diagram, `config/` setup, all 7 Django apps (`accounts`, `projects`, `teams`, `jobs`, `quality`, `analytics`, `cvat_integration`), constraints, URL/ViewSet catalog, and management commands.
3. **[03 — Workflows, State Machines & Analytics](./03-workflows-state-machines-and-analytics.md)** — Job & CVAT `(stage, state)` state machine, Data Queue 3×3+1 & personal workbench buckets, QC2 frame-level audits, locking/escalation/delivery, `ActivityLog`/alerts, `ObjectCountLog` delta output, and 3-level FPY (`CL01`/`CL14`).
4. **[04 — CVAT, Auto-QC & ClickHouse Integration](./04-cvat-autoqc-and-clickhouse.md)** — `CvatClient`, one-shot PAT linking, org invites, full vs quick sync & `fetched_at` race guard, outbound assignee pushes, `CvatIssue` sync, round-0 immutable FPY snapshots + `issue_envelope.py`, `cvat-auto-qc` HMAC webhooks, and ClickHouse working time.
5. **[05 — Development, Testing & Operations](./05-development-testing-and-ops.md)** — Environment variables, `seed_demo`, Ruff/Pyright/Mypy/Django test gates, production Docker/Gunicorn/`worker_loop.sh` stack, backup/demo scripts, and troubleshooting.

---

## 2. Django App Map (`backend/`)

```text
backend/
├── config/             # Settings, root URLs (/api/*, /admin/), /api/health/, exception handler, WSGI/ASGI
├── accounts/           # Custom User, RoleAssignment, Cap RBAC, ProjectScopedViewMixin, JWT last-seen, credentials, datetime/pagination
├── projects/           # Project (Org), Dataset, Batch, Delivery, Guideline, Announcement, ActivityLog, alerts, search, member_rows
├── teams/              # Team, TeamMember (1 team per user per org), capacity & workload endpoint
├── jobs/               # Job lifecycle, AnnotationSubmission, ObjectCountLog, CvatIssue, pipeline, Anno & QC1 views, history/steps
├── quality/            # ErrorCategory, Audit, AuditSample (frame QC2), ReviewError, issue_envelope parser, QC2 dashboard
├── analytics/          # No DB models — PM dashboard, leaderboard, Quality overview/people, FPY (CL01/CL14), ClickHouse working_time
└── cvat_integration/   # CvatClient, CvatAccount, org/project/task/job sync, workflow auto-advance, auto_qc, issues, fpy_snapshot, assignee, membership
```

---

## 3. Core Source Entrypoints to Open First

- **Settings & URLs:** [`backend/config/settings.py`](../../../backend/config/settings.py), [`backend/config/urls.py`](../../../backend/config/urls.py)
- **RBAC & Isolation:** [`backend/accounts/models.py`](../../../backend/accounts/models.py), [`backend/accounts/permissions.py`](../../../backend/accounts/permissions.py)
- **Core Data Models:** [`backend/projects/models.py`](../../../backend/projects/models.py), [`backend/jobs/models.py`](../../../backend/jobs/models.py), [`backend/quality/models.py`](../../../backend/quality/models.py)
- **Workflow & Sync Engine:** [`backend/cvat_integration/sync.py`](../../../backend/cvat_integration/sync.py), [`backend/cvat_integration/workflow.py`](../../../backend/cvat_integration/workflow.py), [`backend/quality/qc2.py`](../../../backend/quality/qc2.py)
- **KPI & FPY Math:** [`backend/jobs/submissions.py`](../../../backend/jobs/submissions.py), [`backend/analytics/fpy.py`](../../../backend/analytics/fpy.py), [`backend/analytics/production.py`](../../../backend/analytics/production.py)

---

## 4. Essential Backend Commands

```bash
# Start local PostgreSQL 17, migrate, seed demo org, and run API (:8000)
docker compose up -d db
uv sync --group dev
uv run python backend/manage.py migrate
uv run python backend/manage.py seed_demo
uv run python backend/manage.py runserver

# Run CI verification gates (mirrors .github/workflows/ci.yml)
uv run ruff check backend e2e
uv run ruff format --check backend e2e
uv run pyright
uv run mypy backend
uv run python backend/manage.py check
uv run python backend/manage.py makemigrations --check --dry-run
uv run python backend/manage.py test --noinput
```

See also the shared [Codebase Guide Index](../README.md) and the [Frontend Comprehension Guide](../frontend/README.md).
