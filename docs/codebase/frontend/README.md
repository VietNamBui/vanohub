# Frontend Comprehension Guide

The frontend is a **React 19 + TypeScript 6 + Vite 8 + Tailwind CSS 4 + Untitled UI (React Aria)** single-page application rooted at [`frontend/src/`](../../../frontend/src/).

---

## 1. Frontend Reading Order

1. **[01 — Architecture, Routing & Auth](./01-architecture-routing-and-auth.md)** — Stack overview, `main.tsx` → `App.tsx` bootstrap, `AuthProvider` lifecycle, Axios single-flight 401 refresh, `MainLayout` vs `ProjectLayout`, `Sidebar`/`Header` chrome, and the complete capability-guarded route table & legacy redirects.
2. **[02 — Hooks, State & UI System](./02-hooks-state-and-ui-system.md)** — `useRequest` (keyed fetching + `refreshMs`/visibility polling), `useAction`, global `toast`/`Toaster`, DRF error normalization, URL-driven state & keyed-reset patterns, `Cap`/`Role` parity with backend, CVAT deep-linking, and the 3 UI component layers (`@/components/`, `shared/ui/`, `shared/components/`).
3. **[03 — Feature Modules & User Flows](./03-feature-modules-and-user-flows.md)** — Module-by-module walkthrough of PM workspaces (`dashboard`, `data`, `people`, `quality`, `config`), worker workbenches (`anno`, `qc1`, `qc2`, `guides`, `settings`), and shared/carried-over files (`jobs`, `teams`, `cvat`, `layouts/`).
4. **[04 — Development, Testing & Build](./04-development-testing-and-build.md)** — Local setup & `.env`, `tsconfig.app.json` & custom ESLint Tailwind v4 canonicalization plugin, Vitest unit tests, Playwright 4-role E2E suite, Vite production build, Nginx SPA serving, and frontend troubleshooting.

---

## 2. Frontend Directory Map (`frontend/src/`)

```text
frontend/src/
├── main.tsx               # Sets dayjs('vi') locale, imports CSS, mounts <App /> + <Toaster />
├── App.tsx                # Wraps <RouterProvider router={router} /> inside <AuthProvider>
├── app/router.tsx         # Complete route table, RequireAuth / RequireCap guards, moved() legacy redirects
├── components/            # Untitled UI CLI primitives (React Aria Components, imported via '@/components/...')
├── features/              # Domain feature modules:
│   ├── auth/              # LoginPage, AuthProvider, RequireAuth, ChangePasswordDialog, lastUser
│   ├── projects/          # ProjectLayout, ProjectContext, RequireCap, HomeRedirect, ProjectListPage, AnnouncementsPage
│   ├── shell/             # Sidebar, Header (OrgSwitcher, SearchBox, AlertsBell, UserMenu), KpiCard
│   ├── dashboard/         # PM DashboardPage, DataQueueBoard, PipelineDrawer, Object LeaderboardCard
│   ├── data/              # ProjectsPage (Datasets), TasksPage (Batches), JobsPage, JobDrawer, Assign/Deliver/Task dialogs
│   ├── people/            # MembersPage, TeamBoardPage, MemberDrawer, PersonHoverCard, TeamEditDialog, dialogs
│   ├── quality/           # QualityOverviewPage, QualityPeoplePage, AuditListPage, AuditDetailPage, CreateAuditDialog, AuditStrategyPage
│   ├── config/            # ConfigPages (General, KPI, Audit, Errors, CVAT Integration) & personal SettingsPage
│   ├── anno/              # AnnoDashboardPage, MyJobsPage, MyJobsTable, AnnoJobDrawer (Auto-QC & issues), useObjectUnit
│   ├── qc1/               # Qc1DashboardPage, Qc1QueuePage, Qc1JobDrawer (CVAT-driven review)
│   ├── qc2/               # Qc2DashboardPage, Qc2AuditsPage, Qc2AuditPage (sampled frame grid + markFrame)
│   ├── guides/            # GuidelinesPage (versioned Markdown section reader & editor)
│   ├── jobs/              # Shared Job/JobDetail/JobStep types, status labels/colors, JobStatusBadge
│   ├── teams/             # Shared Team API/types, MemberPasswordCell (used by people/)
│   └── cvat/              # CvatLink API helper used by SettingsPage (legacy CvatLinkPage redirects to settings)
├── layouts/               # MainLayout (pre-org top bar) + unmounted shell utilities (QuickSearchModal, SupportCenterDrawer)
├── shared/                # Axios apiClient, tokenStorage, errors, useRequest/useAction/useElementSize, capabilities/roles, cvat URL utils, shared UI/charts/widgets
├── styles/                # Tailwind v4 globals.css, theme.css, typography.css
└── utils/                 # cx() class merger, is-react-component
```

---

## 3. Core Source Entrypoints to Open First

- **Bootstrap & Router:** [`frontend/src/main.tsx`](../../../frontend/src/main.tsx), [`frontend/src/App.tsx`](../../../frontend/src/App.tsx), [`frontend/src/app/router.tsx`](../../../frontend/src/app/router.tsx)
- **Auth & API Layer:** [`frontend/src/features/auth/AuthProvider.tsx`](../../../frontend/src/features/auth/AuthProvider.tsx), [`frontend/src/shared/api/client.ts`](../../../frontend/src/shared/api/client.ts), [`frontend/src/shared/api/errors.ts`](../../../frontend/src/shared/api/errors.ts)
- **Organization Shell:** [`frontend/src/features/projects/ProjectLayout.tsx`](../../../frontend/src/features/projects/ProjectLayout.tsx), [`frontend/src/features/projects/RequireCap.tsx`](../../../frontend/src/features/projects/RequireCap.tsx), [`frontend/src/features/shell/Sidebar.tsx`](../../../frontend/src/features/shell/Sidebar.tsx)
- **Hooks & Design System:** [`frontend/src/shared/hooks/useRequest.ts`](../../../frontend/src/shared/hooks/useRequest.ts), [`frontend/src/shared/hooks/useAction.ts`](../../../frontend/src/shared/hooks/useAction.ts), [`frontend/src/shared/ui/primitives.tsx`](../../../frontend/src/shared/ui/primitives.tsx)

---

## 4. Essential Frontend Commands

```bash
cd frontend
npm ci
npm run dev                  # Vite dev server on :5173 (expects backend on :8000)

# Verification gates (mirrors .github/workflows/ci.yml)
npx tsc -b --noEmit          # TypeScript project-reference check
npm run format:check         # Prettier check
npm run lint                 # ESLint (--max-warnings=0, includes Tailwind v4 canonical check)
npm test                     # Vitest unit tests
npm run build                # tsc -b && vite build
```

See also the shared [Codebase Guide Index](../README.md) and the [Backend Comprehension Guide](../backend/README.md).
