#!/usr/bin/env python3
"""Antigravity PostToolUse + Stop hook: chỉ kiểm tra lint/type trên các file đã được sửa thành công trong lượt.

Quy ước Antigravity hooks:
- PostToolUse (`--record`): chạy sau `edit_file`/`write_file` (và các tool ghi tương đương).
  Chỉ ghi nhận đường dẫn file khi tool thành công (`error` rỗng) — tức là đã qua cổng phê duyệt
  và thực sự ghi đĩa. File bẩn sẵn trong `git status` trước đó KHÔNG bao giờ bị kiểm tra.
- Stop (mặc định): đọc và tiêu thụ danh sách file đã ghi nhận cho `conversationId` hiện tại.
  - Nếu không có file nào được sửa thành công (lượt chỉ đọc / chưa approve) → xuất `{}` ngay.
  - Nếu `continuationActive` là True hoặc `executionNum > 0` → xóa trạng thái và xuất `{}` (chống lặp vô hạn).
  - Nếu `terminationReason != "NO_TOOL_CALL"` (vd. `USER_CANCELED`, `ERROR`) → xóa trạng thái và xuất `{}`.
- Mặc định chạy Ruff (backend/e2e `.py`), ESLint & TypeScript lọc theo file đã sửa (frontend `.ts`/`.tsx`).
- Đặt `AUTO_FIX_PYRIGHT=1` để bật thêm Pyright trên file `.py` vừa sửa.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

MAX_REASON_CHARS = 4000
IGNORED_SEGMENTS = ("/migrations/", "/node_modules/", "/dist/", "/.venv/", "/__pycache__/")
PATH_ARG_KEYS = ("Path", "TargetFile", "path", "file_path")


def _emit(payload: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _run(cmd: list[str], cwd: Path, timeout: int = 25) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        return proc.returncode, out.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 0, f"[hook skipped: {cmd[0]} unavailable or timed out: {exc}]"


def _resolve_repo_root(payload: dict[str, Any]) -> Path:
    cwd_str = payload.get("cwd") or (payload.get("workspacePaths") or [None])[0]
    return Path(cwd_str).resolve() if cwd_str else Path(__file__).resolve().parents[2]


def _state_paths(payload: dict[str, Any], repo_root: Path) -> tuple[Path, Path]:
    conv_id = str(payload.get("conversationId") or "").strip()
    if conv_id:
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", conv_id)[:80]
    else:
        safe_id = hashlib.sha256(str(repo_root).encode("utf-8")).hexdigest()[:24]
    base = Path(tempfile.gettempdir()) / f"agy-auto-fix-{safe_id}"
    return base.with_suffix(".json"), base.with_suffix(".lock")


@contextlib.contextmanager
def _state_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as fh:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _read_state(state_path: Path) -> dict[str, Any]:
    if not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _clear_state(state_path: Path) -> None:
    with contextlib.suppress(OSError):
        state_path.unlink()


def _extract_edited_relpath(payload: dict[str, Any], repo_root: Path) -> str | None:
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return None
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return None
    raw_path = next((args.get(k) for k in PATH_ARG_KEYS if isinstance(args.get(k), str) and args.get(k).strip()), None)
    if not raw_path:
        return None
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = repo_root / candidate
    try:
        rel = candidate.resolve().relative_to(repo_root).as_posix()
    except (OSError, ValueError):
        return None
    norm = "/" + rel
    if any(seg in norm for seg in IGNORED_SEGMENTS):
        return None
    return rel


def _handle_record(payload: dict[str, Any]) -> int:
    # Tool bị từ chối bởi PreToolUse hoặc lỗi thực thi → không ghi nhận.
    if payload.get("error"):
        _emit({})
        return 0
    repo_root = _resolve_repo_root(payload)
    rel = _extract_edited_relpath(payload, repo_root)
    if not rel:
        _emit({})
        return 0

    state_path, lock_path = _state_paths(payload, repo_root)
    user_input = str(payload.get("lastUserInput") or "")
    with _state_lock(lock_path):
        state = _read_state(state_path)
        prev_input = str(state.get("lastUserInput") or "")
        same_turn = not user_input or not prev_input or prev_input == user_input
        files = list(state.get("files") or []) if same_turn else []
        continuations = int(state.get("continuations") or 0) if same_turn else 0
        if rel not in files:
            files.append(rel)
        tmp_path = state_path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(
                {"lastUserInput": user_input, "files": files, "continuations": continuations},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        tmp_path.replace(state_path)
    _emit({})
    return 0


def _classify_files(rel_paths: list[str], repo_root: Path) -> tuple[list[str], list[str]]:
    py_files: list[str] = []
    ts_files: list[str] = []
    for path_part in rel_paths:
        norm = "/" + path_part.replace("\\", "/")
        if any(seg in norm for seg in IGNORED_SEGMENTS):
            continue
        full = repo_root / path_part
        if not full.is_file():
            continue
        if path_part.endswith(".py") and (path_part.startswith("backend/") or path_part.startswith("e2e/")):
            py_files.append(path_part)
        elif path_part.endswith((".ts", ".tsx")) and path_part.startswith("frontend/src/"):
            ts_files.append(path_part)
    return sorted(set(py_files)), sorted(set(ts_files))


def _filter_tsc_output(raw_output: str, rel_ts_files: set[str]) -> list[str]:
    matched: list[str] = []
    keep_continuation = False
    for line in raw_output.splitlines():
        if ": error TS" in line:
            file_part = line.split("(", 1)[0].strip().replace("\\", "/")
            if file_part in rel_ts_files:
                matched.append(line)
                keep_continuation = True
            else:
                keep_continuation = False
        elif keep_continuation and (line.startswith("  ") or line.startswith("\t")):
            matched.append(line)
        else:
            keep_continuation = False
    return matched


def _consume_state(payload: dict[str, Any], repo_root: Path) -> tuple[list[str], int]:
    state_path, lock_path = _state_paths(payload, repo_root)
    user_input = str(payload.get("lastUserInput") or "")
    with _state_lock(lock_path):
        state = _read_state(state_path)
        _clear_state(state_path)
    prev_input = str(state.get("lastUserInput") or "")
    if user_input and prev_input and prev_input != user_input:
        return [], 0
    raw_files = state.get("files")
    files = [f for f in raw_files if isinstance(f, str)] if isinstance(raw_files, list) else []
    continuations = int(state.get("continuations") or 0)
    return files, continuations


def _mark_continued(payload: dict[str, Any], repo_root: Path, continuations: int) -> None:
    state_path, lock_path = _state_paths(payload, repo_root)
    user_input = str(payload.get("lastUserInput") or "")
    with _state_lock(lock_path):
        tmp_path = state_path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(
                {"lastUserInput": user_input, "files": [], "continuations": continuations},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        tmp_path.replace(state_path)


def _handle_stop(payload: dict[str, Any]) -> int:
    repo_root = _resolve_repo_root(payload)
    recorded, continuations = _consume_state(payload, repo_root)

    if payload.get("terminationReason") != "NO_TOOL_CALL":
        _emit({})
        return 0
    if payload.get("continuationActive") or int(payload.get("executionNum") or 0) > 0 or continuations >= 1:
        # Đã kích hoạt sửa trong lượt này → dừng dứt khoát, không lặp vô hạn.
        _emit({})
        return 0
    if not recorded:
        # Không có file nào được sửa thành công (chưa approve hoặc lượt chỉ đọc) → không chạy.
        _emit({})
        return 0

    py_files, ts_files = _classify_files(recorded, repo_root)
    if not py_files and not ts_files:
        _emit({})
        return 0

    findings: list[str] = []

    if py_files:
        rc, out = _run(["uv", "run", "ruff", "check", "--output-format=concise", *py_files], cwd=repo_root, timeout=20)
        if rc != 0 and out:
            findings.append(f"[Ruff]\n{out}")
        if os.environ.get("AUTO_FIX_PYRIGHT") == "1":
            rc_pr, out_pr = _run(["uv", "run", "pyright", *py_files], cwd=repo_root, timeout=25)
            if rc_pr != 0 and out_pr:
                findings.append(f"[Pyright]\n{out_pr}")

    if ts_files:
        fe_dir = repo_root / "frontend"
        rel_ts = [p.removeprefix("frontend/") for p in ts_files]
        rc_es, out_es = _run(["npx", "eslint", *rel_ts], cwd=fe_dir, timeout=20)
        if rc_es != 0 and out_es:
            findings.append(f"[ESLint]\n{out_es}")
        rc_ts, out_ts = _run(["npx", "tsc", "-b", "--force", "--noEmit"], cwd=fe_dir, timeout=25)
        if rc_ts != 0 and out_ts:
            matched = _filter_tsc_output(out_ts, set(rel_ts))
            if matched:
                findings.append("[TypeScript]\n" + "\n".join(matched))

    if not findings:
        _emit({})
        return 0

    _mark_continued(payload, repo_root, continuations + 1)
    body = "\n\n".join(findings)
    if len(body) > MAX_REASON_CHARS:
        body = body[:MAX_REASON_CHARS] + "\n... (truncated)"
    _emit({
        "decision": "continue",
        "reason": (
            "Stop hook `auto-fix-problems` phát hiện lỗi trên các file vừa sửa. "
            "Hãy sửa các lỗi dưới đây và kiểm tra lại trước khi kết thúc lượt:\n\n"
            + body
        ),
    })
    return 0


def main() -> int:
    try:
        raw_in = sys.stdin.read().strip()
        payload = json.loads(raw_in) if raw_in else {}
    except json.JSONDecodeError:
        _emit({})
        return 0
    if not isinstance(payload, dict):
        _emit({})
        return 0

    if "--record" in sys.argv[1:] or payload.get("hookEventName") == "PostToolUse":
        return _handle_record(payload)
    return _handle_stop(payload)


if __name__ == "__main__":
    raise SystemExit(main())
