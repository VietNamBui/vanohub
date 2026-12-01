---
name: verify-vanohub
description: >-
  Runs VanoHub CI-parity verification gates across backend (Ruff, Pyright,
  Django check, migrations, PostgreSQL tests), frontend (TypeScript, ESLint,
  Vite build), capability/role parity, and live multi-role browser checks. Use
  before finishing backend, frontend, or cross-stack changes.
---

# Verify VanoHub

Run the checks matching the scope of your changes before concluding work.

## 1. Contract Parity Check (Cross-Stack Changes)

When capabilities, roles, or routes changed, verify exact alignment between:

- `backend/accounts/permissions.py` (`Cap`) ↔ `frontend/src/shared/types/capabilities.ts` (`Capability`)
- `backend/accounts/models.py` (`Role`) + `backend/projects/views.py` (`GRANTABLE_ROLES`) ↔ `frontend/src/shared/types/roles.ts`
- `backend/*/views.py` (`required_capabilities`) ↔ `frontend/src/app/router.tsx` (`guarded(...)`)

## 2. Backend Gates (Requires PostgreSQL 17 Running)

Ensure PostgreSQL 17 is up (`docker compose up -d db`), then run from the repository root (`uv run`; or `cd backend && pipenv run ...` if `.venv` is still Pipenv-managed):

```bash
uv run ruff check backend e2e && uv run ruff format --check backend e2e && uv run pyright && uv run python backend/manage.py check && uv run python backend/manage.py makemigrations --check --dry-run && uv run pytest -n auto --cov=quality --cov=cvat_integration --cov=jobs --cov-branch --cov-report=term-missing --cov-fail-under=75
```

All 5 steps must exit `0` with zero pending migrations and zero test failures.

## 3. Frontend Gates

Run from `frontend/`:

```bash
cd frontend && npm test && npx tsc -b --noEmit && npm run format:check && npm run lint && npm run build
```

## 4. Playwright 4-Role E2E & Live Browser Verification

Run the automated 4-role Playwright suite from repo root (`uv sync --group dev --group e2e` + `uv run playwright install --with-deps chromium` once):

```bash
uv run pytest e2e -n 0 -v
```

For views outside the `e2e/` suite, verify against running local dev servers (`:8000` and `:5173`) using the `browser` subagent (`/browser`):

1. Seed demo accounts if needed: `uv run python backend/manage.py seed_demo`.
2. Exercise affected screens under the relevant roles (`PM`, `QC2`, `QC1`, `Annotator`).
3. Confirm zero uncaught console errors, expected capability gating, and proper `404` / error toast handling.
