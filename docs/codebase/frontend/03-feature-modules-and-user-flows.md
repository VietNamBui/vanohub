# 03 — Frontend Feature Modules & User Flows

This guide walks through every feature folder in [`frontend/src/features/`](../../../frontend/src/features/), what API endpoints it consumes, and how screens compose drawers, dialogs, and shared modules.

---

## 1. PM Operations & Management Workspace

### `features/dashboard/` — PM Dashboard & Data Queue
| File | Responsibility | Backend Endpoints |
| --- | --- | --- |
| [`DashboardPage.tsx`](../../../frontend/src/features/dashboard/DashboardPage.tsx) | 4 interactive KPI tiles (`Job hoàn thành`, `Job quá hạn`, `Sản lượng hôm nay`, `Tốc độ hôm nay`) opening breakdown drawers; `AnalysisCard` switching between `output`, `errors`, `quality` over 3/7/30 days; triggers `AssignJobsDialog` on overdue jobs. | `GET .../dashboard/`, `GET .../dashboard/analysis/` |
| [`DataQueueBoard.tsx`](../../../frontend/src/features/dashboard/DataQueueBoard.tsx) & [`PipelineDrawer.tsx`](../../../frontend/src/features/dashboard/PipelineDrawer.tsx) | Top-of-dashboard pipeline flow (`Anno -> QC1 -> QC2 -> Hoàn thành`) with clickable stage cards and `unassigned`/`waiting`/`doing` rows. Opens `PipelineDrawer` (urgency-sorted jobs up to 50, links directly to `JobDrawer` or filtered `/data/jobs?pipeline=...`). | `GET .../job-queue/`, `GET .../jobs/?pipeline=...` |
| [`leaderboard.tsx`](../../../frontend/src/features/dashboard/leaderboard.tsx) & [`leaderboardData.ts`](../../../frontend/src/features/dashboard/leaderboardData.ts) | Right-column object leaderboard across 1/3/7/30 days; shared sorting hooks (`useObjectCounts`, `sortByObjects`) reused on `MembersPage` and `TeamBoardPage`. | `GET .../dashboard/leaderboard/` |

### `features/data/` — CVAT Projects, Tasks & Jobs Management
| File | Responsibility | Key UX Flows |
| --- | --- | --- |
| [`pages/ProjectsPage.tsx`](../../../frontend/src/features/data/pages/ProjectsPage.tsx) | Lists `Dataset`s (CVAT Projects) with task/job counts and progress bar; clicking a row navigates to `/data/tasks?project=<id>`. | `GET .../datasets/` |
| [`pages/TasksPage.tsx`](../../../frontend/src/features/data/pages/TasksPage.tsx) | Filter chips by CVAT Project, 4 `StatTile`s, task table; row click opens `/data/jobs?task=<id>`, pencil button opens `TaskEditDialog` (team, `assigned_at`, deadline, `auto_lock_overdue`, priority). | `GET/PATCH .../batches/` |
| [`pages/JobsPage.tsx`](../../../frontend/src/features/data/pages/JobsPage.tsx) | Full URL-synced filter bar (Stage, Bucket, Flags `rework`/`overdue`/`locked`/`escalated`, Assignee, Task, Team, CVAT state, search) + multi-select mode (`Chọn nhiều`) for **Assign** (`AssignJobsDialog`), **Assign QC2** (`AssignQc2Dialog`), and **Deliver** (`DeliverDialog`). | `GET .../jobs/`, `POST .../bulk-assign/`, `assign-qc2/`, `deliver/` |
| [`dialogs/JobDrawer.tsx`](../../../frontend/src/features/data/dialogs/JobDrawer.tsx) | Slide-over job inspector showing CVAT state/stage, draft slot-assignment (`+`/`-` for Anno/QC1/QC2), deadline draft with unsaved-changes guard, round-0 FPY track summary, and `Steps` timeline. | `GET .../jobs/{id}/`, `bulk-assign/`, `deadline/`, `assign-qc2/` |
| [`components.tsx`](../../../frontend/src/features/data/components.tsx), [`pipeline.ts`](../../../frontend/src/features/data/pipeline.ts), [`utils.ts`](../../../frontend/src/features/data/utils.ts) | `SyncCvatJobsButton` (triggers `POST .../cvat-sync/` for PM or `POST .../my/cvat-sync/` for workers), `StageBadge`, `StateBadge`, `JobPeople`, pipeline bucket helpers. | `POST .../cvat-sync/` or `.../my/cvat-sync/` |

