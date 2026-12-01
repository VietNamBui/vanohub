"""Antigravity `run_workflow` script: phát hiện, chia nhóm không chồng lấn, và điều phối nhiều agent sửa lỗi Problems.

Cách chạy từ agent qua tool `run_workflow`:
    run_workflow(
        ScriptPath="/media/bang/Work/projects/vanohub/.agents/workflows/fix_problems.py",
        Description="Discover and fix workspace lint/type errors",
        Args={"scope": "all", "include_pyright": False, "dry_run": False, "model": "inherit"},
    )

Tham số `args`:
- `scope`: "all" (mặc định) | "backend" | "frontend" | "changed"
- `include_pyright`: bool (mặc định False do CI trên main tạm tắt Pyright)
- `dry_run`: bool (mặc định False; True chỉ quét & gom nhóm, không sửa file)
- `model`: "inherit" | "flash" | "pro"
"""

from __future__ import annotations

import re
import subprocess
from collections import defaultdict
from pathlib import Path

ROOT = Path(WORKSPACES[0]).resolve() if WORKSPACES else Path.cwd().resolve()
SCOPE = str(args.get("scope", "all")).lower()
INCLUDE_PYRIGHT = bool(args.get("include_pyright", False))
DRY_RUN = bool(args.get("dry_run", False))
MODEL = str(args.get("model", "inherit"))


def _run(cmd: list[str], cwd: Path) -> tuple[int, str]:
    proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, check=False)
    out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    return proc.returncode, out.strip()


def _changed_files() -> set[str]:
    rc, out = _run(["git", "status", "--porcelain", "-uall"], ROOT)
    if rc != 0 or not out:
        return set()
    files: set[str] = set()
    for line in out.splitlines():
        if len(line) < 4 or "D" in line[:2]:
            continue
        p = line[3:].strip()
        if " -> " in p:
            p = p.split(" -> ", 1)[1].strip()
        files.add(p.strip('"').replace("\\", "/"))
    return files


def _bucket_for(rel_path: str) -> str:
    parts = rel_path.split("/")
    if rel_path.startswith("backend/") and len(parts) >= 2:
        return f"backend/{parts[1]}"
    if rel_path.startswith("frontend/src/features/") and len(parts) >= 4:
        return f"frontend/features/{parts[3]}"
    if rel_path.startswith("frontend/src/components/"):
        return "frontend/components"
    if rel_path.startswith("frontend/src/"):
        return "frontend/shared"
    return "other"


def _collect_problems() -> dict[str, dict[str, list[str]]]:
    """Trả về {bucket: {rel_path: [error_lines...]}}."""
    by_bucket: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    changed = _changed_files() if SCOPE == "changed" else None

    def _add(rel_path: str, line: str) -> None:
        norm = rel_path.replace("\\", "/").lstrip("./")
        if changed is not None and norm not in changed:
            return
        by_bucket[_bucket_for(norm)][norm].append(line)

    # 1. Backend Ruff
    if SCOPE in ("all", "backend", "changed"):
        rc, out = _run(["uv", "run", "ruff", "check", "--output-format=concise", "backend"], ROOT)
        if rc != 0:
            for line in out.splitlines():
                m = re.match(r"^(backend/[^:]+\.py):(\d+):(\d+):\s*(.+)$", line.strip())
                if m:
                    _add(m.group(1), f"[ruff] L{m.group(2)}:{m.group(3)} {m.group(4)}")

    # 2. Backend Pyright (tùy chọn)
    if INCLUDE_PYRIGHT and SCOPE in ("all", "backend", "changed"):
        rc, out = _run(["uv", "run", "pyright", "backend"], ROOT)
        if rc != 0:
            prefix = str(ROOT) + "/"
            for line in out.splitlines():
                s = line.strip()
                if " - error:" not in s and " - warning:" not in s:
                    continue
                if s.startswith(prefix):
                    s = s[len(prefix):]
                m = re.match(r"^(backend/[^:]+\.py):(\d+):(\d+)\s*-\s*(.+)$", s)
                if m:
                    _add(m.group(1), f"[pyright] L{m.group(2)}:{m.group(3)} {m.group(4)}")

    # 3. Frontend TypeScript + ESLint
    if SCOPE in ("all", "frontend", "changed"):
        fe = ROOT / "frontend"
        rc_ts, out_ts = _run(["npx", "tsc", "-b", "--force", "--noEmit"], fe)
        if rc_ts != 0:
            for line in out_ts.splitlines():
                m = re.match(r"^(src/[^(]+\.tsx?)\((\d+),(\d+)\):\s*(error\s+TS\d+:.+)$", line.strip())
                if m:
                    _add(f"frontend/{m.group(1)}", f"[tsc] L{m.group(2)}:{m.group(3)} {m.group(4)}")

        rc_es, out_es = _run(["npx", "eslint", "src", "-f", "compact"], fe)
        if rc_es != 0:
            fe_prefix = str(fe) + "/"
            for line in out_es.splitlines():
                s = line.strip()
                if s.startswith(fe_prefix):
                    s = s[len(fe_prefix):]
                m = re.match(r"^(src/[^:]+\.tsx?):\s*line\s*(\d+),\s*col\s*(\d+),\s*(.+)$", s)
                if m:
                    _add(f"frontend/{m.group(1)}", f"[eslint] L{m.group(2)}:{m.group(3)} {m.group(4)}")

    return {b: dict(files) for b, files in by_bucket.items() if files}


