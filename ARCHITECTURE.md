# VanoHub System Architecture

Combined system architecture across the VanoHub backend (Django / DRF) and frontend SPA (React / TypeScript / Vite).

**CVAT ↔ VanoHub Hierarchy & Boundaries:**
- `CVAT Organization ↔ Project` (`cvat_org_id`, `cvat_org_slug`, UI `"Organization"`)
- `CVAT Project ↔ Dataset` (`cvat_project_id`, UI `"Project"`)
- `CVAT Task ↔ Batch` (`cvat_task_id`, UI `"Task"`)
- `CVAT Job ↔ Job` (`cvat_job_id`, `cvat_start_frame`, `cvat_assignee_id`, UI `"Job"`)
- **CVAT owns execution & issues:** Annotation editing, **issue creation/comments/resolution** (`CvatIssue`), and step completion/rejection (`completed` / `rejected`) happen on CVAT. VanoHub syncs `CvatIssue` read-only (`backend/cvat_integration/issues.py`), advances CVAT stages/states on sync (`workflow.py`), pushes job `assignee` & org `worker` invitations (`assignee.py`, `membership.py`), runs deterministic frame-level QC2 sampling (`backend/quality/qc2.py`), and displays job decisions + the synced CVAT issue list (`AnnoJobDrawer`, `Qc1JobDrawer`, `Qc2AuditPage`). Legacy backend decision/error endpoints (`Qc1DecisionView`, `AuditSampleViewSet.{pass_,reject}`, `ReviewError`) remain intact for API/test compatibility.

```mermaid
flowchart TB
    subgraph Frontend["Frontend SPA (React 19 · TypeScript · Vite 8)"]
        subgraph FE_Shell["Shell & Routing"]
            FE_Auth["RequireAuth · RequireCap · ProjectLayout · MainLayout\nNotificationBell · QuickSearchModal · SupportCenterDrawer · AccountSettingsPage"]
        end

        subgraph FE_Pages["Feature Modules"]
            FE_PM["PM & Ops: DashboardPage · DataProjectsPage · DataTasksPage · DataJobsPage · MembersPage · TeamBoardPage\nQualityOverviewPage · QualityPeoplePage · AuditListPage · AuditDetailPage · AuditStrategyPage · ConfigPages"]
            FE_AQ["Annotator, QC1 & QC2 (CVAT-driven decisions + issue list): AnnoDashboardPage · MyJobsPage (AnnoJobDrawer)\nQc1DashboardPage · Qc1QueuePage (Qc1JobDrawer) · Qc2DashboardPage · Qc2AuditsPage · Qc2AuditPage"]
        end

        ApiClient["Axios Client (shared/api/client.ts)\nJWT Bearer + 401 Refresh (/auth/token/refresh/)"]

        FE_Auth --> FE_PM & FE_AQ --> ApiClient
    end

    subgraph Backend["Backend API (Django 6 · DRF · SimpleJWT)"]
        Urls["/admin/  +  /api/* Router (config/urls.py)"]

        subgraph AuthLayer["accounts & RBAC"]
            Acc["Custom User · RoleAssignment (PM, QC2, QC1, Annotator)\nIMPLIED_ROLES (PM->QC2) · ProjectScopedViewMixin · HasProjectCapability\n/auth/me/ · /auth/me/password/ · /auth/change-password/ · /auth/users/"]
        end

        subgraph Domain["Domain Apps"]
            Projects["projects: Project (Org) · Dataset (CVAT Project) · Batch (CVAT Task, confirm-qc2) · Delivery · Guideline · Announcement · ActivityLog · UserNotification"]
            Teams["teams: Team · TeamMember (capacity, workload, transfer)"]
            Jobs["jobs: Job Workflow · ObjectCountLog · AnnotationSubmission · CvatIssue · JobQueueView\nMyJobsView / MyJobStartView / MyJobSubmitView · Qc1JobsView / Qc1DecisionView"]
            Quality["quality: ErrorCategory · Audit · AuditSample (frame QC2 via qc2.py) · ReviewError\nAuditViewSet · AuditSampleViewSet (assign, mark, pass, reject) · Qc2DashboardView"]
            Analytics["analytics: Overview · Team Ranking · Member Performance · QC2 Summary · Quality Overview/People · FPY (fpy.py)"]
        end

        CvatSync["cvat_integration: CvatClient · CvatAccount (/cvat/link/)\nsync.py (Org<->Project, Project<->Dataset, Task<->Batch, Job<->Job) · workflow.py · auto_qc.py\nissues.py (read-only CvatIssue) · fpy_snapshot.py · assignee.py · membership.py · sync_cvat"]

        Urls --> Acc --> Projects & Teams & Jobs & Quality & Analytics & CvatSync
    end

    subgraph Infra["Persistence & External Services"]
        DB[("PostgreSQL 17\ndocker-compose.yml :5432")]
        CVAT["External CVAT Server\nREST API (CVAT_URL) & UI (CVAT_PUBLIC_URL)"]
    end

    ApiClient -- "HTTPS / JSON + JWT" --> Urls
    FE_Auth -. "Deep Links (?org=, ?frame=)" .-> CVAT

    Acc & Projects & Teams & Jobs & Quality --> DB
    Analytics -. "Aggregates" .-> Projects & Jobs & Quality
    CvatSync -- "REST GET Sync + PATCH Assignee / POST Invite" --> CVAT
    CvatSync --> Jobs & Projects & Quality
```

## Key File References

- **Infrastructure & Entry**: `docker-compose.yml`, `backend/config/urls.py`, `backend/config/settings.py`, `frontend/src/App.tsx`, `frontend/src/app/router.tsx`, `frontend/src/shared/api/client.ts`
- **Backend Apps**: `backend/accounts/permissions.py`, `backend/accounts/models.py`, `backend/projects/models.py`, `backend/teams/models.py`, `backend/jobs/models.py`, `backend/quality/models.py`, `backend/quality/qc2.py`, `backend/analytics/urls.py`, `backend/cvat_integration/models.py`, `backend/cvat_integration/urls.py`, `backend/cvat_integration/sync.py`, `backend/cvat_integration/assignee.py`
