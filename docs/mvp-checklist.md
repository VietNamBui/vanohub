# Danh sách tính năng & Theo dõi độ phủ MVP — VanoHub

> **Mô hình tổ chức phẳng — 4 vai trò:** `PM` (kiêm `QC2`), `QC2` (QC Level 2), `QC1` (QC Level 1), `Annotator` — loại bỏ hoàn toàn `Director` và `Team Leader`.  
> **Đối chiếu:** [platform-spec.md](./platform-spec.md) · [api/contracts.md](./api/contracts.md) · [api/openapi.yaml](./api/openapi.yaml) · [backlog.md](./backlog.md) · nhánh `feature/annotator-qclv1` (`2026-11-30`).

---

## 1. Tóm tắt mức độ sẵn sàng (Readiness Snapshot)

| Trục đánh giá | Hiện trạng | Căn cứ & phạm vi đã kiểm chứng | Khoảng cách thực tế còn lại |
| --- | :---: | --- | --- |
| **Backend (10 nhóm MVP)** | **~96% API/P1** | Đủ luồng tuyến tính `QC1 → QC2` (+ cầu `confirm-qc2`), biên CVAT chỉ ghi `assignee`/`worker` (`CvatAssigneeOutbox` + mời `worker`), `JobIssue` 2 cổng + OPA tamper guard + PM `reevaluate_rejected`, pre-label `BASELINE`, `Delivery.reopen`, `offboard`, `auto-assign`, `CL12` gate + override, `AuditSample.checked_object_count`. Đã qua **421/421** pytest (ghi nhận lần chạy trước trên PostgreSQL 17) + UAT API trên `CVAT 2.82.1`. | Nếu Anno bấm `start_annotation` trước lần `cvat-sync (count_objects=True)` đầu tiên trên task có sẵn pre-label, mốc `BASELINE` chưa được tạo trước khi bắt đầu (`sync_organizations` giữ `count_objects=False`); `CL02`/`CL05`/`CL11` chỉ ra số khi `AuditSample.checked_object_count` đã đồng bộ từ CVAT. |
| **Frontend (`uxui.pdf` + P1)** | **~88% UX vận hành** | Hợp nhất giao diện `uxui.pdf` (`0` `antd`, `0` direct `axios` ngoài `shared/api/`). Nối đủ màn hình & control P1 không-tranh-chấp (`Delivery.reopen` + `CL12`, `offboard` + `PermissionMatrixDrawer`, `Project`/`Dataset` `deadline` + `BG01`, `ConfigPages` + `cvat-outbox` retry, `TasksPage` `confirm-qc2`, `JobsPage` `auto-assign` + `?status=unclear`, `JobIssuesPanel`, `Qc2ReturnDialog` lỗi cấu trúc, P1 strip `CL12`/`CL11`/`CL02`/`Edge %`). Đã xác minh **74/74** Vitest (`npm test -- --run`). | Anno ([MyJobsPage.tsx](../frontend/src/features/anno/MyJobsPage.tsx)) & QC1 ([Qc1QueuePage.tsx](../frontend/src/features/qc1/Qc1QueuePage.tsx)) không có nút nộp/claim/pass/reject trong app (đồng bộ state từ CVAT); `reevaluate_rejected=true` & tách `CL05` theo mức độ mới có ở API; Dispute UI hoãn Post-MVP; còn file legacy chưa dùng trong `frontend/src/features/`. |
| **Nghiệm thu CVAT gốc (`NT02`)** | **Đạt API & UI 4 vai trò** | Đã diễn tập trực tiếp 4 vai trò (`PM`, `Annotator`, `QC1`, `QC2`) giữa SPA VanoHub và `cvat-base` thật (`CVAT 2.82.1` + `cvat_opa`, org `vanohub-e2e`, job `49`, issues `#1573`–`#1576`; `0` `pageerror`, `0` `5xx`, khôi phục sạch job `49`). | Quy trình vận hành bắt buộc: QC1 cần bấm `"Mở CVAT"` trong [Qc1JobDrawer.tsx](../frontend/src/features/qc1/Qc1JobDrawer.tsx) (`startQc1Job`) trước khi chuyển `validation/completed` trên CVAT. |
| **Vận hành Production (`T06`)** | **Diễn tập cô lập xanh** | Đã boot cô lập [docker-compose.prod.yml](../docker-compose.prod.yml) (`db`, `backend` gunicorn, `web` nginx + `X-Forwarded-Proto: https`, `worker` `worker_loop.sh` + live CVAT sync) và diễn tập dump/restore bằng [scripts/backup_pg.sh](../scripts/backup_pg.sh) (`176K` dump, `pg_restore` khớp). | Hạ tầng prod thực tế cần dựng reverse proxy TLS ngoài compose; `gunicorn` đang cài trong `Dockerfile` (cân nhắc `uv add gunicorn` vào `uv.lock` nếu build offline/air-gapped). |

