#!/usr/bin/env python3
"""Vendor the canonical 3D QC engine from this repo into P-004.

This repo (`cvat-di-ext`, `backend/cvat_ext/core_3d/`) is the single source of truth
for the `core_3d` engine and the configs both projects judge annotations with. P-004 keeps a
vendored copy so its Jenkins jobs run without this repo checked out next to it.

    python3 scripts/sync_core3d.py --p004 ../P-004          # copy + write manifest
    python3 scripts/sync_core3d.py --p004 ../P-004 --check  # exit 1 on drift

The copy writes `src/core_3d/VENDORED.json` in P-004: source commit and a SHA-256 per file.
P-004's `tests/core_3d/test_vendored_core3d.py` fails if a vendored file is edited there, so
every engine or config change is made here and synced.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CORE3D = REPO_ROOT / "backend/cvat_ext/core_3d"

# (path under CORE3D, path under the P-004 root). Only files both projects use: cvat-only files
# (continuity_checks.py, tier1_calibration.json) and P-004-only ones (snapshot_diff_profile.yaml,
# guideline_spec.yaml) stay where they are.
ENGINE_MODULES = (
    "__init__.py",
    "checker_9dof.py",
    "cuboid9.py",
    "datumaro_validator.py",
    "error_taxonomy.py",
    "geometry_3d.py",
    "ground_plane.py",
    "interpolation.py",
    "kinematics_rts.py",
    "linter_7dof.py",
    "lshape.py",
    "observability.py",
    "policy.py",
    "projection.py",
    "range_image.py",
    "rotation.py",
    "snapshot_diff.py",
    "track.py",
    "triage_3d.py",
)
CONFIGS = (
    "3d_error_taxonomy.json",
    "jenkins_pre_qa_profile.yaml",
    # policy_rules.yaml is not shared yet: the two copies disagree (approved 1.0.0 here,
    # draft-0 with null parameters in P-004). Add it once the owners pick one.
)
SHARED: tuple[tuple[str, str], ...] = tuple(
    (m, f"src/core_3d/{m}") for m in ENGINE_MODULES
) + tuple((f"configs/{c}", f"configs/{c}") for c in CONFIGS)

MANIFEST_REL = "src/core_3d/VENDORED.json"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git_state() -> dict[str, object]:
    def run(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(REPO_ROOT), *args], capture_output=True, text=True, check=True
        ).stdout.strip()

    try:
        commit = run("rev-parse", "HEAD")
        dirty = bool(run("status", "--porcelain", "--", str(CORE3D.relative_to(REPO_ROOT))))
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}
    return {"commit": commit, "dirty": dirty}


def drift(p004: Path) -> list[str]:
    out = []
    for src_rel, dst_rel in SHARED:
        src, dst = CORE3D / src_rel, p004 / dst_rel
        if not src.is_file():
            out.append(f"missing in canonical: {src_rel}")
        elif not dst.is_file():
            out.append(f"missing in P-004: {dst_rel}")
        elif sha256(src) != sha256(dst):
            out.append(f"differs: {dst_rel}")
    return out


def sync(p004: Path) -> None:
    files = {}
    for src_rel, dst_rel in SHARED:
        src, dst = CORE3D / src_rel, p004 / dst_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        files[dst_rel] = sha256(dst)
    manifest = {
        "note": (
            "Vendored from cvat-base. Do not edit these files in P-004: change them in "
            "cvat-di-ext backend/cvat_ext/core_3d/ and run "
            "scripts/sync_core3d.py."
        ),
        "source_repo": "cvat-base",
        "source_dir": str(CORE3D.relative_to(REPO_ROOT)),
        **{f"source_{k}": v for k, v in git_state().items()},
        "synced_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "files": files,
    }
    (p004 / MANIFEST_REL).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument(
        "--p004",
        type=Path,
        default=Path(os.environ.get("P004_ROOT", REPO_ROOT.parent / "P-004")),
        help="P-004 checkout (default: $P004_ROOT or ../P-004)",
    )
    ap.add_argument("--check", action="store_true", help="report drift, change nothing")
    args = ap.parse_args(argv)

    p004 = args.p004.resolve()
    if not (p004 / "src/core_3d").is_dir():
        print(f"not a P-004 checkout: {p004}", file=sys.stderr)
        return 2

    problems = drift(p004)
    if args.check:
        for p in problems:
            print(p)
        print("in sync" if not problems else f"{len(problems)} file(s) out of sync")
        return 1 if problems else 0

    sync(p004)
    print(f"synced {len(SHARED)} files into {p004} ({len(problems)} changed)")
    for p in problems:
        print(f"  {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
