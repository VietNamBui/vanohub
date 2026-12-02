#!/usr/bin/env python3
"""Exports a 3D Job defect matrix to CSV using the canonical `cvat_ext.defect_matrix` engine.

Ký hiệu:
  S = Scale không đồng bộ (TRK-SIZE / scale variation across track frames)
  K = Kích thước ngoài ngưỡng (GEO-SIZE / GEO-FIT / dimension out of class bounds)
  Z = Z ngoài ngưỡng (GEO-GND / Z coordinate out of ground/elevation bounds)
  H = Đổi hướng đột ngột (GEO-HDG / GEO-YAW / TRK-JUMP / abrupt yaw delta)
  O = Chồng lấn (EXI-DUP / 3D cuboid overlap in same frame)
  D = Quá xa (GEO-POS / distance from LiDAR sensor > threshold)
  X = Extra box (EXI-EXTRA)
  M = Missing box (EXI-MISS)
  C = Phân loại sai (CLS-LABEL / CLS-ATTR / TRK-CLS)
  T = Lỗi track khác (TRK-IDSW / TRK-FRAG)

Format:
  Header 1: Legend (Ký hiệu)
  Header 2: Color guide
  Header 3: Track ID | Class | Tổng số issue | start_frame | ... | stop_frame
  Rows: One row per track
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from cvat_ext.defect_matrix import (
    CLASS_SIZE_BOUNDS,
    COLOR_GUIDE_ROW,
    LEGEND_ROW,
    TAXONOMY_TO_SHORT,
    generate_defect_matrix,
    interpolate_track_poses,
)

__all__ = [
    "CLASS_SIZE_BOUNDS",
    "COLOR_GUIDE_ROW",
    "LEGEND_ROW",
    "TAXONOMY_TO_SHORT",
    "export_to_csv_file",
    "generate_defect_matrix",
    "interpolate_track_poses",
]


def export_to_csv_file(job_id: int, out_path: Path, *, include_auto_checks: bool | None = None) -> Path:
    rows, _ = generate_defect_matrix(job_id, include_auto_checks=include_auto_checks)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, mode="w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        for r in rows:
            writer.writerow(r)
    return out_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", type=int, required=True, help="Job ID to export")
    parser.add_argument("--out", type=str, default="", help="Output CSV path")
    parser.add_argument(
        "--no-auto-checks",
        action="store_true",
        help="Disable geometric auto-checks (S/K/Z/H/O/D) and export only logged issues",
    )
    args = parser.parse_args()

    out_file = (
        Path(args.out)
        if args.out
        else Path.cwd() / f"job_{args.job}_defect_matrix.csv"
    )

    export_to_csv_file(
        args.job,
        out_file,
        include_auto_checks=False if args.no_auto_checks else None,
    )
    print(f"Exported defect matrix for Job {args.job} to: {out_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
