# 01 — Frontend Architecture, Routing & Auth

This document covers the frontend application bootstrap, JWT session lifecycle, Axios interceptors, outer/inner layout shells, sidebar/header behavior, and the complete capability-guarded route table.

---

## 1. Tech Stack & Application Bootstrap

- **Core:** React `19.3`, TypeScript `~6.0`, React Router `8.5`, Axios `1.21`, Tailwind CSS `4.3` (`@tailwindcss/vite`), React Aria Components `1.22`, `@untitledui/icons`.
- **UI Migration Status:** Live shells, pages, and dialogs use Untitled UI (`@/components/...`) and VanoHub wrappers (`shared/ui/primitives.tsx`). There are **`0`** live `antd` or `@ant-design` imports inside [`frontend/src/`](../../../frontend/src/) (though `antd` remains listed in [`frontend/package.json`](../../../frontend/package.json)).
- **Entry chain:**
  1. [`frontend/src/main.tsx`](../../../frontend/src/main.tsx) sets `dayjs.locale('vi')`, imports CSS (`index.css`, `styles/globals.css`), and mounts `<App />` alongside the global `<Toaster />`.
  2. [`frontend/src/App.tsx`](../../../frontend/src/App.tsx) wraps `<RouterProvider router={router} />` in `<AuthProvider>`.

---

## 2. Authentication & Axios HTTP Lifecycle

### Auth State Machine ([`frontend/src/features/auth/AuthProvider.tsx`](../../../frontend/src/features/auth/AuthProvider.tsx))
- Exposes `{ status, user, login, logout, refreshUser }` via `useAuth()`. `status` is `'checking' | 'authenticated' | 'anonymous'`.
- **Startup hydration:** Reads `tokenStorage.getAccess()` from `localStorage` (`vanohub.access`, `vanohub.refresh` in [`shared/api/tokenStorage.ts`](../../../frontend/src/shared/api/tokenStorage.ts)). If present, starts as `'checking'` and fetches `GET /api/auth/me/`, transitioning to `'authenticated'` (calling `rememberUser(me.id)`) or clearing tokens on error.
- **Session expiry callback:** Registers `setSessionExpiredHandler` with `apiClient` so an unrecoverable 401 refresh resets `user = null` and `status = 'anonymous'`, causing `RequireAuth` to redirect to `/login`.
- **Same-user vs account-switch redirect ([`LoginPage.tsx`](../../../frontend/src/features/auth/LoginPage.tsx)):** Reads `previousUser` via `readLastUser()` before login. If the same user re-authenticates after session timeout, redirects back to `location.state.from`; if a different account logs in, navigates to `/` so `HomeRedirect` picks the new user's workspace.

### Axios Interceptors ([`frontend/src/shared/api/client.ts`](../../../frontend/src/shared/api/client.ts))
- **`apiClient`** configures `baseURL: import.meta.env.VITE_API_BASE_URL` (local dev: `http://127.0.0.1:8000/api`; prod Docker build: `/api`).
- **Request interceptor:** Attaches `Authorization: Bearer <access>` from `tokenStorage.getAccess()`.
- **Response interceptor (single-flight 401 refresh):**
  1. Ignores non-401 errors, retried requests (`config._retried`), and `/auth/token*` URLs.
  2. Shares a module-level `refreshing: Promise<string> | null` across concurrent 401 failures so only **one** `POST /auth/token/refresh/` request is sent (using bare `axios` to bypass interceptors).
  3. Saves the new access token, retries each queued request once with the refreshed header, or clears storage and invokes `onSessionExpired()` on refresh failure.

---

## 3. Shells, Navigation Chrome & Contexts

