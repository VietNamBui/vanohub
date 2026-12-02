# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""
Django settings wrapper for CVAT 3D QC & Defect Gating DI extension.
Inherits upstream CVAT settings untouched via CVAT_BASE_SETTINGS_MODULE.
"""

from __future__ import annotations

import importlib
import os
from typing import Any, cast

_base_module_name = os.getenv("CVAT_BASE_SETTINGS_MODULE", "cvat.settings.production")
if _base_module_name == "cvat_ext.settings":
    _base_module_name = "cvat.settings.production"

_base = importlib.import_module(_base_module_name)
for _attr in dir(_base):
    if _attr.isupper():
        globals()[_attr] = getattr(_base, _attr)

from cvat.settings.base import to_bool  # noqa: E402

_base_apps = cast(list[str], list(globals()["INSTALLED_APPS"]))
INSTALLED_APPS: list[str] = _base_apps + ["cvat_ext.apps.CvatExtConfig"]
ROOT_URLCONF: str = "cvat_ext.urls"

_base_middleware = cast(list[str], list(globals().get("MIDDLEWARE", [])))
if "cvat_ext.middleware.IssueGatePostActionMiddleware" not in _base_middleware:
    MIDDLEWARE: list[str] = _base_middleware + [
        "cvat_ext.middleware.IssueGatePostActionMiddleware"
    ]

_base_rf = cast(dict[str, Any], globals()["REST_FRAMEWORK"])
_base_perms = cast(list[str], list(_base_rf["DEFAULT_PERMISSION_CLASSES"]))
REST_FRAMEWORK: dict[str, Any] = {
    **_base_rf,
    "DEFAULT_PERMISSION_CLASSES": _base_perms + ["cvat_ext.permissions.IssueGateEnforcer"],
    "DEFAULT_RENDERER_CLASSES": [
        "cvat_ext.renderers.IssueGateCVATRenderer",
        "cvat_ext.renderers.IssueGateBrowsableRenderer",
    ],
}

QUALITY_3D_SIZE_DRIFT_TOLERANCE: float | None = (
    float(os.environ["CVAT_QUALITY_3D_SIZE_DRIFT_TOLERANCE"])
    if os.getenv("CVAT_QUALITY_3D_SIZE_DRIFT_TOLERANCE")
    else None
)

ISSUE_GATE_ENABLED: bool = bool(to_bool(os.getenv("CVAT_ISSUE_GATE_ENABLED", False)))
ISSUE_GATE_TAXONOMY_PATH: str | None = os.getenv("CVAT_ISSUE_GATE_TAXONOMY_PATH") or None
ISSUE_GATE_JOB_TAXONOMY_FILE: str | None = os.getenv("CVAT_JOB_TAXONOMY_FILE") or None
ISSUE_GATE_UNTYPED_POLICY: str = (os.getenv("CVAT_ISSUE_GATE_UNTYPED_POLICY") or "block").lower()
QC_DEFAULT_CONFIG_PATH: str | None = os.getenv("CVAT_QC_CONFIG_PATH") or None
QC_ROLE_ROSTER_FILE: str | None = os.getenv("CVAT_QC_ROLE_ROSTER_FILE") or None

QC_SAMPLING_GATE_POLICY: str = (os.getenv("CVAT_QC_SAMPLING_GATE_POLICY") or "off").lower()
QC_SAMPLE_FRACTION: float = float(os.getenv("CVAT_QC_SAMPLE_FRACTION", "0.20"))
QC_MAX_DEFECTIVE_SAMPLE_RATE: float = float(os.getenv("CVAT_QC_MAX_DEFECTIVE_SAMPLE_RATE", "0.05"))
QC_MIN_FRAME_DWELL_MS: int = int(os.getenv("CVAT_QC_MIN_FRAME_DWELL_MS", "1500"))
# Future toggle: set CVAT_QC_L1_THRESHOLD_CONFIGURABLE=true to let Senior QC configure L1/Q1 review thresholds;
# while false (current policy), Annotator & L1 QC (Q1) are forced to 100% cuboids across track/job frames.
QC_L1_THRESHOLD_CONFIGURABLE: bool = bool(
    to_bool(os.getenv("CVAT_QC_L1_THRESHOLD_CONFIGURABLE", False))
)
# Maximum returns to Annotator (`rework_count`) before QC fixes remaining defects directly (`QC tự sửa`)
# or escalates to L2 (`Chuyển L2`), preventing repeated reworks from degrading job quality.
QC_MAX_REWORK_COUNT: int = max(0, int(os.getenv("CVAT_QC_MAX_REWORK_COUNT", "1")))

