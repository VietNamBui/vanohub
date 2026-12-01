# Gộp `annotator-qclv1` vào `main` — phần đã vào và phần làm tiếp sau

Ngày gộp: 01/12/2026. Đã thống nhất với người viết nhánh `annotator-qclv1`.

## Quyết định

- `main` = `feature/project-manager` (trọng tâm: giao diện + backend) **gộp** `annotator-qclv1`
  (nhánh này đã chứa toàn bộ `feature/pending-post-mvp`) bằng **một merge commit**.
- Chỗ hai nhánh xung đột (89 file, 314 chỗ): **lấy code của `feature/project-manager`**.
- Phần của `annotator-qclv1` **chạy được cùng code `main`** thì giữ; phần **phụ thuộc thiết kế khác**
  (model, package, thư viện chưa có) thì **tách ra làm tiếp sau** — danh sách bên dưới.
- Vì đã có merge commit, Git coi 58 commit của `annotator-qclv1` là đã gộp: **không `git merge` lại được**.
  Lấy lại phần đã tách bằng cách lấy file từ commit cuối của nhánh đó (`5386c96`):
  ```bash
  git checkout 5386c96 -- backend/quality/issues      # ví dụ
  ```
  Nhánh `annotator-qclv1` / `feature/pending-post-mvp` vẫn giữ nguyên trên GitHub.

## Kiểm tra sau khi gộp

| | Kết quả |
|---|---|
| Backend `manage.py check`, `makemigrations --check` | Không lỗi, không thiếu migration |
| Backend `manage.py test` | 168 test qua (159 cũ + 9 của `issue_envelope`) |
| Frontend `tsc -b`, `npm run lint` | 0 lỗi |
| Frontend `npm test` (Vitest) | 8 test qua |
| Frontend `npm run build` | Thành công |

## Thiết kế `main` đang dùng (từ `feature/project-manager`)

| Mảng | Trên `main` |
|---|---|
| Màn Annotator / QC1 / QC2 / PM | `frontend/src/features/{anno,qc1,qc2,dashboard,data,people,…}` |
| Luồng QC | Đạt / Trả về làm **trên CVAT**; QC2 ở stage `validation`; acceptance · completed = đã duyệt |
| Sản lượng / KPI | `jobs.ObjectCountLog` (đếm lại mỗi lần Anno lưu trên CVAT, tính phần chênh) |
| Lỗi từ QC | `jobs.CvatIssue` (đồng bộ issue CVAT) |
| Auto QC 2D | `cvat_integration/auto_qc.py` (tool `cvat-auto-qc`) |
| Tốc độ object/h | `analytics/working_time.py` (ClickHouse của CVAT, chỉ đọc) |
| Thành viên CVAT | `cvat_integration/membership.py` |
| Migration | Chuỗi của `feature/project-manager` (accounts ≤0007, jobs ≤0012, projects ≤0012, quality ≤0006) |

## Phần của `annotator-qclv1` ĐÃ vào `main`

| Nhóm | File | Ghi chú |
|---|---|---|
| Backend tiện ích | `accounts/datetime_utils.py`, `accounts/pagination.py`, `accounts/validation.py`, `config/exceptions.py`, `config/views.py` (health probe), `quality/issue_envelope.py` (+ test), `backend/conftest.py` | **Chưa nối** vào settings / URL — nối khi dùng (`EXCEPTION_HANDLER`, route health) |
| Frontend thành phần | `layouts/QuickSearchModal.tsx`, `layouts/SupportCenterDrawer.tsx`, `shared/components/ui/{ProjectBreadcrumb,SearchableSelect,Slideover}.tsx`, `shared/utils/cvat.ts` | Chưa gắn vào màn nào |
| Frontend test | Vitest (`npm test`), `shared/api/errors.test.ts`, `shared/api/tokenStorage.test.ts`, `shared/utils/cvat.test.ts` | |
| CI | `.github/workflows/ci.yml` | **Đã chỉnh** cho `main`: backend `check` + `makemigrations --check` + `manage.py test`; frontend tsc + lint + Vitest + build |
| Python / uv | `pyproject.toml`, `uv.lock` | CI dùng uv; `backend/Pipfile` vẫn giữ cho máy dev |
| Docker / deploy | `Dockerfile`, `frontend/Dockerfile`, `.dockerignore`, `docker-compose.prod.yml`, `deploy/*`, `scripts/*` | `deploy/worker_loop.sh` đã **bỏ** bước `drain_cvat_outbox` (chưa có outbox) |
| Công cụ | `.semgrep/*`, `.semgrepignore`, `.pre-commit-config.yaml` | Chưa chạy trong CI |
| Tài liệu | `docs/platform-spec.md`, `docs/api/*`, `docs/refactoring/*`, `docs/backlog.md`, `docs/mvp-checklist.md`, `AGENTS.md`, `ARCHITECTURE.md`, `.agents/*` | **Mô tả thiết kế của `annotator-qclv1`** — chỗ khác `main` thì theo bảng "Thiết kế `main` đang dùng" |
| E2E | `e2e/*` (Playwright) | Viết theo luồng của `annotator-qclv1`, chưa chạy trong CI |