---

## 2. Cổng kiểm chứng & Phạm vi công thức

### Kiểm thử & CI ([.github/workflows/ci.yml](../.github/workflows/ci.yml))

- **CI trên `push` (`main`, `annotator-qclv1`, `feature/**`) & `pull_request`:**
  - **Backend:** `ruff check backend`, `pyright`, `manage.py check`, `manage.py check --deploy`, `manage.py makemigrations --check --dry-run`, `spectacular --validate --fail-on-warn --file docs/api/openapi.yaml` (`0` drift trên `126` path), `pytest -n auto --cov=... --cov-fail-under=75` (lần chạy đầy đủ gần nhất ghi nhận **421/421** pass trên PostgreSQL 17).
  - **Frontend:** `npx tsc -b --noEmit`, `npm run lint`, `npm test` (**74/74** Vitest across 14 test files — gồm SSR render test `mvpP1Components.test.tsx`, `qc2ReturnHelpers.test.ts`, `architecture.test.ts`), `npm run build`.
  - **Static security & Parity:** Semgrep (`semgrep test .semgrep` + `semgrep scan --error`), parity `16` `Cap` / `4` `Role` / `30` `guarded()` route.
  - **Playwright E2E (`e2e -n 0`):** **9** ca kiểm thử trong [test_roles_and_workflow.py](../e2e/test_roles_and_workflow.py) (`5` ca) và [test_mvp_p1_flows.py](../e2e/test_mvp_p1_flows.py) (`4` ca), phủ 4-role RBAC/`404` isolation, `confirm-qc2`, `QC2 Đạt mẫu`, full lifecycle, `Delivery` tạo & mở lại, `MembersPage` RBAC & offboard, `ConfigPages`, `JobsPage` `auto-assign` + `?status=unclear` + `JobIssuesPanel`.

### Độ phủ công thức đặc tả ([platform-spec.md](./platform-spec.md))

