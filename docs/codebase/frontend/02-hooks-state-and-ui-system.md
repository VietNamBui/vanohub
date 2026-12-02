# 02 — Frontend Hooks, State Conventions & UI System

This document describes the reusable hooks, error/toast handling, state-management idioms, backend RBAC parity files, CVAT URL utilities, and component hierarchy in [`frontend/src/`](../../../frontend/src/).

---

## 1. Core Custom Hooks (`frontend/src/shared/hooks/`)

### `useRequest<T>` ([`useRequest.ts`](../../../frontend/src/shared/hooks/useRequest.ts))
Standard read hook used instead of raw `useEffect` + `useState` fetches:
- **Signature:** `useRequest<T>(key: string, request: () => Promise<T>, options?: { refreshMs?: number })` → `{ isLoading, data, error, retry }`.
- **Race-condition safety:** Tracks `requestKey = "${key}#${attempt}"` and discards responses when `ignore` is set or `result?.key !== requestKey`.
- **Fresh callbacks without re-fetching:** Wraps `request` in React 19's `useEffectEvent`, so callers can pass inline arrow functions without needing `useCallback` or worrying about dependency churn.
- **Silent background & tab-focus refresh (`refreshMs`):**
  - When `refreshMs` is set (e.g., `30_000` in Anno, QC1, and QC2 views + `KpiCard`), runs a `setInterval` and listens to `document` `visibilitychange` (skipping hidden tabs).
  - Keeps previously loaded `data` visible without flashing `<Loading />` and silently ignores transient errors during background polling.

### `useAction()` ([`useAction.ts`](../../../frontend/src/shared/hooks/useAction.ts))
Standard write/mutation wrapper:
- Returns `{ run, pending }`.
- `run(action, successMessage?)` toggles `pending`, invokes `toast.success(successMessage)` on success (if supplied), and catches errors to show `toast.error('Chưa lưu được', getErrorMessage(error))` — surfacing backend validation/four-eyes messages directly. Returns `undefined` on failure so callers check `if (ok)` before closing modals or calling `retry()`.

### `useElementSize<T>()` & `useResizeObserver`
- [`shared/hooks/useElementSize.ts`](../../../frontend/src/shared/hooks/useElementSize.ts) & [`hooks/use-resize-observer.ts`](../../../frontend/src/hooks/use-resize-observer.ts) measure chart/table container dimensions dynamically so dashboards (`AnnoDashboardPage`, `Qc1DashboardPage`, `Qc2DashboardPage`) fit inside single-screen `xl` viewports without scrollbars.

---

## 2. Error Normalization & Global Toasts

### DRF Error Handling ([`frontend/src/shared/api/errors.ts`](../../../frontend/src/shared/api/errors.ts))
- **`getErrorKind(error)`:** Classifies Axios errors into `'unauthorized'` (401), `'forbidden'` (403), `'not_found'` (404), `'validation'` (400), `'network'` (no `error.response`), or `'unknown'`.
- **`getErrorMessage(error)`:** Extracts human-readable messages from DRF response shapes (`{"detail": ...}`, `{"field": ["..."]}`, or `["..."]`, rejecting HTML pages or >300-char payloads) and falls back to Vietnamese defaults per `ErrorKind`. Always use `getErrorKind`/`getErrorMessage` instead of inspecting `axios` errors ad-hoc inside components.

### Toast System ([`toast.ts`](../../../frontend/src/shared/ui/toast.ts), [`Toaster.tsx`](../../../frontend/src/shared/ui/Toaster.tsx))
- Module-level pub/sub (`subscribeToasts`, `toast.success(text, detail?)`, `toast.error(text, detail?)`) usable inside both React components and non-React modules.
- Caps visible toasts at 4, auto-dismissing success toasts after `3500ms` and errors after `6000ms`.
- Mounted once at root (`main.tsx`) with `z-100` so notifications stay visible even when a dialog/drawer closes immediately on save.

---

## 3. Frontend State Conventions

1. **URL-driven filters & active items (`useSearchParams`):**
   - Pages store tabs, filter chips, search terms, and open drawer/sample IDs in URL query params (`?tab=`, `?job=`, `?sample=`, `?pipeline=`, `?task=`, `?project=`, `?team=`, `?q=`, `?doc=open&page=`).
   - Deep-links from Dashboard (`DataQueueBoard` → `/data/jobs?pipeline=...`), topbar `SearchBox`, and `AlertsBell` land directly on filtered tables with the target drawer open.
2. **Keyed state resets instead of sync `useEffect`s:**
   - Drawers and route shells pass explicit React `key` props (`<AnnoJobDrawer key={openId} ... />`, `<Qc1JobDrawer key={openId} ... />`, `<AlertsBell key={projectId} ... />`, `<div key={pathname}>`) so switching jobs, organizations, or routes cleanly resets local draft state without manual reset effects.