```mermaid
flowchart TB
    Router["createBrowserRouter (app/router.tsx)"]
    Login["/login -> LoginPage"]
    ReqAuth["RequireAuth (auth/RequireAuth.tsx)"]

    subgraph PreOrg["MainLayout (layouts/MainLayout.tsx)"]
        Home["/ -> HomeRedirect (last visited org or first org)"]
        OrgList["/projects -> ProjectListPage (+ Sync orgs from CVAT)"]
    end

    subgraph InOrg["ProjectLayout (/projects/:projectId)"]
        FetchProj["GET /api/projects/:projectId/ -> ProjectContext (project, can, reload)"]
        Shell["Header (OrgSwitcher, SearchBox, AlertsBell, UserMenu) + Sidebar (+ KpiCard)"]
        IndexRedir["Index -> ProjectIndexRedirect (PM -> dashboard | QC2 | QC1 | Anno | guidelines)"]
        GuardedPages["RequireCap -> Feature Pages"]
        FetchProj --> Shell --> IndexRedir & GuardedPages
    end

    Router --> Login
    Router --> ReqAuth --> PreOrg & InOrg
```

### `MainLayout` vs `ProjectLayout`
- **`MainLayout` ([`frontend/src/layouts/MainLayout.tsx`](../../../frontend/src/layouts/MainLayout.tsx)):** Minimal top-bar shell for `/projects` (and `/` redirect). Displays `ProjectSwitcher` when matching `/projects/:projectId/*`, `NotificationBell`, `HeaderRoles`, and user dropdown.
- **`ProjectLayout` ([`frontend/src/features/projects/ProjectLayout.tsx`](../../../frontend/src/features/projects/ProjectLayout.tsx)):** Fixed-viewport (`h-screen`) organization workspace:
  - Fetches `GET /api/projects/:projectId/` via `useRequest('project:' + projectId, ...)` and exposes `{ project, projectId, can, reload }` through `ProjectContext` (`useProject()`).
  - Translates backend `404` (`getErrorKind(error) === 'not_found'`) into an isolation-safe error box (`"Không tìm thấy organization hoặc bạn không có quyền truy cập."`).
  - Persists `setLastProjectId(project.id)` so subsequent visits to `/` open the last accessible organization.
  - Scrolls `<main>` back to `top: 0` on `pathname` changes (preserving scroll when only query params like `?job=` change) and keys the outlet container by `key={pathname}` for page-entry animation.
  - Persists sidebar collapse state in `localStorage` (`vanohub.sidebar.collapsed`).

### `Sidebar`, `KpiCard` & `Header` ([`frontend/src/features/shell/`](../../../frontend/src/features/shell/))
- **[`Sidebar.tsx`](../../../frontend/src/features/shell/Sidebar.tsx):** Filters groups/leaves by `can(cap)` and `hideFor`:
  - `hideFor: 'view_dashboard'` prevents PMs from seeing duplicate worker dashboards (`qc2/dashboard`, `qc1/dashboard`, `anno/dashboard`), and `hideFor: 'manage_audits'` hides worker `qc2/audits` and `guidelines` entries when PM already manages audits/config.
  - Multi-role non-PM users see disambiguated labels (`"Dashboard QC2"`, `"Dashboard QC1"`, `"Dashboard Anno"`).
  - Accordion keeps at most one collapsible group expanded (`Dữ liệu`, `Nhân sự`, `Chất lượng`, `Cấu hình`).
  - Renders **[`KpiCard.tsx`](../../../frontend/src/features/shell/KpiCard.tsx)** at the bottom for non-PM workers using their highest-priority position (`qc2 > qc1 > anno`), auto-refreshing every 30s (`ANNO_REFRESH_MS`).
- **[`Header.tsx`](../../../frontend/src/features/shell/Header.tsx):**
  - `OrgSwitcher`: lists accessible orgs and links to `config/general`.
  - `SearchBox`: debounced 250ms search (`GET .../search/?q=`). PMs see `projects`, `tasks`, `jobs`, `members`; workers see only their own `jobs` linking into their workbench (`anno/jobs`, `qc1/queue`, `qc2/audits`).
  - `AlertsBell`: keyed by `key={projectId}` so organization switches reset bell state; polls `GET .../alerts/` and tracks read alert `key`s in `localStorage`.
  - `UserMenu`: shows current org roles/caps summary, links to profile/password/CVAT link, and triggers logout.

---