- **Nhóm P1 (MVP) — `60/62` khả dụng trên BE:** Trong `64` mã P1, có `2` mã `N/A` (`CL10`, `AU06`), `60` mã đã cài đặt (`CL02`/`CL05`/`CL11` phụ thuộc `AuditSample.checked_object_count` sync từ CVAT), và `2` mã đánh dấu `unavailable` (`TD04`, `TD12`).
- **Nhóm P2 — Chuyển Post-MVP:** Đã có sẵn `5/17` trên BE (`KPI10`, `CL09`, `DB05`, `CL13`, `DB01`) + `2` tạm tính (`NS01`, `NS03`); `10` hạng mục còn lại (`NS02`, `NS04`, `NS05`, `NS09`, `NS10`, `CL08`, `DB02`–`DB04`, `DA02`) và tab phân tích P2 chuyển sang [backlog.md §2](./backlog.md#2-post-mvp-backlog--p2-kpis-telemetry--extended-workflows-moved-from-mvp).

---

## 3. Ma trận theo dõi 10 nhóm MVP (BE ↔ FE Parity)

| Nhóm MVP | BE | FE | Trạng thái | Chi tiết thực tế & giới hạn |
| --- | :---: | :---: | --- | --- |
| **1. Tài khoản & phân quyền** | **96%** | **92%** | **Đạt MVP** | JWT `token_version`, `16` `Cap`, `404` isolation (`PQ01`), `POST .../offboard/`, `GET .../permission-matrix/`. UI: [MembersPage.tsx](../frontend/src/features/people/pages/MembersPage.tsx) (`OffboardMemberDialog`, `PermissionMatrixDrawer`), [AccountSettingsPage.tsx](../frontend/src/features/accounts/AccountSettingsPage.tsx), [CvatLinkPage.tsx](../frontend/src/features/cvat/pages/CvatLinkPage.tsx). E2E đã phủ guard 4 vai trò, `404`, matrix và offboard. |
| **2. Kết nối CVAT** | **94%** | **88%** | **Đạt UAT live CVAT** | Bỏ hoàn toàn ghi `stage`/`state` ra CVAT; outbound chỉ có job `assignee` (`CvatAssigneeOutbox`, worker-first `CVAT_OUTBOX_ON_COMMIT_LIMIT=0`/`10s`) và org `worker` invite. Có guard pre-label `BASELINE`, prefetch `REWORK`, `reevaluate_rejected` (chỉ PM, log `issue.reauthorize`). UI: [ConfigPages.tsx](../frontend/src/features/config/ConfigPages.tsx) (`CvatIntegrationPage` xem/retry outbox), [DashboardPage.tsx](../frontend/src/features/dashboard/DashboardPage.tsx) cảnh báo dead outbox. **Còn mở:** `S0` baseline & `T08` telemetry export (Post-MVP). |
| **3. Dự án, nhân sự & batch** | **95%** | **92%** | **Đạt MVP P1** | Có `Project.deadline`, `Dataset.deadline` (`BG01`), `Batch` (`team`, `deadline`, `assigned_at`, `auto_lock_overdue`), `issue_gate_enabled`, `annotator_wip_limit`, `qc1_wip_limit`, `auto_assign_on_*`, `Guidelines`, `Teams`. UI: [ProjectsPage.tsx](../frontend/src/features/data/pages/ProjectsPage.tsx), [TasksPage.tsx](../frontend/src/features/data/pages/TasksPage.tsx), [ConfigPages.tsx](../frontend/src/features/config/ConfigPages.tsx), [TeamBoardPage.tsx](../frontend/src/features/people/pages/TeamBoardPage.tsx). E2E đã phủ `ConfigPages` & `issue_gate_enabled`; chưa có E2E riêng cho sửa deadline. |
| **4. Giao việc & hàng đợi cá nhân** | **95%** | **82%** | **Đủ PM; Anno dùng CVAT** | BE đủ `claim`, `bulk-assign`, `auto-assign`, `bulk-move-batch`, `bulk-deadline`, `?issue=`, `?locked=1`, `count_sync_pending`. FE PM: [JobsPage.tsx](../frontend/src/features/data/pages/JobsPage.tsx) (`AutoAssignDialog`, `?status=unclear`, badge `"Chờ đồng bộ"`, `JobDrawer` + `RW05`). **Giới hạn FE:** [MyJobsPage.tsx](../frontend/src/features/anno/MyJobsPage.tsx) & [AnnoJobDrawer](../frontend/src/features/anno/components.tsx) chỉ có `"Mở CVAT"` (`startMyJob`), không có nút tự `claim` hay nộp trong app (phụ thuộc sync từ CVAT); Dispute UI hoãn Post-MVP. |
| **5. QC1 & rework** | **95%** | **80%** | **Issues & SLA đủ; chấm qua CVAT** | BE đủ `Qc1JobViewSet`, 4-eyes lịch sử + `JobIssue` stage-aware, Submit & Acceptance Gate, OPA tamper guard, `EscalationPolicy`. FE: [Qc1JobDrawer.tsx](../frontend/src/features/qc1/Qc1JobDrawer.tsx) & [JobIssuesPanel.tsx](../frontend/src/features/quality/components/JobIssuesPanel.tsx) đồng bộ/đánh dấu issue + recheck (ẩn `"Phản hồi"`). **Giới hạn FE:** [Qc1QueuePage.tsx](../frontend/src/features/qc1/Qc1QueuePage.tsx) & `Qc1JobDrawer` không có nút `"Đạt QC1"` / `"Trả về"` trong app — QC1 thao tác state trên CVAT rồi đồng bộ về; nút `reevaluate_rejected` chưa gắn lên UI. |
| **6. Chuyển QC1 → QC2** | **96%** | **92%** | **Ổn định** | `qc1_pass` và `cvat-sync` (`POST_QC1_CVAT_STATES`) đi thẳng `pending_qc2` và tạo `AuditSample`. Cầu `POST .../batches/{id}/confirm-qc2/` giữ cho batch `qc1_passed` cũ/seed và nối nút `"Xác nhận QC2"` trên [TasksPage.tsx](../frontend/src/features/data/pages/TasksPage.tsx) (đã qua E2E với `B04-QC1-Ready`). |
| **7. QC2 cấp frame** | **88%** | **90%** | **Chấm được trong app & CVAT** | BE `pick_frames`, `pick_auditor` lock `User`, `AuditSampleViewSet` 404 isolation, `pass_`/`reject` (`to='anno'`) prefetch `checked_object_count` từ CVAT ngoài transaction (`cvat-sync` `count_objects=True` cũng điền bù nếu chưa quay về annotation/rework/QC1). FE: [Qc2AuditPage.tsx](../frontend/src/features/qc2/Qc2AuditPage.tsx) có lưới frame, `"Mở CVAT"`, `"Đạt mẫu"` (đã qua E2E), `"Trả về"` ([Qc2ReturnDialog.tsx](../frontend/src/features/qc2/Qc2ReturnDialog.tsx) nhập lỗi cấu trúc: frame mẫu, `fail`/`edge`, `is_missing_object`, `cvat_object_id`, prefill từ `JobIssue`), và `JobIssuesPanel`. |
| **8. Deadline & tổng quan tiến độ** | **90%** | **88%** | **Đủ P1 BE + strip FE** | BE có `DA03`, `KPI05`/`06`/`11`, `RW03`/`05`/`06`, `NS07`/`08`, `CL02`/`CL05`/`CL11`, `Edge %`, `CL12` gate, `dead_outbox_count`; giữ `NS04`, `DB02`–`DB04` ở trạng thái `pending_definition`. FE: [DashboardPage.tsx](../frontend/src/features/dashboard/DashboardPage.tsx) & [QualityOverviewPage](../frontend/src/features/quality/ops/QualityPages.tsx) hiển thị P1 strip (`CL12`, `CL11` / `Quality CL`, `CL02` / `Lỗi cuboid`, `Edge %`); đã vá crash `formatNumber(null)` ở [KpiCard.tsx](../frontend/src/features/shell/KpiCard.tsx). `CL05` phân tách theo mức độ mới có ở API. |
| **9. Thông báo & lịch sử** | **95%** | **92%** | **Đạt MVP (#1–#10, #12–#14)** | `UserNotification`, `Announcement`, `ActivityLog` bất biến; đủ sự kiện thu hồi/giao lại kèm lý do, phân công QC1/QC2, sẵn sàng bàn giao (khớp cổng `CL12` + issue gate), trả sửa kèm `rework_scope`, escalation, dữ liệu bị chặn (Anno/QC1/QC2), deadline, và CVAT sync (`PENDING_QC1`/`REWORK`). Đã hợp nhất `/alerts/` + `AlertsBell` ([Header.tsx](../frontend/src/features/shell/Header.tsx)). `#11` (phân xử đa bên), `#15` (đổi Guideline), `PQ05` (retention 12 tháng) chuyển Backlog. |
| **10. Theo dõi bàn giao** | **96%** | **92%** | **Đạt MVP P1** | BE có `Delivery.create`, `update`, `reopen` + partial unique index `unique_active_delivery_per_batch`, `CL12` blocker, `DH07`. FE: [DeliveryPage.tsx](../frontend/src/features/projects/pages/DeliveryPage.tsx) nối đủ tạo bàn giao, cập nhật phản hồi, `ReopenDeliveryDialog`, lý do `CL12` & lỗi nghiêm trọng đang mở. Đã qua E2E tạo & mở lại bàn giao. |

---

## 4. Công việc đã chốt & Việc còn mở

### Đã hoàn tất đến hiện tại

- [x] **Backend P1, khóa DB, RBAC & bảo mật:** 4 vai trò phẳng, parity `16` `Cap` / `4` `Role`, khóa chuẩn PostgreSQL `Dataset → Batch → AuditSample → Job → JobIssue → ReviewError → AnnotatorRequest`, `JobIssue` 2 cổng + OPA tamper guard, bỏ `push_job_stage_quietly` khỏi mọi mutator workflow, [api/openapi.yaml](./api/openapi.yaml) `0-drift`, `Semgrep` + `ast-grep` sạch.
- [x] **Hợp nhất giao diện `uxui.pdf` & nối control P1 không-tranh-chấp (`BL-MVP-02`):** Chuyển [router.tsx](../frontend/src/app/router.tsx) sang các trang mới, ẩn UI tranh chấp/dispute, giữ `confirm-qc2` bridge trên `TasksPage`, nối `Delivery.reopen`, `offboardMember`, `PermissionMatrixDrawer`, `Project`/`Dataset` `deadline`, `auto-assign`, `cvat-outbox` retry, `?status=unclear`, `JobIssuesPanel`, QC2 `"Đạt mẫu"`/`"Trả về"`, và vá `KpiCard`/`formatNumber(null)`.
- [x] **Đối soát tài liệu & rules:** Cập nhật [platform-spec.md](./platform-spec.md), [backlog.md](./backlog.md) và [.agents/rules/domain-invariants.md](../.agents/rules/domain-invariants.md) khớp luồng tuyến tính `QC1 → QC2`, biên CVAT chỉ ghi `assignee`/`worker`, và phạm vi hoãn Dispute UI.
- [x] **Nghiệm thu CVAT gốc thật (`NT02` — API + UAT trình duyệt 4 vai trò):** Đã xác minh trực tiếp 4 vai trò trên `CVAT 2.82.1` + `cvat_opa` (org `vanohub-e2e`, job `49`, issues `#1573`–`#1576`): `sync_organizations`, `cvat-sync`, pre-label `BASELINE`, PM `reevaluate_rejected`, prefetch `REWORK`, `Mở CVAT` (`startQc1Job`), CVAT `annotation/completed` & `validation/completed`, `Qc2AuditPage Đạt mẫu → APPROVED`, và `CvatAssigneeOutbox`.
- [x] **Diễn tập Production cô lập (`BL-MVP-03` / `T06`):** Boot cô lập [docker-compose.prod.yml](../docker-compose.prod.yml) (`db`, `backend` gunicorn, `web` nginx + `X-Forwarded-Proto: https`, `worker` `worker_loop.sh`) và diễn tập dump/restore bằng [scripts/backup_pg.sh](../scripts/backup_pg.sh) + `pg_restore`.
- [x] **Mở rộng kiểm thử FE & Playwright E2E:** Vitest đạt **74/74** (gồm SSR render test `mvpP1Components.test.tsx`, `qc2ReturnHelpers.test.ts`, `architecture.test.ts`) và Playwright E2E đạt **9/9** (thêm `test_mvp_p1_flows.py` phủ `Delivery` tạo/mở lại, `MembersPage` RBAC/offboard, `ConfigPages`, `JobsPage` `auto-assign`/`?status=unclear`/`JobIssuesPanel`).

### Vẫn còn mở (Không được đánh dấu xong)

- [ ] **Hạ tầng production thực tế (ngoài compose cục bộ):** Dựng reverse proxy TLS thật (chứng chỉ/domain prod) trước `web:80`, và cân nhắc chạy `uv add gunicorn` để pin WSGI server vào [pyproject.toml](../pyproject.toml) / `uv.lock` nếu triển khai air-gapped.
- [ ] **Dọn nợ kỹ thuật FE (Clean-up):** Quyết định xóa hoặc lưu trữ các file trang/panel cũ trước `uxui.pdf` (như `BatchesPage.tsx`, `DatasetsPage.tsx`, `AnnotatorRequestsPage.tsx`, `Qc1WorkPage.tsx`, `AuditWorkPage.tsx`, `TeamsPage.tsx`, `OverviewPage.tsx`…) không còn được [router.tsx](../frontend/src/app/router.tsx) dùng (kiểm tra các unit test/helper đang import từ thư mục cũ trước khi xóa).
- [ ] **Hạng mục Post-MVP ([backlog.md §2](./backlog.md#2-post-mvp-backlog--p2-kpis-telemetry--extended-workflows-moved-from-mvp)):** Giao diện phản hồi/tranh chấp Annotator (`AnnotatorRequestsPage`, nút `"Phản hồi"`), nút UI `reevaluate_rejected` trên `JobIssuesPanel`, P2 KPI (`NS02`, `NS04`, `NS05`, `NS09`, `NS10`, `CL08`, `DB02`–`DB04`, `DA02`), `T08` (`events/export`), `Wave 2 D1–D6`, `CS04`, `PQ05`, và `BL-P2-AUTH`.

---

## 5. Ghi chú công thức chỉ số chất lượng chính ([platform-spec.md](./platform-spec.md))

- **First Pass Yield (`CL01`):**
  $$\text{CL01} = \frac{\text{Job đạt QC1 ngay lần kiểm đầu}}{\text{Tổng job đã có kết quả kiểm QC1 lần đầu}} \times 100\%$$
  Dùng `Job.first_qc1_result` bất biến + fallback lịch sử an toàn loại trừ nhánh CVAT `annotation/rejected` trước QC1; đồng nhất trên `ProjectOverviewView`, `AnnotatorDashboardView`, `Qc1SummaryView`, `QualityOverviewView` và `MyDashboardView` (`/my/dashboard/`).
- **Defect Error Rate (`CL02`) & theo mức độ (`CL05`):**
  $$\text{CL02} = \frac{\text{Số cuboid duy nhất có verdict = Fail (không bị void)}}{N_{\text{checked}} + N_{\text{missing}}} \times 100\%$$
  - Tổng hợp trên **mẫu `AuditSample` đã chốt mới nhất mỗi job** (toàn thời gian, không bị cắt bởi `?period=`).
  - `CL05` quy mỗi cuboid `FAIL` duy nhất về mức độ **cao nhất** (`critical > major > minor`).
  - Trả `status = "pending_definition"` (`value = null`) khi không có mẫu chốt mới nhất nào có `checked_object_count` hoặc khi $N_{\text{checked}} + N_{\text{missing}} = 0$ (kèm `empty_measured_population` / `evidence_overflow`).
  - Luôn trả `measured_samples` / `total_decided_samples` khi độ phủ một phần; cổng `CL12` chặn `incomplete_sample_coverage` cho batch gắn CVAT.
- **Quality CL (`CL11`):**
  $$\text{CL11} = \frac{\text{Cuboid Pass} + \text{Cuboid Edge}}{N_{\text{checked}} + N_{\text{missing}}} \times 100\% = 100\% - \text{CL02}$$
  Cùng phạm vi mẫu đo và điều kiện fallback như `CL02`; khi `evidence_overflow = True` vẫn bảo toàn $\max(0, 100\% - \text{CL02})$ và bật cờ `evidence_overflow = True`; đi kèm chỉ số phụ `Edge %`.
