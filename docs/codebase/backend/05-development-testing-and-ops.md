# 05 — Backend Development, Testing & Operations

This guide covers backend setup, environment variables, tests, CI gates, Docker/worker deployment, backup/demo scripts, and operational troubleshooting.

---

## 1. Local Backend Setup & Demo Seeding

### Quickstart
```bash
# 1. Start PostgreSQL 17 (:5432)
docker compose up -d db

# 2. Configure backend/.env (generate SECRET_KEY with secrets.token_urlsafe(50))
cp backend/.env.example backend/.env

# 3. Install dependencies, apply migrations, optionally seed demo data, and run (:8000)
uv sync --group dev
uv run python backend/manage.py migrate
uv run python backend/manage.py seed_demo      # requires DJANGO_DEBUG=True
uv run python backend/manage.py runserver
```

### Demo Seed (`manage.py seed_demo`)
Available only when `DJANGO_DEBUG=True`. Flags: `--reset` (wipes and recreates demo data) and `--pm <username>` (grants PM role on the demo org).
- **Organization:** `[DEMO] Robotaxi 3D Cuboid` (`sampling_rate=30`, `max_rework_rounds=2`, `Team A`/`Team B`, 2 datasets, 3 batches `B01`/`B02`/`N01`, 4 error categories, 1 guideline).
- **Seeded accounts (password `Demo@12345`):** `pm_demo` (`PM`), `qc2_demo` (`QC2`), `qc1_demo` (`QC1` + `Annotator`), `ann1_demo`..`ann4_demo` (`Annotator`).

---

## 2. Environment Variables (`backend/.env`)

Read in [`backend/config/settings.py`](../../../backend/config/settings.py) (template at [`backend/.env.example`](../../../backend/.env.example)):

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `DJANGO_SECRET_KEY` | Yes | — | Django signing key + Fernet derivation seed for `initial_password_encrypted` |
| `DJANGO_DEBUG` | No | `False` | `"true"` enables debug mode and `seed_demo` |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | Yes | — | PostgreSQL 17 credentials |
| `POSTGRES_HOST`, `POSTGRES_PORT` | No | `localhost`, `5432` | PostgreSQL connection target |
| `CORS_ALLOWED_ORIGINS` | No | `http://localhost:5173,http://127.0.0.1:5173` | Allowed SPA origins |
| `CVAT_URL` | No | `""` | Backend-to-CVAT REST base URL (blank disables outbound CVAT calls) |
| `CVAT_PUBLIC_URL` | No | `CVAT_URL` | Browser-facing CVAT URL used for deep-links |
| `CVAT_HOST_HEADER` | No | `""` | Optional `Host` header (e.g. `localhost:8080` when calling `127.0.0.1:8080` via Traefik/WSL) |
| `CVAT_ACCESS_TOKEN` | No* | `""` | System CVAT PAT (`Bearer`); *token or username+password needed when `CVAT_URL` is set* |
| `CVAT_USERNAME`, `CVAT_PASSWORD` | No* | `""` | Fallback Basic Auth for CVAT system account |
| `AUTO_QC_URL` | No | `""` | Optional `cvat-auto-qc` service URL |
| `AUTO_QC_SECRET` | No | `""` | HMAC-SHA256 shared secret for `X-Signature-256` on `POST /webhook` |
| `AUTO_QC_BOT` | No | `qc_bot` | CVAT username identifying automated `[AUTO-QC]` issues |
| `AUTO_QC_TIMEOUT_MINUTES` | No | `10` | Timeout before stalled Auto-QC jobs fall through to QC1 |
| `CLICKHOUSE_URL` | No | `""` | Optional read-only ClickHouse HTTP endpoint for `send:working_time` speed KPIs |
| `CLICKHOUSE_DB`, `CLICKHOUSE_USER`, `CLICKHOUSE_PASSWORD` | No | `cvat`, `""`, `""` | ClickHouse database & read-only credentials |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS` | No | Console (`587`, `1`) | Django 6.1 `MAILERS` SMTP config for CVAT reminders & `send_alert_emails` |
| `DEFAULT_FROM_EMAIL` | No | `VanoHub <no-reply@vanohub.local>` | Outgoing email sender header |
| `FRONTEND_URL` | No | `http://localhost:5173` | Base URL embedded in notification/reminder emails |
| `DJANGO_LOG_LEVEL`, `DJANGO_FRAMEWORK_LOG_LEVEL` | No | `INFO`, `WARNING` | Console log verbosity (filtered through `SecretRedactionFilter`) |

---

## 3. Testing & CI Verification Gates

### Authoritative CI Gates ([`.github/workflows/ci.yml`](../../../.github/workflows/ci.yml))
Executed against PostgreSQL 17 and Python 3.14 (`uv`):