phase("Discover")
buckets = _collect_problems()
total_files = sum(len(f) for f in buckets.values())
total_issues = sum(len(errs) for f in buckets.values() for errs in f.values())
log(f"Scope={SCOPE} include_pyright={INCLUDE_PYRIGHT} → {total_issues} issue(s) across {total_files} file(s) in {len(buckets)} bucket(s).")
for b_name, files in sorted(buckets.items()):
    n_err = sum(len(v) for v in files.values())
    log(f"  - {b_name}: {n_err} issue(s) in {len(files)} file(s)")

if not buckets:
    log("No problems detected. Nothing to fix.")
elif DRY_RUN:
    log("dry_run=True → stopping after discovery.")
else:
    phase("Fix")
    fix_schema = {
        "type": "object",
        "properties": {
            "bucket": {"type": "string"},
            "fixed_files": {"type": "array", "items": {"type": "string"}},
            "remaining_issues": {"type": "array", "items": {"type": "string"}},
            "summary": {"type": "string"},
        },
        "required": ["bucket", "fixed_files", "remaining_issues", "summary"],
    }

    def _build_prompt(item: tuple[str, dict[str, list[str]]]) -> str:
        bucket_name, file_map = item
        lines = [
            f"Fix lint/type problems ONLY in bucket `{bucket_name}` (do NOT edit files outside this list).",
            "Rules:",
            "- Keep fixes minimal and behavior-preserving.",
            "- Never add `# noqa`, `# type: ignore`, or `eslint-disable` without an inline justification.",
            "- Never subclass `serializers.ModelSerializer.Meta` directly at runtime in DRF (use `TYPE_CHECKING` guard if needed).",
            "- After editing, run the relevant linter/typechecker on your edited files to verify 0 remaining errors.",
            "",
            "Assigned files and errors:",
        ]
        for rel_path, errs in sorted(file_map.items()):
            lines.append(f"\n### {rel_path}")
            for e in errs[:40]:
                lines.append(f"- {e}")
            if len(errs) > 40:
                lines.append(f"- ... ({len(errs) - 40} more)")
        return "\n".join(lines)

    results = await parallel(
        sorted(buckets.items()),
        lambda item: agent(
            _build_prompt(item),
            schema=fix_schema,
            role=f"Fix {item[0]}",
            workspace="inherit",
            model=MODEL,
        ),
    )
    for res in results:
        log(f"[{res['bucket']}] fixed={len(res['fixed_files'])} remaining={len(res['remaining_issues'])} — {res['summary']}")

    phase("Verify")
    remaining = _collect_problems()
    rem_count = sum(len(errs) for f in remaining.values() for errs in f.values())
    log(f"Post-fix problem scan: {rem_count} issue(s) remaining.")
    if SCOPE in ("all", "backend", "changed"):
        rc_b, out_b = _run(["uv", "run", "python", "manage.py", "test", "--noinput"], ROOT / "backend")
        log(f"Backend Django tests exit={rc_b}")
        if rc_b != 0:
            log(out_b[-1500:])
    if SCOPE in ("all", "frontend", "changed"):
        rc_ft, out_ft = _run(["npm", "test"], ROOT / "frontend")
        rc_fb, out_fb = _run(["npm", "run", "build"], ROOT / "frontend")
        log(f"Frontend tests exit={rc_ft}, build exit={rc_fb}")
        if rc_ft != 0:
            log(out_ft[-1000:])
        if rc_fb != 0:
            log(out_fb[-1000:])
