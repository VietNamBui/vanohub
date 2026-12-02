# VanoHub Codebase Comprehension Guide

This documentation suite explains how the live **VanoHub** codebase on `main` is structured across its **backend** (Django 6 / DRF / PostgreSQL 17 / CVAT adapter) and **frontend** (React 19 / TypeScript 6 / Vite 8 / Untitled UI SPA).

> **Authority & Freshness Note:** Every file path, model, endpoint, capability, route, and formula in `docs/codebase/` is verified directly against the live `main` source tree. Where older repository documents (such as [`docs/api/contracts.md`](../api/contracts.md) or [`.agents/rules/domain-invariants.md`](../../.agents/rules/domain-invariants.md)) describe features from the partially deferred `annotator-qclv1` branch, these guides document what is actually implemented on `main` and call out the differences explicitly (see [Branch Drift and Deferred Work](#4-branch-drift-and-deferred-work) and [`docs/deferred-annotator-qclv1.md`](../deferred-annotator-qclv1.md)).

---

## 1. Documentation Tracks

| Track | Entry Point | Contents |
| --- | --- | --- |
| **Backend (`backend/`)** | [`docs/codebase/backend/README.md`](./backend/README.md) | System architecture, 4-role RBAC & 16-`Cap` matrix, ER model & app/endpoint catalog, job/CVAT state machines, QC2 frame audits, `ObjectCountLog` & 3-level FPY formulas, CVAT/Auto-QC/ClickHouse integration, and Docker/CI/ops. |
| **Frontend (`frontend/`)** | [`docs/codebase/frontend/README.md`](./frontend/README.md) | React/Vite/Tailwind/Untitled UI stack, Axios 401 single-flight refresh, `MainLayout` vs `ProjectLayout`, complete capability-guarded route table, `useRequest`/`useAction` & keyed-state conventions, feature module walkthroughs, Vitest/Playwright tests, and ESLint/Nginx build. |

---

## 2. First Thing to Know: The 4-Level Naming Map

Before reading either track, memorize this mapping. The database model names predate the CVAT Organization hierarchy adoption and were intentionally kept stable:

| Backend Model | Backend URL Segment | CVAT Concept | Vietnamese / UI Label | Purpose |
| --- | --- | --- | --- | --- |
| `projects.Project` | `/api/projects/<project_id>/` | **CVAT Organization** | **Organization** | Top-level tenant: holds roles, teams, KPI/audit settings, guidelines, announcements. |
| `projects.Dataset` | `.../datasets/` | **CVAT Project** | **Project** | Label schema container inside an Organization; supports per-project QC2 sampling rate override. |
| `projects.Batch` | `.../batches/` | **CVAT Task** | **Task** | Unit of deadline planning, team assignment, priority, overdue auto-lock, and customer delivery. |
| `jobs.Job` | `.../jobs/` | **CVAT Job** (`type="annotation"`) | **Job** (`J-<cvat_job_id>`) | Unit of Annotator/QC1/QC2 execution, object counting, rework tracking, and FPY measurement. |

In frontend URLs, `/projects/:projectId/...` uses `:projectId` to refer to a **VanoHub `Project` (Organization)**, while `/projects/:projectId/data/projects` lists **Datasets (CVAT Projects)** and `/data/tasks` lists **Batches (CVAT Tasks)**.

---

## 3. System Topology Overview

```mermaid
flowchart TB
    Browser["Browser / User (PM · QC2 · QC1 · Annotator)"]

    subgraph Frontend["Frontend Track (frontend/src/)"]
        SPA["React 19 + TS 6 + Vite 8 + Tailwind 4 + Untitled UI"]
        ApiClient["Axios Client + Single-Flight 401 JWT Refresh"]
        SPA --> ApiClient
    end

    subgraph Backend["Backend Track (backend/)"]
        API["Django 6 + DRF + SimpleJWT (config/, accounts/)"]
        Domain["Domain Apps (projects/, teams/, jobs/, quality/, analytics/)"]
        CvatMod["CVAT & Auto-QC Adapter (cvat_integration/)"]
        API --> Domain --> CvatMod
    end

    Worker["Worker Loop (deploy/worker_loop.sh -> sync_cvat)"]
    PG[("PostgreSQL 17")]
    CVAT["CVAT Server (REST API & UI)"]
    AutoQC["cvat-auto-qc (Optional HMAC Webhook)"]
    ClickHouse[("CVAT ClickHouse (Optional, Read-Only)")]

    Browser --> SPA
    Browser -. "Deep Links (?org=, ?frame=)" .-> CVAT
    ApiClient -- "JSON + Bearer JWT (/api/*)" --> API
    Domain --> PG
    Worker --> CvatMod
    CvatMod -- "Sync + PATCH stage/state/assignee + Org Invite" --> CVAT
    CvatMod -- "Webhook + Poll" --> AutoQC
    Domain -- "readonly=1 SELECT" --> ClickHouse
```

---

## 4. Branch Drift and Deferred Work

On `2026-12-01`, `main` merged `feature/project-manager` and `annotator-qclv1` while retaining `feature/project-manager` as the primary architecture ([`docs/deferred-annotator-qclv1.md`](../deferred-annotator-qclv1.md)). Keep these differences in mind when reading older specifications or rule files:

| Topic | Live on `main` (Verified in Source) | Mentioned in Older Docs (`annotator-qclv1` / Deferred) |
| --- | --- | --- |
| **Auth / Logout** | Standard SimpleJWT (`JWTAuthenticationWithLastSeen`), no `token_version` or `/api/auth/logout/` | `VanoHubJWTAuthentication`, `User.token_version`, `/api/auth/logout/` |
| **QC Issues** | Read-only `jobs.CvatIssue` synced from CVAT + `quality.ReviewError` + immutable `Job.first_qc1_fpy_snapshot` | `JobIssue`, two-gate boundary (`Project.issue_gate_enabled`), OPA tamper defense, `AnnotatorRequest` |
| **QC Workflow** | Decisions on CVAT (`completed`/`rejected`), QC2 in CVAT `validation` stage, VanoHub pushes stage/state (`workflow.py`, `transitions.py`) | VanoHub-only stage ownership, `confirm-qc2` batch bridge, no outbound CVAT stage/state writes |
| **Assignee Push** | Direct `transaction.on_commit` push via `cvat_integration/assignee.py` | Durable `CvatAssigneeOutbox` + `drain_cvat_outbox` command |
| **KPI Output** | `jobs.ObjectCountLog` (incremental delta per CVAT save) | `jobs.DailyOutputRecord`, `analytics/kpi.py` |
| **Notifications** | Computed dynamically in `projects/shell_views.py:ProjectAlertsView` + PM `send_alert_emails` | Persisted `UserNotification`, `AnnouncementRead` tables |
| **OpenAPI** | `drf-spectacular` in `pyproject.toml`, not yet wired in `settings.py` / CI | `config/schema.py` + CI drift check against `docs/api/openapi.yaml` |
| **Frontend UI** | Migrated to Untitled UI / React Aria (`0` live `antd` imports in `frontend/src/`) | Older notes mention Ant Design or `JobIssuesPanel.tsx` / `lazyPages.ts` |

---

## 5. Vietnamese ↔ English Domain & UI Glossary

Because VanoHub's UI copy, product specs, and many code comments are in Vietnamese while code identifiers are in English, use this table when navigating between screens and source code:

| Vietnamese UI / Spec Term | English Meaning | Backend Symbol(s) | Frontend Symbol(s) |
| --- | --- | --- | --- |
| **Organization** / Tổ chức | Top-level workspace (1:1 CVAT Org) | `projects.Project`, `cvat_org_id` | `ProjectDetail`, `OrgSwitcher` |
| **Project** (trong Dữ liệu) | Label-schema project (1:1 CVAT Project) | `projects.Dataset`, `cvat_project_id` | `DataProject`, `ProjectsPage` |
| **Task** (trong Dữ liệu) | Batch of jobs (1:1 CVAT Task) | `projects.Batch`, `cvat_task_id` | `DataTask`, `TasksPage` |
| **Job** (`J-123`) | Single annotation job (1:1 CVAT Job) | `jobs.Job`, `cvat_job_id` | `Job`, `JobsPage`, `JobDrawer` |
| **Dữ liệu** | Data section (Project / Task / Job) | `projects`, `jobs` | `features/data/` |
| **Nhân sự / Nhân sự tổ chức** | People / Organization roster | `projects/queries.py:member_rows` | `features/people/`, `MembersPage` |
| **Team** | Team roster & workload board | `teams.Team`, `teams.TeamMember` | `TeamBoardPage`, `features/teams/` |
| **Chất lượng** | Quality section (Overview / By Person / Audit) | `analytics/ops_views.py`, `quality` | `features/quality/ops/` |
| **Cấu hình** | Org configuration (General, KPI, Audit, Errors, CVAT) | `ProjectSettingsView`, `ErrorCategoryViewSet` | `features/config/ConfigPages.tsx` |
| **Cài đặt** | Personal settings (Profile, Notifications, CVAT Link) | `accounts.views.me`, `cvat_integration.views.link` | `features/config/SettingsPage.tsx` |
| **Hướng dẫn** | Versioned Markdown guidelines | `projects.Guideline` | `GuidelinesPage` |
| **Thông báo** (PM) | Targeted announcements (by role/team) | `projects.Announcement` | `AnnouncementsPage` |
| **Chuông thông báo** | Live computed role-aware alert bell | `ProjectAlertsView` (`shell_views.py`) | `AlertsBell` (`features/shell/Header.tsx`) |
| **Bàn giao / Deliver** | Customer delivery of approved jobs/batch | `Delivery`, `JobViewSet.deliver`, `DeliveryViewSet` | `DeliverDialog` (`QueueDialogs.tsx`) |
| **Luật bốn mắt** | Four-eyes separation of duties | `_four_eyes_conflicts`, `assign_job`, `pick_auditor` | Enforced via backend error toast |
| **Chờ / Đang annotate · Rework** | Annotation stage statuses | `PENDING_ANNOTATION`, `ANNOTATING`, `REWORK` | `STAGE_STATUSES`, `JobStatusBadge` |
| **Chờ / Đang QC1 · Cần kiểm lại** | QC1 stage statuses & recheck bucket | `PENDING_QC1`, `QC1_REVIEWING`, `qc1_views.bucket` | `Qc1QueuePage`, `Qc1JobDrawer` |
| **Chờ QC2 · Đã duyệt · Đã bàn giao** | QC2 & completion statuses | `PENDING_QC2`, `APPROVED`, `DELIVERED` | `Qc2AuditsPage`, `Qc2AuditPage` |
| **Chưa assign / Chưa bắt đầu / Đang làm** | Data Queue 3-bucket pipeline breakdown | `jobs/pipeline.py` (`unassigned`, `waiting`, `doing`) | `DataQueueBoard`, `PipelineDrawer` |
| **Sản lượng** | Output volume (Anno: delta objects; QC: jobs) | `ObjectCountLog`, `analytics/production.py` | `KpiCard`, `DashboardPage`, `LeaderboardCard` |
| **FPY (vòng 0)** | First Pass Yield at first QC1 decision (`CL01`/`CL14`) | `first_qc1_result`, `first_qc1_fpy_snapshot`, `analytics/fpy.py` | `QualityOverviewPage`, `AnnoDashboardPage`, `JobDrawer` |
| **Quá tải / Onboard / Offline** | Availability status (`held`, `<24h`, `>24h`) | `analytics/production.py:member_status` | `MemberStatusDot` |
