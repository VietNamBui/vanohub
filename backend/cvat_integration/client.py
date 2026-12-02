"""Client gọi CVAT REST API.

Ghi sang CVAT: assignee + stage/state của job (assignee.py, workflow.py), tạo / đổi tên organization.

Tách riêng file này vì đây là code kỹ thuật (HTTP, xác thực, phân trang), không phải
nghiệp vụ Vanohub. Nhờ vậy test có thể thay client giả mà không cần CVAT thật.

Cấu hình qua biến môi trường (backend/.env):
- CVAT_URL: địa chỉ backend gọi tới, vd. http://localhost:8080
- CVAT_ACCESS_TOKEN (Personal Access Token) hoặc CVAT_USERNAME + CVAT_PASSWORD
"""

import ipaddress
import json as json_module
import logging
import re
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

import requests
from django.conf import settings

from config.settings import redact_secrets

logger = logging.getLogger(__name__)

MAX_PAGES = 1000
DEFAULT_MAX_RESPONSE_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_REQUEST_DURATION = 120.0
_STREAM_CHUNK_SIZE = 65536
_HOST_LABEL_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?$"
)


class CvatError(Exception):
    """Lỗi khi gọi CVAT — view sẽ chuyển thành thông báo dễ hiểu cho người dùng."""


class CvatNotFoundError(CvatError):
    """Tài nguyên không còn tồn tại trên CVAT (HTTP 404)."""


_URL_RE = re.compile(r"https?://[^\s,;:]+")
_SECRET_RE = re.compile(r"(?i)\b(token|password|secret|authorization)\s*([=:])\s*([^\s,;'\"&]+)")


def sanitize_cvat_gateway_error(exc: CvatError) -> str:
    """Ẩn URL nội bộ và chuỗi bí mật trước khi trả thông báo lỗi 502 cho client."""
    redacted = redact_secrets(str(exc))
    redacted = _SECRET_RE.sub(r"\1\2[REDACTED]", redacted)
    return _URL_RE.sub("[CVAT]", redacted)


def _validate_base_url(base_url: str) -> None:
    """Kiểm tra CVAT_URL: chỉ chấp nhận http(s)://<host>[:port][/path], không chứa credentials/query/fragment."""
    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in base_url):
        raise CvatError("CVAT_URL không hợp lệ: cần dạng http(s)://<host>.")
    try:
        parsed = urlparse(base_url)
        port = parsed.port
    except ValueError as exc:
        raise CvatError("CVAT_URL không hợp lệ: cần dạng http(s)://<host>.") from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise CvatError("CVAT_URL không hợp lệ: cần dạng http(s)://<host>.")
    if parsed.username is not None or parsed.password is not None:
        raise CvatError("CVAT_URL không được chứa thông tin đăng nhập trong URL.")
    if parsed.query or parsed.fragment or "?" in base_url or "#" in base_url:
        raise CvatError("CVAT_URL không được chứa query string hoặc fragment.")
    if port is not None and not (1 <= port <= 65535):
        raise CvatError("CVAT_URL không hợp lệ: port ngoài phạm vi 1..65535.")
    if getattr(settings, "CVAT_REQUIRE_HTTPS", False) and parsed.scheme != "https":
        raise CvatError("CVAT_URL phải dùng https:// khi CVAT_REQUIRE_HTTPS=True.")


