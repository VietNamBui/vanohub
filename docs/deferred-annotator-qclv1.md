# Phần tách ra từ `annotator-qclv1` — làm tiếp sau

Ngày gộp vào `main`: 01/12/2026. Đã thống nhất với người viết nhánh `annotator-qclv1`.

## Quyết định

- `main` lấy **`feature/project-manager` làm trọng tâm** (giao diện + backend).
- Nhánh `annotator-qclv1` (đã chứa toàn bộ `feature/pending-post-mvp`) **không gộp lịch sử** vào `main`, mà **giữ nguyên** để
  chuyển dần từng phần sang. Lý do: hai nhánh làm lại cùng các tính năng theo hai thiết kế khác nhau
  (89 file xung đột, 314 chỗ xung đột, migration trùng số ở 4 app). Một merge commit "giả" sẽ khiến Git coi 58 commit
  của nhánh kia là đã gộp → sau này không `git merge` lại được.
- Hai nhánh tách ra từ cùng commit `24ca99c`. Không xoá `annotator-qclv1` / `feature/pending-post-mvp`.

## Những gì `main` đang dùng (thiết kế của `feature/project-manager`)

| Mảng | Trên `main` |
|---|---|
| Màn Annotator / QC1 / QC2 / PM | `frontend/src/features/{anno,qc1,qc2,dashboard,data,people,…}` |
| Luồng QC | Đạt / Trả về làm **trên CVAT**; QC2 ở stage `validation`; acceptance · completed = đã duyệt |
| Sản lượng / KPI | `jobs.ObjectCountLog` (đếm lại mỗi lần Anno lưu trên CVAT, tính phần chênh) |
| Lỗi từ QC | `jobs.CvatIssue` (đồng bộ issue CVAT) → "Số lỗi sai", danh sách issue khi bị trả về |
| Auto QC 2D | `cvat_integration/auto_qc.py` (tool `cvat-auto-qc`), chỉ hỗ trợ Anno |
| Tốc độ object/h | `analytics/working_time.py` (ClickHouse của CVAT, chỉ đọc) |
| Thành viên CVAT | `cvat_integration/membership.py` (tự thêm vào CVAT organization) |

## Phần của `annotator-qclv1` cần làm tiếp

Mỗi mục: nơi nằm trên nhánh `annotator-qclv1`, và việc cần làm khi chuyển sang `main`.

### Backend

| Tính năng | Trên `annotator-qclv1` | Ghi chú khi chuyển |
|---|---|---|
| Sổ sản lượng theo ngày | `jobs.DailyOutputRecord`, `analytics/kpi.py` | **Trùng** với `ObjectCountLog` — chọn một, không giữ cả hai |
| Ghi lỗi QC (issue logger, two-gate, chống sửa issue / OPA) | `quality/issues/*`, `quality/issue_envelope.py`, `quality/qc1.py` | **Trùng** một phần với `CvatIssue` + luồng QC trên CVAT |
| Outbox đẩy assignee sang CVAT | `cvat_integration.CvatAssigneeOutbox`, `drain_cvat_outbox` | `main` đẩy assignee trực tiếp (`assignee.py`) |
| Tách views / sync thành package | `jobs/views/`, `projects/views/`, `quality/views/`, `analytics/views/`, `cvat_integration/sync/` | **Không đặt cạnh** `views.py` / `sync.py` hiện có (Python ưu tiên package → hỏng import) |
| Tự giao job khi nộp, WIP limit | `jobs/auto_assign.py`, `Project.annotator_wip_limit`, `auto_assign_on_submit` | Chưa có trên `main` |
| Thông báo (UserNotification, đã đọc) | `projects/notifications.py`, model `UserNotification`, `AnnouncementRead` | `main` dùng alert tính trực tiếp (`shell_views.py`) |
| Chuẩn hoá thời gian RFC 3339 / múi giờ VN | `accounts/datetime_utils.py` | Độc lập — chuyển được sớm |
| Phân trang, kiểm tra dữ liệu, xử lý lỗi API | `accounts/pagination.py`, `accounts/validation.py`, `config/exceptions.py` | Độc lập — chuyển được sớm |
| OpenAPI (drf-spectacular) | `config/schema.py`, `docs/api/openapi.yaml` | Sinh lại theo API trên `main` |
| Health probe | `config/views.py` | Độc lập |
| Token version (đăng xuất mọi nơi) | `User.token_version` | Độc lập |