3. **Draft-overlay editing:**
   - Complex edit forms (`JobDrawer` draft assignments/deadline + confirm on unsaved close; `useSettingsDraft` in `ConfigPages.tsx`) keep a local `Partial<T>` draft merged over fetched `data` and `PATCH` only changed keys.
4. **Targeted `localStorage` keys:**
   - `vanohub.access` / `vanohub.refresh` (`tokenStorage.ts`)
   - `vanohub.sidebar.collapsed` (`ProjectLayout.tsx`)
   - Last active user ID (`features/auth/lastUser.ts`) and last visited org ID (`features/projects/lastProject.ts`)
   - Read alert keys per org (`AlertsBell` in `Header.tsx`)

---

## 4. Backend Parity & CVAT Deep-Link Utilities

### RBAC & Role Constants
| Frontend File | Mirrors Backend | Key Exports |
| --- | --- | --- |
| [`shared/types/capabilities.ts`](../../../frontend/src/shared/types/capabilities.ts) | `accounts/permissions.py:Cap` | `Capability` union (16 literals) + `CAPABILITY_LABELS` |
| [`shared/types/roles.ts`](../../../frontend/src/shared/types/roles.ts) | `accounts/models.py:Role` & `projects/views.py:GRANTABLE_ROLES` | `Role` union (4 roles), `ROLE_LABELS`, `ROLE_ORDER`, `ROLE_SHORT_LABELS`, `GRANTABLE_ROLES` |

### CVAT URL Builders ([`frontend/src/shared/utils/cvat.ts`](../../../frontend/src/shared/utils/cvat.ts))
- `cvatFrameUrl(url, frame)` — appends `frame=<n>` while preserving existing query strings (e.g., `?org=`).
- `appendCvatOrg(url, orgSlug)` — injects `?org=<slug>` safely via `URL` parsing (with string fallback) if absent.
- `cvatProjectUrl(baseUrl, id, orgSlug)` & `cvatTaskUrl(baseUrl, id, orgSlug)` — constructs direct links to CVAT projects/tasks.

---

## 5. Three-Layer UI Architecture

1. **Base Untitled UI / React Aria Primitives ([`frontend/src/components/`](../../../frontend/src/components/)):**
   - Imported via `@/components/...` (Vite alias `@` → `./src`).
   - Houses CLI-copied Untitled UI primitives (`base/buttons/`, `base/input/`, `base/select/`, `base/badges/`, `base/avatar/`, `base/checkbox/`, `base/toggle/`, `base/tooltip/`, `base/dropdown/`, `application/modals/`, `application/table/`, `application/tabs/`, `foundations/`).
   - Keep untouched when updating CLI components (ESLint relaxes `react-refresh/only-export-components` and `_`-prefixed unused vars for `src/components/**`).
2. **VanoHub Design-System Wrappers ([`frontend/src/shared/ui/`](../../../frontend/src/shared/ui/)):**
   - [`primitives.tsx`](../../../frontend/src/shared/ui/primitives.tsx): `"CVAT Ops"` rounded-2xl cards and React Aria overlays (`Card`, `PageHeader`, `StatTile`, `Button`, `Chip`, `Segmented`, `Badge`, `StatusDot`, `Avatar`, `AvatarStack`, `Person`, `Progress`, `Ring`, `Table`/`Th`/`Td`/`EmptyRow`, `Field`/`Input`/`Select`/`Checkbox`/`Toggle`, `Modal`/`Drawer`/`Notice`/`Loading`/`ErrorBox`).
   - [`charts.tsx`](../../../frontend/src/shared/ui/charts.tsx): Custom responsive SVG charts (`KpiBarChart`, `StepAreaChart`, `GroupedBarChart`, `StackedBars`).
   - [`widgets.tsx`](../../../frontend/src/shared/ui/widgets.tsx): `MetricCard`, `DeltaBadge`, `Legend`, `KpiLegend`, `WeeklyStepLine`, `MeterRow`, `DotRow`.
   - [`Dropdown.tsx`](../../../frontend/src/shared/ui/Dropdown.tsx) & [`format.ts`](../../../frontend/src/shared/ui/format.ts): `initials`, `avatarTone`, `dayMonth`, `dayMonthTime`, `elapsed`, `ago`, `daysLeft`, `isPast`, `toDateInput`/`fromDateInput`, `formatNumber`, `percent`, `pctText`.
3. **Cross-Feature Shared Components ([`frontend/src/shared/components/`](../../../frontend/src/shared/components/)):**
   - [`StateView.tsx`](../../../frontend/src/shared/components/StateView.tsx): Standardized `loading` / `empty` / `error` / `forbidden` states.
   - [`RoleBadges.tsx`](../../../frontend/src/shared/components/RoleBadges.tsx), [`UserName.tsx`](../../../frontend/src/shared/components/UserName.tsx), and `ui/` helpers (`Slideover`, `SearchableSelect`, `FormDialog`, `BarChart`, `MetricCard`, `StatCard`, `SectionCard`, `ProjectBreadcrumb`, `EmptyRow`, `PageState`).
