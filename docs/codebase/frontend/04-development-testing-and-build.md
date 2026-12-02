# 04 — Frontend Development, Testing & Build

This guide covers local frontend setup, environment variables, TypeScript/ESLint/Prettier configuration, Vitest unit tests, Playwright E2E tests, Vite production builds, Nginx serving, and troubleshooting.

---

## 1. Local Setup & Environment Variables

### Quickstart
```bash
cd frontend
cp .env.example .env    # VITE_API_BASE_URL=http://127.0.0.1:8000/api
npm ci
npm run dev             # Starts Vite dev server on http://localhost:5173
```

### Environment Variables ([`frontend/.env.example`](../../../frontend/.env.example))
- **`VITE_API_BASE_URL`:** Public API prefix baked into the JS bundle at build time (`http://127.0.0.1:8000/api` for local dev; `/api` in [`frontend/Dockerfile`](../../../frontend/Dockerfile) behind Nginx). Never place secrets in `VITE_*` variables because Vite embeds them into client code.

---

## 2. TypeScript, ESLint & Prettier Configuration

### TypeScript ([`frontend/tsconfig.json`](../../../frontend/tsconfig.json), [`frontend/tsconfig.app.json`](../../../frontend/tsconfig.app.json))
- Project references split app code (`tsconfig.app.json`) and Vite/build scripts (`tsconfig.node.json`).
- Enforces `target: "es2023"`, `verbatimModuleSyntax: true`, `noUnusedLocals: true`, `noUnusedParameters: true`, `erasableSyntaxOnly: true`, and `paths: { "@/*": ["./src/*"] }`.

### ESLint ([`frontend/eslint.config.js`](../../../frontend/eslint.config.js))
- Zero warnings permitted (`eslint . --max-warnings=0`).
- Extends `@eslint/js`, `typescript-eslint`, `eslint-plugin-react-hooks`, and `eslint-plugin-react-refresh`.
- **Custom Tailwind v4 canonicalization plugin (`local/prefer-tailwind-canonical`):** Loads `src/styles/globals.css` with `@tailwindcss/node` (`__unstable__loadDesignSystem`) and fails lint if non-canonical arbitrary classes are written in `src/**/*.{ts,tsx}` (excluding `src/components/**` and `*.test.{ts,tsx}`).
- Relaxes `react-refresh/only-export-components` and `_`-prefixed unused variables inside `src/components/**` so CLI-generated Untitled UI files stay unmodified.

---

## 3. Testing & CI Verification Gates

### Authoritative CI Gates ([`.github/workflows/ci.yml`](../../../.github/workflows/ci.yml))
Executed inside `frontend/` on Node `20`:

```bash
cd frontend
npx tsc -b --noEmit
npm run format:check
npm run lint                  # eslint . --max-warnings=0
npm test                      # vitest run --maxWorkers=100%
npm run build                 # tsc -b && vite build
```

### Unit Tests (Vitest)
All unit tests run via `npm test`:
- [`shared/api/errors.test.ts`](../../../frontend/src/shared/api/errors.test.ts) — DRF payload extraction & `ErrorKind` mapping.
- [`shared/api/tokenStorage.test.ts`](../../../frontend/src/shared/api/tokenStorage.test.ts) — `localStorage` access/refresh token persistence and resilience.
- [`shared/ui/format.test.ts`](../../../frontend/src/shared/ui/format.test.ts) — date/time/number/initials formatters.
- [`shared/utils/cvat.test.ts`](../../../frontend/src/shared/utils/cvat.test.ts) — `cvatFrameUrl`, `appendCvatOrg`, `cvatProjectUrl`, `cvatTaskUrl`.
- [`features/data/SyncCvatJobsButton.test.tsx`](../../../frontend/src/features/data/SyncCvatJobsButton.test.tsx) — sync button behavior & feedback.
- [`features/projects/projects.test.ts`](../../../frontend/src/features/projects/projects.test.ts) — project helper logic.
- [`features/shell/KpiCard.test.tsx`](../../../frontend/src/features/shell/KpiCard.test.tsx) — sidebar `KpiCard` rendering and calculation.

### Playwright End-to-End Suite ([`e2e/`](../../../e2e/))
Not yet enabled in CI; runs against a live Django + Vite stack managed by [`e2e/conftest.py`](../../../e2e/conftest.py):

```bash
uv sync --group dev --group e2e
uv run pytest e2e -n 0 -v
```

- [`e2e/test_roles_and_workflow.py`](../../../e2e/test_roles_and_workflow.py) — tests `MainLayout`, `ProjectListPage`, `AnnouncementsPage`, 404 `StateView`, `PM -> QC2` implied access, `ConfigPages` & `qc2/audits` route guards, and `Qc2AuditPage` frame marking.
- [`e2e/test_mvp_p1_flows.py`](../../../e2e/test_mvp_p1_flows.py) — tests P1 PM workflows (`DeliverDialog` on `JobsPage`, `MemberDrawer` + member removal, `ConfigPages`, `TasksPage` → `JobDrawer`).

---

## 4. Production Build & Nginx SPA Serving

### Vite Build ([`frontend/vite.config.ts`](../../../frontend/vite.config.ts))
- `@` alias resolves to `./src`.
- `build.sourcemap = false`; `rolldownOptions.output.minify.compress` strips all `console.*` (`dropConsole: true`) and `debugger` statements (`dropDebugger: true`).

### Docker + Nginx ([`frontend/Dockerfile`](../../../frontend/Dockerfile), [`deploy/nginx.conf`](../../../deploy/nginx.conf))
1. **Builder stage (`node:24-slim`):** Installs packages with `npm ci`, sets `VITE_API_BASE_URL=/api`, and runs `npm run build` (`dist/`).
2. **Runtime stage (`nginx:1.27-alpine`):** Serves `/usr/share/nginx/html` on port `80`:
   - `try_files $uri $uri/ /index.html` enables HTML5 client-side routing (`createBrowserRouter`).
   - `/index.html` is served with `Cache-Control: no-store` so browser reloads always pick up new hashed JS/CSS chunks.
   - `/api/` and `/admin/` proxy to `http://backend:8000`; `/static/` serves Django static assets from a read-only Docker volume (`expires 7d`, `immutable`).
   - Security headers applied (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`).

---

## 5. Frontend Troubleshooting

| Symptom | Root Cause | Resolution |
| --- | --- | --- |
| **ESLint fails with `local/prefer-tailwind-canonical`** | A Tailwind arbitrary utility (e.g. `w-[16px]` or `text-[14px]`) has a shorter Tailwind v4 canonical form. | Run `npx eslint --fix .` inside `frontend/` or use the canonical class name suggested by ESLint. |
| **Drawer or page looks stale right after completing a job on CVAT** | Background polling (`refreshMs: 30_000`) waits up to 30s or tab visibility change, and backend `sync_if_stale` debounces quick syncs for `3s`. | Refocus the browser tab or click **"Đồng bộ CVAT"** (`SyncCvatJobsButton`). |
| **User sees `"Bạn không có quyền xem trang này"` (`forbidden`)** | `RequireCap` matched a missing capability for that user's effective roles in the current org. | Check `project.my_capabilities` from `/api/projects/{id}/` vs `router.tsx` `guarded(...)`. |
| **API calls hit wrong host in production build** | `VITE_API_BASE_URL` is embedded at **build time**, not runtime. | Rebuild the frontend bundle with the target `VITE_API_BASE_URL` (`/api` behind Nginx). |