### Frontend

| Tính năng | Trên `annotator-qclv1` |
|---|---|
| Panel issue 4 vai trò | `features/quality/components/JobIssuesPanel.tsx`, `issueHelpers.ts` |
| Tìm nhanh, trung tâm hỗ trợ | `layouts/QuickSearchModal.tsx`, `layouts/SupportCenterDrawer.tsx` |
| Trang Delivery, nhật ký hoạt động | `features/projects/pages/DeliveryPage.tsx`, `ActivityLogPage.tsx` |
| Thành phần UI dùng chung | `shared/components/ui/{SearchableSelect,Slideover,ProjectBreadcrumb}.tsx` |
| Tách code theo trang (lazy) | `app/lazyPages.ts` |
| Bộ test Vitest | `*.test.ts(x)` |

### Hạ tầng, kiểm thử, tài liệu

| Mục | Trên `annotator-qclv1` | Ghi chú |
|---|---|---|
| CI | `.github/workflows/ci.yml` (Ruff, Pyright, pytest + coverage 75%, OpenAPI drift, Vitest, Semgrep) | Chỉnh theo code `main` trước khi bật, nếu không CI đỏ |
| Quản lý gói Python bằng uv | `pyproject.toml`, `uv.lock` | `main` đang dùng `backend/Pipfile` |
| Docker / deploy | `Dockerfile`, `frontend/Dockerfile`, `docker-compose.prod.yml`, `deploy/*`, `scripts/*` | Phụ thuộc `drain_cvat_outbox` |
| E2E | `e2e/*` (Playwright) | Viết lại theo luồng trên `main` |
| Semgrep, pre-commit | `.semgrep/*`, `.pre-commit-config.yaml` | |
| Tài liệu | `docs/platform-spec.md`, `docs/api/*`, `docs/refactoring/*`, `AGENTS.md`, `ARCHITECTURE.md`, `.agents/*` | Mô tả kiến trúc của nhánh kia — cập nhật khi chuyển |

## Migration

Hai nhánh dùng **cùng số migration cho nội dung khác nhau**:

| App | `main` | `annotator-qclv1` |
|---|---|---|
| `accounts` | 0006–0007 | 0006–0010 |
| `jobs` | 0008–0012 | 0008–0017 |
| `projects` | 0009–0012 | 0009–0017 |
| `quality` | 0004–0006 | 0004–0010 |
| `cvat_integration` | — | 0002 |
| `teams` | — | 0003 |

Khi chuyển một tính năng: **không chép file migration của nhánh kia**. Sửa model trên `main` rồi chạy
`python manage.py makemigrations` để sinh migration mới nối tiếp chuỗi của `main`.
Database dev đang chạy theo chuỗi migration của `annotator-qclv1` phải dựng lại theo `main`.

## Cách làm tiếp đề xuất

1. Tạo nhánh mới từ `main` cho từng tính năng (vd. `feature/datetime-utils`, `feature/ci`).
2. Lấy file từ nhánh cũ: `git checkout annotator-qclv1 -- <đường dẫn>`, sửa cho khớp `main`, sinh migration mới.
3. Chạy test backend (`python manage.py test`) + frontend (`npx tsc -b`, `npm run lint`), rồi mở Pull Request vào `main`.
4. Ưu tiên phần **độc lập** trước: datetime utils, phân trang / xử lý lỗi API, health probe, token version, CI.
   Phần **trùng thiết kế** (sổ sản lượng, issue logger, luồng QC) cần cả nhóm chọn một hướng trước khi chuyển.
