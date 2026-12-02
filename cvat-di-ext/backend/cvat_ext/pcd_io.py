# SPDX-License-Identifier: MIT
"""Django-free PCD v0.7 reader (ASCII and binary), shared by the QC checks and host tools."""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np


def load_pcd_points(file_path: str | Path) -> np.ndarray:
    """Loads (N, 3) float32 coordinates from ASCII or binary PCD v0.7 file."""
    try:
        with open(file_path, "rb") as f:
            fields: list[str] = []
            sizes: list[int] = []
            counts: list[int] = []
            num_points = 0
            data_type = ""
            while True:
                line = f.readline()
                if not line:
                    break
                text = line.decode("latin1", errors="ignore").strip()
                if text.startswith("#") or not text:
                    continue
                parts = text.split()
                key = parts[0].upper()
                if key == "FIELDS":
                    fields = parts[1:]
                elif key == "SIZE":
                    sizes = [int(x) for x in parts[1:]]
                elif key == "COUNT":
                    counts = [int(x) for x in parts[1:]]
                elif key == "POINTS":
                    num_points = int(parts[1])
                elif key == "DATA":
                    data_type = parts[1].lower()
                    break

            if num_points <= 0 or not data_type:
                return np.zeros((0, 3), dtype=np.float32)

            if data_type == "binary":
                point_step = sum(s * c for s, c in zip(sizes, counts)) if sizes else 16
                if point_step < 12 or num_points > 5_000_000:
                    return np.zeros((0, 3), dtype=np.float32)
                raw_bytes = f.read(num_points * point_step)
                stride = point_step // 4
                if stride < 3:
                    return np.zeros((0, 3), dtype=np.float32)
                arr = np.frombuffer(raw_bytes, dtype=np.float32)
                if arr.size >= num_points * stride:
                    arr = arr[: num_points * stride].reshape(num_points, stride)
                    return np.ascontiguousarray(arr[:, :3], dtype=np.float32)
            elif data_type == "ascii":
                data = f.read().decode("latin1", errors="ignore")
                arr = np.fromstring(data, dtype=np.float32, sep=" ")
                stride = len(fields) if fields else 4
                if arr.size >= num_points * stride:
                    arr = arr[: num_points * stride].reshape(num_points, stride)
                    return np.ascontiguousarray(arr[:, :3], dtype=np.float32)
                elif arr.size % stride == 0 and arr.size > 0:
                    n = arr.size // stride
                    arr = arr.reshape(n, stride)
                    return np.ascontiguousarray(arr[:, :3], dtype=np.float32)
    except (OSError, ValueError, TypeError, struct.error):
        pass
    return np.zeros((0, 3), dtype=np.float32)