### `features/people/` — Organization Roster & Team Board
| File | Responsibility | Key UX Flows |
| --- | --- | --- |
| [`pages/MembersPage.tsx`](../../../frontend/src/features/people/pages/MembersPage.tsx) | Roster table with role filter (`all`/`annotator`/`qc1`/`qc2`), search, `MemberPasswordCell` (temp password reveal/reset), CVAT link badge, availability dot (`MemberStatusDot`), held jobs, today KPI progress, and sortable object column. | `GET/POST .../members/`, `GET .../credential/`, `POST .../reset-password/` |
| [`pages/TeamBoardPage.tsx`](../../../frontend/src/features/people/pages/TeamBoardPage.tsx) | Per-team segmented tabs (`?team=<id>`), team create/edit/delete, member KPI ranking + object sort, opens `MemberDrawer`. | `GET/POST/PATCH/DELETE .../teams/` |
| [`MemberDrawer.tsx`](../../../frontend/src/features/people/MemberDrawer.tsx), [`dialogs.tsx`](../../../frontend/src/features/people/dialogs.tsx), [`TeamEditDialog.tsx`](../../../frontend/src/features/people/TeamEditDialog.tsx), [`PersonHoverCard.tsx`](../../../frontend/src/features/people/PersonHoverCard.tsx) | Slide-over with 14-day output chart and currently held jobs; `AddMemberDialog` (create account vs add existing VanoHub user), `ChangePositionDialog`, `RemoveMemberDialog`. | `GET .../members/{id}/detail/`, `PATCH/DELETE .../members/{id}/` |

### `features/quality/` — Quality Analytics & Audit Administration
| File | Responsibility | Backend Endpoints |
| --- | --- | --- |
| [`ops/QualityPages.tsx`](../../../frontend/src/features/quality/ops/QualityPages.tsx) | Exports 4 PM pages: `QualityOverviewPage` (QC1 return/miss, QC2 pass, Job/Track FPY + `FpyPartitionBar`, daily chart, severity breakdown, Batch/Dataset FPY table), `QualityPeoplePage` (per-user return/miss rates & trends), `AuditListPage` (filterable audit runs + `CreateAuditDialog`), and `AuditDetailPage` (reopen, `+10%` raise rate, sample table). | `GET .../quality/overview/`, `.../quality/people/`, `.../audits/`, `POST .../reopen/`, `.../raise-rate/` |
| [`ops/CreateAuditDialog.tsx`](../../../frontend/src/features/quality/ops/CreateAuditDialog.tsx) & [`ops/FilterBar.tsx`](../../../frontend/src/features/quality/ops/FilterBar.tsx) | Create Task-scope or Job-scope QC2 audit; shared filter bar (`project`, `task`, `team`, `days`). | `POST .../audits/` |
| [`qc2/AuditStrategyPage.tsx`](../../../frontend/src/features/quality/qc2/AuditStrategyPage.tsx) | Displays sampling rate rule, audit stats, and settings audit trail. | `GET .../audit-strategy/` |

### `features/config/` — Organization Config & Personal Settings
| File | Responsibility | Backend Endpoints |
| --- | --- | --- |
| [`ConfigPages.tsx`](../../../frontend/src/features/config/ConfigPages.tsx) | Exports 5 PM config pages using `useSettingsDraft`: `GeneralPage` (org metadata, notification matrix, create new CVAT org modal), `KpiPage` (daily output & quality KPI targets), `AuditConfigPage` (org sampling rate, `max_rework_rounds`, `auto_lock_after_hours`, per-Dataset sampling overrides), `ErrorRulesPage` (`ErrorCategory` CRUD), `CvatIntegrationPage` (CVAT status, org sync, unlinked-member reminders, CVAT linking guide). | `GET/PATCH .../settings/`, `.../error-categories/`, `POST /api/cvat/organizations/`, `POST .../remind-cvat/` |
| [`SettingsPage.tsx`](../../../frontend/src/features/config/SettingsPage.tsx) | Personal settings (`?tab=profile\|cvat`): `ProfileTab` (name, email, `notify_prefs`, password change) and `CvatTab` (one-shot PAT input via `linkCvat`/`unlinkCvat`). | `PATCH /api/auth/me/`, `POST /api/auth/me/password/`, `/api/cvat/link/` |

---

## 2. Worker Workbenches (CVAT-Driven Execution)

All three worker workbenches follow the same core pattern: **30-second background polling** (`refreshMs: 30_000`), **"Mở CVAT"** triggers `POST .../start/` and opens CVAT in a new tab, and decisions (`completed`/`rejected`) are performed inside CVAT and synced automatically.

### `features/anno/` — Annotator Workbench
- **[`AnnoDashboardPage.tsx`](../../../frontend/src/features/anno/AnnoDashboardPage.tsx):** Daily object bar chart vs target (`KpiBarChart`), 30-day QC1 CVAT issues (`ErrorCount`), personal FPY (`CL01`/`CL14`), on-time percentage, ClickHouse working-time speed (`object`/`cuboid` per hour via `useObjectUnit()`), held job summary, and live "Việc của tôi" preview table.
- **[`MyJobsPage.tsx`](../../../frontend/src/features/anno/MyJobsPage.tsx):** URL-tabbed list (`Đang làm`, `Auto QC`, `Đã nộp`, `Cần sửa`, `Tất cả`) + exports `MyJobsTable` (reused by `AnnoDashboardPage`, `Qc1DashboardPage`, `Qc1QueuePage`, `Qc2DashboardPage`).
- **[`components.tsx`](../../../frontend/src/features/anno/components.tsx):**
  - `AnnoJobDrawer` (keyed by `openId`): displays CVAT stage/state, object count, `AutoQcBox` toggle & status banner (with modal listing `[AUTO-QC]` frame links), `ReturnBox` (opens `IssueListModal` jumping to `?frame=N` on CVAT), and `Steps` timeline.