## Phần của `annotator-qclv1` TÁCH RA làm tiếp sau

Lấy lại bằng `git checkout 5386c96 -- <đường dẫn>`.

### Backend

| Tính năng | Đường dẫn (trên `5386c96`) | Lý do tách / việc cần làm |
|---|---|---|
| Sổ sản lượng theo ngày, KPI | `jobs.DailyOutputRecord`, `analytics/kpi.py`, `analytics/quality_metrics.py`, `jobs/services.py` | **Trùng** `ObjectCountLog` — chọn một |
| Ghi lỗi QC (issue logger, two-gate, OPA) | `quality/issues/*`, `quality/qc1.py`, model `JobIssue`, `ErrorVerdict` | **Trùng** một phần `CvatIssue` + luồng QC trên CVAT |
| Outbox assignee | `CvatAssigneeOutbox`, `drain_cvat_outbox`, `cvat_integration/sync/*` | `main` đẩy assignee trực tiếp |
| Tách views thành package | `jobs/views/`, `projects/views/`, `quality/views/`, `analytics/views/` | Không đặt cạnh `views.py` (Python ưu tiên package → hỏng import). Tách `views.py` của `main` theo cùng cách nếu muốn |
| Tự giao job, WIP limit | `jobs/auto_assign.py` | Cần trường model mới |
| Thông báo lưu DB | `projects/notifications.py`, `projects/services.py`, `UserNotification`, `AnnouncementRead` | `main` tính alert trực tiếp (`shell_views.py`) |
| OpenAPI | `config/schema.py` (drf-spectacular), bước drift check trong CI | Thêm `drf-spectacular` vào settings, sinh lại `docs/api/openapi.yaml` |
| Kiểu dữ liệu CVAT | `cvat_integration/schemas.py` (pydantic) | Cần thêm `pydantic` vào môi trường dev |
| Test theo thiết kế cũ | `config/test_api_boundaries.py`, `jobs/test_auto_assign_prototype.py`, `projects/test_integrity.py`, `quality/test_issues.py`, `quality/test_linear_ops_contracts.py` | Viết lại khi chuyển tính năng tương ứng |
| Trường model / migration | Migration `accounts` 0006–0010, `jobs` 0008–0017, `projects` 0009–0017, `quality` 0004–0010, `cvat_integration` 0002, `teams` 0003 | **Trùng số** với `main`. Không chép — sửa model rồi `makemigrations` để nối tiếp chuỗi `main` |

### Frontend

| Tính năng | Đường dẫn (trên `5386c96`) |
|---|---|
| Panel issue 4 vai trò | `features/quality/components/JobIssuesPanel.tsx`, `features/quality/issueHelpers.ts` |
| Trang Delivery, nhật ký hoạt động | `features/projects/pages/DeliveryPage.tsx`, `ActivityLogPage.tsx` |
| Helper / chip lỗi | `features/jobs/{jobHelpers.ts,components/ReviewErrorChips.tsx}`, `features/projects/projectHelpers.ts`, `features/qc2/qc2ReturnHelpers.ts`, `features/analytics/analyticsHelpers.ts` |
| Tách code theo trang | `app/lazyPages.ts` |
| Test theo thiết kế cũ | `architecture.test.ts` (yêu cầu bỏ Ant Design — `main` vẫn dùng), `rbac.test.ts` (15 quyền — `main` có 16), `uiPrimitives.test.tsx`, `jobs.test.tsx`, `mvpP1Components.test.tsx`, `shell/alerts.test.ts`, … |

### Công cụ trong CI

Ruff, Pyright, pytest + coverage 75%, OpenAPI drift, Semgrep, E2E Playwright — bật lại từng bước khi code trên `main` đáp ứng.

## Database dev

Máy đang chạy migration theo chuỗi `annotator-qclv1` phải **dựng lại database** theo `main`
(chuỗi migration hai nhánh khác nhau dù trùng số).

## Cách làm tiếp đề xuất

1. Nhánh mới từ `main` cho từng tính năng.
2. `git checkout 5386c96 -- <đường dẫn>`, sửa cho khớp `main`, `makemigrations` nếu đổi model.
3. `python manage.py test` + `npx tsc -b` + `npm run lint` + `npm test`, rồi Pull Request vào `main`.
4. Ưu tiên: nối các tiện ích đã có (exception handler, health route, phân trang), bật Ruff/Pyright, OpenAPI.
   Phần **trùng thiết kế** (sổ sản lượng, issue logger, luồng QC có nút) cần cả nhóm chọn một hướng trước.