## 4. Capability-Guarded Route Table ([`frontend/src/app/router.tsx`](../../../frontend/src/app/router.tsx))

### Default Entry Redirect (`ProjectIndexRedirect` in [`RequireCap.tsx`](../../../frontend/src/features/projects/RequireCap.tsx))
When visiting `/projects/:projectId`, redirects in strict priority order:
1. `view_dashboard` → `dashboard`
2. `perform_audit` → `qc2/dashboard`
3. `review_qc1` → `qc1/dashboard`
4. `annotate` → `anno/dashboard`
5. Fallback → `guidelines`

### Active Routes under `/projects/:projectId/`
`RequireCap` is a UI-only guard (rendering `<StateView kind="forbidden" />` when `can(cap)` fails); the backend enforces the exact same capabilities on every API call.

| Route Path | Capability (`RequireCap`) | Page Component |
| --- | --- | --- |
| `dashboard` | `view_dashboard` | `features/dashboard/DashboardPage` |
| `anno/dashboard` | `annotate` | `features/anno/AnnoDashboardPage` |
| `anno/jobs` | `annotate` | `features/anno/MyJobsPage` |
| `qc1/dashboard` | `review_qc1` | `features/qc1/Qc1DashboardPage` |
| `qc1/queue` | `review_qc1` | `features/qc1/Qc1QueuePage` |
| `qc2/dashboard` | `perform_audit` | `features/qc2/Qc2DashboardPage` |
| `qc2/audits` | `perform_audit` | `features/qc2/Qc2AuditsPage` |
| `qc2/audits/:auditId` | `perform_audit` | `features/qc2/Qc2AuditPage` |
| `data/projects` | `view_jobs` | `features/data/pages/ProjectsPage` |
| `data/tasks` | `view_jobs` | `features/data/pages/TasksPage` |
| `data/jobs` | `view_jobs` | `features/data/pages/JobsPage` |
| `people/members` | `manage_team` | `features/people/pages/MembersPage` |
| `people/teams` | `manage_team` | `features/people/pages/TeamBoardPage` |
| `quality/overview` | `manage_audits` \| `view_dashboard` | `features/quality/ops/QualityPages` (`QualityOverviewPage`) |
| `quality/people` | `manage_audits` \| `view_dashboard` | `features/quality/ops/QualityPages` (`QualityPeoplePage`) |
| `quality/audits` | `manage_audits` | `features/quality/ops/QualityPages` (`AuditListPage`) |
| `quality/audits/:auditId` | `manage_audits` | `features/quality/ops/QualityPages` (`AuditDetailPage`) |
| `qc2/strategy` | `manage_audits` | `features/quality/qc2/AuditStrategyPage` |
| `guidelines` | `view_guidelines` | `features/guides/GuidelinesPage` |
| `announcements` | `view_project` | `features/projects/pages/AnnouncementsPage` |
| `config/general` | `manage_settings` | `features/config/ConfigPages` (`GeneralPage`) |
| `config/kpi` | `manage_settings` | `features/config/ConfigPages` (`KpiPage`) |
| `config/audit` | `manage_settings` | `features/config/ConfigPages` (`AuditConfigPage`) |
| `config/errors` | `manage_quality_catalog` | `features/config/ConfigPages` (`ErrorRulesPage`) |
| `config/cvat` | `manage_team` | `features/config/ConfigPages` (`CvatIntegrationPage`) |
| `settings` | `view_project` | `features/config/SettingsPage` |

### Legacy Redirects (`moved()`)
Bookmarks and older routes automatically `<Navigate replace />` to their current locations:
- `overview → dashboard`, `queue` / `data/queue` / `data/backlog` → `dashboard`
- `datasets → data/projects`, `batches → data/tasks`, `jobs → data/jobs`
- `teams` / `teams/:teamId` / `team-ranking` → `people/teams`
- `cvat-link → settings`, `audits → quality/audits`, `qc2/work → qc2/audits`
- Unmatched paths (`*`) render `<StateView kind="empty" title="Không tìm thấy trang" />`.