```bash
uv run ruff check backend e2e
uv run ruff format --check backend e2e
uv run pyright
uv run mypy backend
uv run python backend/manage.py check
uv run python backend/manage.py makemigrations --check --dry-run
uv run python backend/manage.py test --noinput
```

### Tooling & Test Configuration ([`pyproject.toml`](../../../pyproject.toml))
- **Ruff:** `line-length = 120`, rules `E`, `F`, `I`, `UP`, `B`, `SIM`, `PERF` (excluding `migrations`).
- **Pyright & Mypy:** `pyright` runs in `standard` mode; `mypy` runs with `mypy_django_plugin` and `mypy_drf_plugin` (`django-stubs` + `djangorestframework-stubs`).
- **Django / Pytest tests (`backend/*/tests.py`, `config/test_health.py`, `projects/test_config_interactions.py`, `quality/test_issue_envelope.py`):**
  - CI runs `manage.py test --noinput`.
  - `pyproject.toml` also configures `pytest` (`DJANGO_SETTINGS_MODULE = "config.settings"`, `-n auto`, branch coverage).
  - Under `manage.py test`, `CVAT_URL`, `AUTO_QC_URL`, and `CLICKHOUSE_URL` are forced empty, and `PASSWORD_HASHERS` switches to `MD5PasswordHasher`.

---

## 4. Production Deployment & Operational Scripts

### Docker Services ([`docker-compose.prod.yml`](../../../docker-compose.prod.yml))
- **`db` (`postgres:17`):** Persistent `pgdata` volume with `pg_isready` healthcheck.
- **`backend` ([`Dockerfile`](../../../Dockerfile)):** Non-root `vanohub` user on `python:3.14-slim` + `uv`, runs `migrate --noinput` and `collectstatic --noinput`, then serves `config.wsgi:application` via Gunicorn (`:8000`, `GUNICORN_WORKERS=3`, 120s timeout), healthchecked on `/api/health/`.
- **`worker` ([`deploy/worker_loop.sh`](../../../deploy/worker_loop.sh)):** Same image running a SIGTERM-safe loop touching `/tmp/worker_heartbeat` (healthchecked `< 600s`) and executing `python backend/manage.py sync_cvat` every `CVAT_SYNC_INTERVAL_SECONDS` (`300s`, with `CVAT_SYNC_COUNT_OBJECTS=true` in compose). `OUTBOX_INTERVAL_SECONDS` (`10s`) controls loop sleep cadence.

> **Deployment Check:** [`backend/config/settings.py`](../../../backend/config/settings.py) defaults `ALLOWED_HOSTS = []`. Configure `ALLOWED_HOSTS` and proxy/HTTPS headers before production deployment (see [`docs/operations/security-and-verification.md`](../../operations/security-and-verification.md)).

### Management Commands & Shell Scripts
- `uv run python backend/manage.py sync_cvat [--count-objects]` — syncs all CVAT organizations, projects, tasks, jobs, issues, and assignees.
- `uv run python backend/manage.py send_alert_emails` — sends deduplicated PM email alerts (run via cron/scheduler).
- **[`scripts/backup_pg.sh`](../../../scripts/backup_pg.sh):** Runs `pg_dump -Fc`, validates integrity with `pg_restore --list`, enforces `umask 077`, supports `USE_DOCKER_COMPOSE=true`, and rotates dumps older than `RETENTION_DAYS` (`14`).
- **[`scripts/demo_day.sh`](../../../scripts/demo_day.sh):** Manages the full single-host local stack (`start`, `stop`, `restart`, `status`, `logs`, `snapshot`, `restore`).

---

## 5. Backend Troubleshooting

| Symptom | Root Cause | Resolution |
| --- | --- | --- |
| **`404` on `/api/projects/{id}/...`** | Intentional `ProjectScopedViewMixin` isolation when the user lacks membership in that org. | Verify `RoleAssignment` exists for `(user, project)` or re-run CVAT org sync after linking. |
| **CVAT shows `"Could not open a new issue"` or hides jobs** | User is not a member of the CVAT org (commonly missing email on CVAT profile, blocking `invite_to_org`). | Set email in CVAT Profile, then re-sync or invite manually in CVAT (`membership.py`). |
| **CVAT calls hang on Windows + Docker Desktop** | `localhost` resolves to IPv6 `::1` via WSL. | Set `CVAT_URL=http://127.0.0.1:8080` and `CVAT_HOST_HEADER=localhost:8080` in `backend/.env`. |
| **Migration history conflict after switching from `annotator-qclv1`** | Both branches share migration numbers with diverging graphs ([`docs/deferred-annotator-qclv1.md`](../../deferred-annotator-qclv1.md)). | Drop/recreate local dev DB and run `uv run python backend/manage.py migrate` on `main`. |
| **Initial password status is `"unreadable"`** | `DJANGO_SECRET_KEY` changed since Fernet encryption (`accounts/credentials.py`). | PM triggers `POST .../members/{uid}/reset-password/` to generate a new temporary password. |