### `features/qc1/` — QC1 Reviewer Workbench
- **[`Qc1DashboardPage.tsx`](../../../frontend/src/features/qc1/Qc1DashboardPage.tsx):** Daily check count chart vs target, today breakdown (`Kiểm đầu` / `Kiểm lại` / `Chờ kiểm`), weekly on-time rate, 30-day QC2 miss rate, and active queue preview.
- **[`Qc1QueuePage.tsx`](../../../frontend/src/features/qc1/Qc1QueuePage.tsx):** URL-tabbed queue (`Tất cả`, `Chờ kiểm`, `Đang kiểm`, `Đã xử lý`, `Cần kiểm lại`) opening `Qc1JobDrawer`.
- **[`Qc1JobDrawer.tsx`](../../../frontend/src/features/qc1/Qc1JobDrawer.tsx):** Reuses `Steps`, `DetailRow`, `Deadline`, and `IssueListModal`; has no in-app Pass/Return buttons because QC1 concludes directly in CVAT (`validation · completed` or `rejected`).

### `features/qc2/` — QC2 Auditor Workbench
- **[`Qc2DashboardPage.tsx`](../../../frontend/src/features/qc2/Qc2DashboardPage.tsx):** Daily audit count vs target, active audit frame progress meters (`Đạt` / `Không đạt` / `Chưa kiểm`), 7-day critical error dots, open audits list, and pending sample jobs linking directly to `?sample=<id>`.
- **[`Qc2AuditsPage.tsx`](../../../frontend/src/features/qc2/Qc2AuditsPage.tsx):** Tabbed audit run list (`Tất cả`, `Chờ chấm`, `Đang làm`, `Đã đóng`) using `auditBucket()`.
- **[`Qc2AuditPage.tsx`](../../../frontend/src/features/qc2/Qc2AuditPage.tsx):** Sample selector (`?sample=<id>`) + sampled frame grid; each frame tile links directly to `{cvat_url}?frame=<n>`, supports marking `ok` / `error` (with active `ErrorCategory` + note) / `none` via `markFrame()`, and triggers `startSample()` when opening CVAT.

### `features/guides/` & `features/projects/` Content Pages
- **[`GuidelinesPage.tsx`](../../../frontend/src/features/guides/GuidelinesPage.tsx):** Parses Markdown `## ` headings into paginated sections (`?doc=open&page=N`) with table of contents and PM modal for publishing new versions.
- **[`AnnouncementsPage.tsx`](../../../frontend/src/features/projects/pages/AnnouncementsPage.tsx):** Read-only announcement history with role/team audience badges.

---

## 3. Shared Support Modules & Unmounted / Carried-Over Files

| Module | Live Status | Notes |
| --- | --- | --- |
| [`features/jobs/`](../../../frontend/src/features/jobs/) | **Heavily imported** | `types.ts` (`Job`, `JobDetail`, `JobStep`, `JobStatus`), `constants.ts`, and `components/JobStatusBadge.tsx` are used across `dashboard`, `data`, `people`, `anno`, `qc1`, `qc2`, `quality`. |
| [`features/teams/`](../../../frontend/src/features/teams/) | **Shared API + component** | `api.ts` & `types.ts` are imported by `people`, `data`, `quality`; `components/MemberPasswordCell.tsx` is mounted in `MembersPage`. `pages/TeamsPage.tsx` & `TeamDetailPage.tsx` are unmounted legacy views replaced by `TeamBoardPage`. |
| [`features/cvat/`](../../../frontend/src/features/cvat/) | **Shared API** | `api.ts` (`getCvatLink`, `linkCvat`, `unlinkCvat`) is imported by `SettingsPage.tsx`. `pages/CvatLinkPage.tsx` is superseded by `/settings?tab=cvat`. |
| `features/quality/qc2/Qc2DashboardPage.tsx` | **Superseded** | Replaced in `router.tsx` by `features/qc2/Qc2DashboardPage.tsx`. |
| `layouts/QuickSearchModal.tsx`, `SupportCenterDrawer.tsx`, `NotificationBell.tsx`, `HeaderRoles.tsx` | **Partial / Legacy shell** | `NotificationBell` and `HeaderRoles` are used by `MainLayout`; `QuickSearchModal` and `SupportCenterDrawer` are unmounted utilities carried over from `annotator-qclv1`. |