def _parse_host_header(raw_host: str) -> tuple[str, str]:
    """Phân tích và kiểm tra định dạng CVAT_HOST_HEADER (<host>[:port]), trả về (host_header, hostname)."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_host):
        raise CvatError("CVAT_HOST_HEADER chứa ký tự điều khiển không hợp lệ.")
    host = raw_host.strip()
    if not host or any(ch.isspace() for ch in host) or any(ch in host for ch in ("/", "\\", "@", "?", "#")):
        raise CvatError("CVAT_HOST_HEADER không hợp lệ.")
    try:
        parsed = urlparse(f"http://{host}")
        port = parsed.port
    except ValueError as exc:
        raise CvatError("CVAT_HOST_HEADER không hợp lệ: cần dạng <host>[:port].") from exc
    invalid_parts = (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
        or (port is not None and not (1 <= port <= 65535))
    )
    if invalid_parts:
        raise CvatError("CVAT_HOST_HEADER không hợp lệ: cần dạng <host>[:port].")
    hostname = parsed.hostname
    assert hostname is not None
    if host.startswith("["):
        if port is None and not host.endswith("]"):
            raise CvatError("CVAT_HOST_HEADER không hợp lệ: địa chỉ IPv6 sai định dạng.")
        try:
            ipaddress.ip_address(hostname)
        except ValueError as exc:
            raise CvatError("CVAT_HOST_HEADER không hợp lệ: địa chỉ IPv6 sai định dạng.") from exc
    elif ":" in host and port is None:
        raise CvatError("CVAT_HOST_HEADER không hợp lệ: cần dạng <host>[:port].")
    elif not _HOST_LABEL_RE.fullmatch(hostname):
        raise CvatError("CVAT_HOST_HEADER không hợp lệ: tên miền sai định dạng.")
    return host, hostname


def _validate_host_header(raw_host: str, *, base_url: str) -> str:
    """Validate optional CVAT_HOST_HEADER against CRLF, whitespace, userinfo/path injection, and invalid host[:port]."""
    if not raw_host:
        return ""
    host, hostname = _parse_host_header(raw_host)
    parsed_base = urlparse(base_url)
    if parsed_base.scheme == "https" and parsed_base.hostname and parsed_base.hostname.lower() != hostname.lower():
        logger.warning(
            "CVAT_HOST_HEADER (%s) differs from HTTPS CVAT_URL host (%s); TLS SNI uses CVAT_URL hostname.",
            hostname,
            parsed_base.hostname,
        )
    return host


class CvatClient:
    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        username: str | None = None,
        password: str | None = None,
        timeout: float | int | None = 15,
        max_duration_seconds: float | None = None,
        max_response_bytes: int | None = None,
    ) -> None:
        self.base_url = (base_url or settings.CVAT_URL or "").rstrip("/")
        if not self.base_url:
            raise CvatError("Chưa cấu hình CVAT_URL trong backend/.env.")
        _validate_base_url(self.base_url)

        raw_host_header = getattr(settings, "CVAT_HOST_HEADER", "")
        host_header = _validate_host_header(
            raw_host_header if isinstance(raw_host_header, str) else str(raw_host_header),
            base_url=self.base_url,
        )

        self.timeout: float | int = 15 if timeout is None else timeout
        self._last_response_bytes = 0
        self.max_duration_seconds = float(
            max_duration_seconds
            if max_duration_seconds is not None
            else getattr(settings, "CVAT_MAX_REQUEST_DURATION", DEFAULT_MAX_REQUEST_DURATION)
        )
        self.max_response_bytes = int(
            max_response_bytes
            if max_response_bytes is not None
            else getattr(settings, "CVAT_MAX_RESPONSE_BYTES", DEFAULT_MAX_RESPONSE_BYTES)
        )
        self.session = requests.Session()
        self.session.trust_env = False
        if host_header:
            self.session.headers["Host"] = host_header
        self._configure_auth(token, username, password)

    def _configure_auth(
        self,
        token: str | None,
        username: str | None,
        password: str | None,
    ) -> None:
        if token is not None:
            resolved_token = token.strip()
        elif username and password:
            resolved_token = ""
        else:
            resolved_token = (settings.CVAT_ACCESS_TOKEN or "").strip()
        resolved_username = username or settings.CVAT_USERNAME
        resolved_password = password or settings.CVAT_PASSWORD
        if resolved_token:
            if any(ch.isspace() or ord(ch) < 33 or ord(ch) > 126 for ch in resolved_token):
                raise CvatError("Access Token CVAT chứa ký tự không hợp lệ.")
            self.session.headers["Authorization"] = f"Bearer {resolved_token}"
            return
        if token is not None and not (username and password):
            raise CvatError("Access Token CVAT chứa ký tự không hợp lệ.")
        if resolved_username and resolved_password:
            self.session.auth = (resolved_username, resolved_password)
            return
        raise CvatError("Chưa cấu hình tài khoản CVAT (CVAT_ACCESS_TOKEN hoặc CVAT_USERNAME/CVAT_PASSWORD).")

    def close(self) -> None:
        self.session.close()

    def __enter__(self) -> CvatClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _check_content_length(self, response: Any, path: str, max_bytes: int) -> None:
        raw_headers = getattr(response, "headers", None)
        if not isinstance(raw_headers, Mapping):
            return
        raw_len = raw_headers.get("Content-Length")
        if isinstance(raw_len, (int, str)) and not isinstance(raw_len, bool):
            len_str = str(raw_len).strip()
            if len_str.isdigit() and int(len_str) > max_bytes:
                raise CvatError(f"Phản hồi CVAT vượt quá giới hạn dung lượng cho {path}.")

    def _read_streaming_json(
        self,
        response: requests.Response,
        path: str,
        *,
        max_bytes: int,
        timeout: float | int | None = None,
    ) -> Any:
        deadline = (time.monotonic() + float(timeout)) if timeout else None
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_content(chunk_size=_STREAM_CHUNK_SIZE):
            if deadline is not None and time.monotonic() >= deadline:
                raise CvatError(f"Hết thời gian đọc phản hồi CVAT cho {path}.")
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise CvatError(f"Phản hồi CVAT vượt quá giới hạn dung lượng cho {path}.")
            chunks.append(chunk)
        if total == 0:
            self._last_response_bytes = 0
            return None
        self._last_response_bytes = total
        try:
            return json_module.loads(b"".join(chunks).decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise CvatError(f"CVAT trả JSON không hợp lệ cho {path}") from exc

    def _read_json_body(
        self,
        response: Any,
        path: str,
        *,
        max_bytes: int,
        timeout: float | int | None = None,
    ) -> Any:
        self._check_content_length(response, path, max_bytes)
        if isinstance(response, requests.Response):
            return self._read_streaming_json(response, path, max_bytes=max_bytes, timeout=timeout)

        content = getattr(response, "content", b"")
        if isinstance(content, (bytes, bytearray)):
            self._last_response_bytes = len(content)
            if len(content) > max_bytes:
                raise CvatError(f"Phản hồi CVAT vượt quá giới hạn dung lượng cho {path}.")
            if not content:
                return None
        try:
            return response.json()
        except ValueError as exc:
            raise CvatError(f"CVAT trả JSON không hợp lệ cho {path}") from exc

    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json: Any = None,
        data: Any = None,
        files: Any = None,
        timeout: float | int | None = None,
        max_bytes: int | None = None,
    ) -> Any:
        # Payload JSON của CVAT không có schema tĩnh; None chỉ xảy ra khi body rỗng (vd. 204), các endpoint
        # GET/POST mà caller đọc kết quả luôn trả body → khai báo Any thay vì `Any | None`.
        url = f"{self.base_url}/api/{path.lstrip('/')}"
        effective_timeout = self.timeout if timeout is None else timeout
        effective_max_bytes = self.max_response_bytes if max_bytes is None else max_bytes
        self._last_response_bytes = 0
        response: Any = None
        try:
            response = self.session.request(
                method,
                url,
                params=params,
                json=json,
                data=data,
                files=files,
                timeout=effective_timeout,
                allow_redirects=False,
                stream=True,
            )
            if 300 <= response.status_code < 400:
                raise CvatError(
                    f"CVAT trả chuyển hướng HTTP {response.status_code} cho {path} — kiểm tra lại CVAT_URL."
                )
            if response.status_code == 401:
                raise CvatError("CVAT từ chối xác thực. Kiểm tra tài khoản/token CVAT.")
            if response.status_code == 403:
                raise CvatError(f"Tài khoản CVAT không có quyền thực hiện: {path}")
            if response.status_code == 404:
                raise CvatNotFoundError(f"Không tìm thấy trên CVAT: {path}")
            if not response.ok:
                raise CvatError(f"CVAT trả lỗi {response.status_code} cho {path}")
            return self._read_json_body(
                response,
                path,
                max_bytes=effective_max_bytes,
                timeout=effective_timeout,
            )
        except requests.RequestException as exc:
            logger.warning("CVAT request failed: %s %s (%s)", method, path, type(exc).__name__)
            raise CvatError("Không kết nối được tới máy chủ CVAT.") from exc
        finally:
            if response is not None:
                close_fn = getattr(response, "close", None)
                if callable(close_fn):
                    close_fn()

    def _get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | int | None = None,
        max_bytes: int | None = None,
    ) -> Any:
        return self._request("GET", path, params=params, timeout=timeout, max_bytes=max_bytes)

    def _measure_page_bytes(self, data: dict[str, Any]) -> int:
        page_bytes = getattr(self, "_last_response_bytes", 0)
        if page_bytes > 0:
            return page_bytes
        try:
            return len(json_module.dumps(data, ensure_ascii=False).encode("utf-8"))
        except TypeError:
            return 0

    def _get_all(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | int | None = None,
        max_duration_seconds: float | None = None,
        max_total_bytes: int | None = None,
    ) -> list[Any]:
        """CVAT phân trang (results + next). Gom hết các trang an toàn, giới hạn MAX_PAGES, thời gian và tổng dung lượng."""
        query: dict[str, Any] = {**(params or {}), "page_size": 100, "page": 1}
        items: list[Any] = []
        started = time.monotonic()
        base_timeout = float(self.timeout) if timeout is None else float(timeout)
        budget = self.max_duration_seconds if max_duration_seconds is None else float(max_duration_seconds)
        byte_budget = (
            max(self.max_response_bytes * 4, 200 * 1024 * 1024) if max_total_bytes is None else int(max_total_bytes)
        )
        cumulative_bytes = 0
        for _ in range(MAX_PAGES):
            elapsed = time.monotonic() - started
            if budget > 0 and elapsed >= budget:
                raise CvatError(f"Quá thời gian phản hồi khi phân trang CVAT cho {path}.")
            page_timeout = min(base_timeout, max(0.1, budget - elapsed)) if budget > 0 else base_timeout
            page_max_bytes = (
                min(self.max_response_bytes, max(0, byte_budget - cumulative_bytes))
                if byte_budget > 0
                else self.max_response_bytes
            )
            data = self._get(path, query, timeout=page_timeout, max_bytes=page_max_bytes)
            if not isinstance(data, dict) or not isinstance(data.get("results", []), list):
                raise CvatError(f"CVAT trả cấu trúc phân trang không hợp lệ cho {path}")
            cumulative_bytes += self._measure_page_bytes(data)
            if byte_budget > 0 and cumulative_bytes > byte_budget:
                raise CvatError(f"Phản hồi CVAT vượt quá giới hạn dung lượng phân trang cho {path}.")
            items.extend(data.get("results", []))
            if not data.get("next"):
                return items
            query["page"] += 1
        raise CvatError(f"CVAT vượt quá giới hạn phân trang ({MAX_PAGES} trang) cho {path}")

    def about(self):
        return self._get("server/about")

    def list_projects(self):
        return self._get_all("projects")

    def list_organizations(self):
        return self._get_all("organizations")

    def list_memberships(self, org_id):
        return self._get_all("memberships", {"org_id": org_id})

    def get_user(self, user_id):
        return self._get(f"users/{user_id}")

    def invite_to_org(self, org_slug, email, role="worker"):
        """Mời một tài khoản CVAT (theo email) vào organization.

        CVAT tự chấp nhận ngay khi ORG_INVITATION_CONFIRM = "No" (mặc định) và email thuộc một tài khoản có sẵn.
        """
        return self._request("POST", "invitations", params={"org": org_slug}, json={"role": role, "email": email})

    def list_org_projects(self, org_id):
        """CVAT project thuộc một organization (tài khoản hệ thống là admin nên thấy được mọi org)."""
        return self._get_all("projects", {"org_id": org_id})

    def get_project(self, project_id):
        return self._get(f"projects/{project_id}")

    def list_project_tasks(self, project_id):
        return self._get_all("tasks", {"project_id": project_id})

    def list_project_labels(self, project_id):
        return self._get_all("labels", {"project_id": project_id})

    def get_task(self, task_id):
        return self._get(f"tasks/{task_id}")

    def list_task_jobs(self, task_id):
        return self._get_all("jobs", {"task_id": task_id})

    def get_self(self):
        """User CVAT sở hữu token/tài khoản đang dùng: {"id", "username", ...}."""
        return self._get("users/self")

    def set_job_assignee(self, job_id, cvat_user_id):
        """Đặt người được giao (assignee) của một CVAT job. None = bỏ giao."""
        return self._request("PATCH", f"jobs/{job_id}", json={"assignee": cvat_user_id})

    def get_job_annotations(self, job_id):
        """Payload annotation thô (`shapes`, `tracks`) của một CVAT job."""
        return self._get(f"jobs/{job_id}/annotations")

    def get_job_meta(self, job_id):
        """Metadata frame (`start_frame`, `stop_frame`, `frame_filter`, `deleted_frames`, `included_frames`)."""
        return self._get(f"jobs/{job_id}/data/meta")

    def list_job_issues(self, job_id):
        """Danh sách issue CVAT thuộc riêng một job."""
        return self._get_all("issues", {"job_id": job_id})

    def list_issue_comments(self, issue_id):
        """Danh sách comment của một issue CVAT."""
        return self._get_all("comments", {"issue_id": issue_id})

    def count_job_objects(self, job_id):
        """Số object = số shape + số track trong annotation của job."""
        data = self.get_job_annotations(job_id)
        return len(data.get("shapes", [])) + len(data.get("tracks", []))

    # ---------------------------------------------------------------- ghi

    def update_job(self, job_id, **fields):
        """Đổi stage / state / assignee của job, vd. update_job(5, stage="validation", state="new")."""
        return self._request("PATCH", f"jobs/{job_id}", json=fields)

    def create_organization(self, slug, name, description=""):
        return self._request("POST", "organizations", json={"slug": slug, "name": name, "description": description})

    def update_organization(self, org_id, **fields):
        return self._request("PATCH", f"organizations/{org_id}", json=fields)

    # ---------------------------------------------------------------- guideline (annotation guide)

    def get_guide(self, guide_id):
        """Annotation guide của CVAT: {"id", "project_id", "task_id", "markdown", "updated_date", ...}."""
        return self._get(f"guides/{guide_id}")

    def create_project_guide(self, project_id, markdown=""):
        """Tạo guide cho một CVAT project (mỗi project chỉ có một guide)."""
        return self._request(
            "POST", "guides", json={"project_id": project_id, "markdown": markdown}
        )

    def update_guide_markdown(self, guide_id, markdown):
        """Đổi nội dung guide. CVAT tự xoá các asset không còn được nhắc trong markdown."""
        return self._request("PATCH", f"guides/{guide_id}", json={"markdown": markdown})

    def upload_guide_asset(self, guide_id, filename, content, content_type):
        """Tải một file (ảnh / PDF) lên làm asset của guide → {"uuid", "filename", ...}."""
        return self._request(
            "POST",
            "assets",
            data={"guide_id": str(guide_id)},
            files={"file": (filename, content, content_type)},
            timeout=max(float(self.timeout), 60.0),
        )

    def download_guide_asset(self, asset_uuid, max_bytes):
        """Nội dung một asset của guide: (bytes, content_type). Giới hạn dung lượng để không đọc file quá lớn."""
        path = f"assets/{asset_uuid}"
        url = f"{self.base_url}/api/{path}"
        response: Any = None
        try:
            response = self.session.get(
                url,
                timeout=max(float(self.timeout), 60.0),
                allow_redirects=False,
                stream=True,
            )
            if response.status_code == 404:
                raise CvatNotFoundError(f"Không tìm thấy trên CVAT: {path}")
            if response.status_code in (401, 403):
                raise CvatError("Tài khoản CVAT không có quyền đọc file guideline.")
            if not response.ok or 300 <= response.status_code < 400:
                raise CvatError(f"CVAT trả lỗi {response.status_code} cho {path}")
            self._check_content_length(response, path, max_bytes)
            chunks, total = [], 0
            for chunk in response.iter_content(chunk_size=_STREAM_CHUNK_SIZE):
                total += len(chunk)
                if total > max_bytes:
                    raise CvatError(
                        f"File guideline vượt quá giới hạn dung lượng ({path})."
                    )
                chunks.append(chunk)
            content_type = (
                response.headers.get("Content-Type") or "application/octet-stream"
            ).split(";")[0]
            return b"".join(chunks), content_type
        except requests.RequestException as exc:
            logger.warning(
                "CVAT asset download failed: %s (%s)", path, type(exc).__name__
            )
            raise CvatError("Không kết nối được tới máy chủ CVAT.") from exc
        finally:
            if response is not None:
                response.close()
