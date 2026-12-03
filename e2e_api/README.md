# VanoHub <-> CVAT E2E REST API Test Suite (Mock PostgreSQL 17 DB)

Bộ kiểm thử REST API đầu cuối xác minh toàn bộ luồng **Issue Logger LiDAR 2D/3D (Mục 83–98)**, quy tắc **`Anno -> QC1 -> QC2`** (QC1/QC2/PM không sửa hộ Annotator, QC2 có lỗi trả cả job về thẳng Annotator), khóa chống sửa/xóa `CvatIssue`, FPY Snapshot vòng 0 bất biến và FPY 3 cấp trên cơ sở dữ liệu mock PostgreSQL 17 độc lập (`vanohub-e2e-pg17`).

## Cấu hình Mock DB (được giữ nguyên sau khi chạy test)

- **Docker container:** `vanohub-e2e-pg17` (`postgres:17`)
- **Host / Port:** `127.0.0.1:55433`
- **Database / User / Password:** `vanohub_e2e` / `vanohub` / `vanohub_e2e_pw`
- **Tài khoản test 4 vai trò (tạo sẵn trong mock DB, mật khẩu `Demo@12345`):**
  - `api_pm` (`project_manager`)
  - `api_qc2` (`qc2`)
  - `api_qc1` (`qc1`)
  - `api_qc1_other` (`qc1`)
  - `api_anno` (`annotator`)
  - `api_outsider` (không có quyền trên dự án -> nhận `404`)

> **Lưu ý:** Container `vanohub-e2e-pg17` hoàn toàn tách biệt với DB dev (`vanohub-db-1` cổng `5432`) và **không bị xóa** sau khi chạy pytest để phục vụ kiểm thử tiếp theo.

## Cách chạy

```bash
# 1. Đảm bảo CVAT (:8080) đang chạy
curl -fsS http://localhost:8080/api/server/about

# 2. Chạy toàn bộ E2E API test suite (tự bật mock DB vanohub-e2e-pg17 và server :8001 nếu chưa chạy)
/media/bang/Work/projects/vanohub/.venv/bin/pytest -c e2e_api/pytest.ini e2e_api -v
```

Tùy chọn biến môi trường:
- `CVAT_UI_URL` (mặc định `http://localhost:8080`)
- `VANOHUB_E2E_URL` (mặc định `http://127.0.0.1:8001/api`)
- `E2E_PG_CONTAINER` (mặc định `vanohub-e2e-pg17`), `E2E_PG_PORT` (mặc định `55433`)
