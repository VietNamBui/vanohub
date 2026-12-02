# Copyright (C) CVAT.ai Corporation
#
# SPDX-License-Identifier: MIT

# pyright: reportMissingImports=false, reportMissingModuleSource=false

"""Blocks accepting a job while it has open issues that must be fixed.

Issues are typed by the prefix of their first comment, as defined by the 3D error taxonomy
(`[CODE][severity] message`, for example `[GEO-HDG][major] heading flipped`).
The severity follows from the code: the server writes the code's default severity when an issue
is created, and a higher one is only kept if given (tools escalate, people cannot downgrade).

- critical and major issues must be fixed: the job cannot be accepted
- issues of codes owned by the pipeline are held for the pipeline owner, not returned to annotators
- minor issues are counted elsewhere and do not block
- an issue without a prefix, or with a code the taxonomy does not know, blocks: an open issue
  means "fix this", and an unknown code is never given a default severity

Without a taxonomy file, every open issue blocks.
"""

from __future__ import annotations

import collections
import hashlib
import hmac
import json
import math
import os
import fcntl
import random
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    settings: Any

    class APIException(Exception): ...

    class PermissionDenied(Exception): ...

    class ValidationError(Exception): ...

else:
    from django.conf import settings
    from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from cvat_ext.core_3d.stats import wilson_interval
from cvat_ext.issue_category import get_issue_category_info
from cvat_ext.issue_domain import (
    ADDRESSED_MARKER,
    CONSENSUS_BASIS_TAG,
    CUSTOMER_BASIS_TAG,
    FRAMES_TAG_RE,
    ISSUE_PREFIX_RE,
    MAX_SAFE_INT,
    NEW_ISSUE_PREFIX_RE,
    NOT_AN_ISSUE_MARKER,
    PADDING_START,
    PRELABEL_FP_MARKER,
    QC_FIXED_MARKER,
    REOPENED_MARKER,
    RESOLVED_MARKER,
    SHAPE_ID_SLOT,
    TRACK_ID_SLOT,
    UNCLEAR_MARKER,
    IssueEnvelope,
    decode_3d_binding,
    extract_resolution_basis,
    extract_ruling_from_comments,
    format_frames_tag,
    format_params_tag,
    format_ruling_tag,
    has_active_ruling,
    has_ruling_tag_in_message,
    is_issue_disputed_comments as _domain_is_issue_disputed_comments,
    parse_frames_tag,
    parse_params_tag,
)

# Same pattern as the taxonomy's comment_prefix.regex_python (plus simplified E1-E6), with optional [REF:<stable_key>]
ISSUE_PREFIX = ISSUE_PREFIX_RE
# What a client may write when creating an issue: severity and [REF:...] are optional
_NEW_ISSUE_PREFIX = NEW_ISSUE_PREFIX_RE
_SEVERITY_RANK = {"minor": 0, "major": 1, "critical": 2}

MAX_ANALYTICS_ISSUES = 10_000

_MAX_LISTED_ISSUES = 10


class ServiceUnavailableError(APIException):
    status_code = 503
    default_detail = "Service temporarily unavailable."
    default_code = "service_unavailable"


class BlockReason(str, Enum):
    FIX = "must be fixed"
    HOLD = "held for the pipeline owner"
    UNTYPED = "has no error code"
    UNKNOWN_CODE = "has an error code that is not in the taxonomy"


@dataclass(frozen=True)
class TaxonomyCode:
    owner: str
    severity: str = "major"  # the default severity of the code
    name: str = ""
    category: str = ""
    enabled: bool = True
    short_code: str = ""
    target_scope: str = ""  # "point_cloud", "track", or "object"


@dataclass(frozen=True)
class OpenIssue:
    id: int
    frame: int
    message: str
    addressed: bool = False
    has_ruling: bool = False
    unclear: bool = False


@dataclass(frozen=True)
class BlockingIssue:
    issue: OpenIssue
    reason: BlockReason
    code: str | None = None


def _infer_target_scope(code: str, category: str, explicit_scope: str = "") -> str:
    if explicit_scope in ("point_cloud", "track", "object"):
        return explicit_scope
    if code in ("EXI-MISS", "CLS-UNK", "CLS-UNCL"):
        return "point_cloud"
    if category in ("TRK", "E6") or code == "E6":
        return "track"
    return "object"


SIMPLIFIED_PRIMARY_CODES: dict[str, TaxonomyCode] = {
    "E1": TaxonomyCode(
        owner="annotator",
        severity="major",
        name="Missing / Extra Object",
        category="E1",
        enabled=True,
        short_code="X",
        target_scope="object",
    ),
    "E2": TaxonomyCode(
        owner="annotator",
        severity="major",
        name="Incorrect Class",
        category="E2",
        enabled=True,
        short_code="C",
        target_scope="object",
    ),
    "E3": TaxonomyCode(
        owner="annotator",
        severity="major",
        name="Incorrect Geometry",
        category="E3",
        enabled=True,
        short_code="K",
        target_scope="object",
    ),
    "E4": TaxonomyCode(
        owner="annotator",
        severity="major",
        name="Incorrect Attribute / Parameter",
        category="E4",
        enabled=True,
        short_code="A",
        target_scope="object",
    ),
    "E5": TaxonomyCode(
        owner="annotator",
        severity="major",
        name="Rule / Logic Violation",
        category="E5",
        enabled=True,
        short_code="R",
        target_scope="object",
    ),
    "E6": TaxonomyCode(
        owner="annotator",
        severity="major",
        name="Tracking Error",
        category="E6",
        enabled=True,
        short_code="T",
        target_scope="track",
    ),
    "LOG-REL": TaxonomyCode(
        owner="annotator",
        severity="major",
        name="collision_or_overlap_violation",
        category="E5",
        enabled=True,
        short_code="R",
        target_scope="object",
    ),
    "LOG-RULE": TaxonomyCode(
        owner="annotator",
        severity="major",
        name="context_or_rule_violation",
        category="E5",
        enabled=True,
        short_code="R",
        target_scope="object",
    ),
    "CLS-UNK": TaxonomyCode(
        owner="escalation",
        severity="major",
        name="unknown_model",
        category="E2",
        enabled=True,
        short_code="U",
        target_scope="point_cloud",
    ),
    "CLS-UNCL": TaxonomyCode(
        owner="escalation",
        severity="major",
        name="unclear_class_or_attribute",
        category="E2",
        enabled=True,
        short_code="Q",
        target_scope="point_cloud",
    ),
}

# VanoHub / cvat-issue-logger-plugin sub-codes mapped onto cvat-di-ext canonical SSoT taxonomy codes.
# SSoT primary categories in cvat-di-ext:
#   E1=Missing/Extra, E2=Class, E3=Geometry, E4=Attribute/Parameter, E5=Rule/Logic, E6=Tracking.
VANOHUB_CODE_ALIASES: dict[str, str] = {
    "EXI-FP": "EXI-EXTRA",
    "CLS-WRG": "CLS-LABEL",
    "POS-SHIFT": "GEO-POS",
    "DIM-SIZE": "GEO-SIZE",
    "ROT-YAW": "GEO-YAW",
    "BND-DRIFT": "GEO-FIT",
    "ATR-WRG": "CLS-ATTR",
    "OCC-WRG": "CLS-ATTR",
    "TRK-BRK": "TRK-FRAG",
}

_LEGACY_TO_PRIMARY_CATEGORY: dict[str, str] = {
    "E1": "E1",
    "E2": "E2",
    "E3": "E3",
    "E4": "E4",
    "E5": "E5",
    "E6": "E6",
    "EXI-MISS": "E1",
    "EXI-EXTRA": "E1",
    "EXI-FP": "E1",
    "EXI-DUP": "E1",
    "CLS-LABEL": "E2",
    "CLS-WRG": "E2",
    "CLS-UNK": "E2",
    "CLS-UNCL": "E2",
    "GEO-POS": "E3",
    "POS-SHIFT": "E3",
    "GEO-SIZE": "E3",
    "DIM-SIZE": "E3",
    "GEO-YAW": "E3",
    "ROT-YAW": "E3",
    "GEO-HDG": "E3",
    "GEO-TILT": "E3",
    "GEO-GND": "E3",
    "GEO-FIT": "E3",
    "BND-DRIFT": "E3",
    "CLS-ATTR": "E4",
    "ATR-WRG": "E4",
    "OCC-WRG": "E4",
    "LOG-REL": "E5",
    "LOG-RULE": "E5",
    "TRK-IDSW": "E6",
    "TRK-FRAG": "E6",
    "TRK-BRK": "E6",
    "TRK-JUMP": "E6",
    "TRK-SIZE": "E6",
    "TRK-CLS": "E6",
}


def map_code_to_primary_category(code: str | None) -> str | None:
    """Maps any detailed, VanoHub alias, BDD_/DMS_, or simplified code onto E1..E6 or FMT."""
    if not code:
        return None
    norm = str(code).strip().upper()
    if norm in _LEGACY_TO_PRIMARY_CATEGORY:
        return _LEGACY_TO_PRIMARY_CATEGORY[norm]
    if norm.startswith(("EXI-", "BDD_MISSED", "BDD_DUPLICATE")):
        return "E1"
    if norm.startswith(("CLS-ATTR", "ATR-", "OCC-", "DMS_OCC")):
        return "E4"
    if norm.startswith(("CLS-", "BDD_INVALID_TAXONOMY")):
        return "E2"
    if norm.startswith(
        (
            "GEO-",
            "POS-",
            "DIM-",
            "ROT-",
            "BND-",
            "BDD_BOX",
            "DMS_003",
            "DMS_004",
            "DMS_005",
            "DMS_007",
            "DMS_008",
            "DMS_010",
        )
    ):
        return "E3"
    if norm.startswith(("TRK-", "DMS_001", "DMS_002", "DMS_006")):
        return "E6"
    if norm.startswith(("LOG-", "BDD_", "DMS_")):
        return "E5"
    if norm.startswith("FMT-"):
        return "FMT"
    return None


def lookup_taxonomy_entry(
    taxonomy: Mapping[str, TaxonomyCode] | None,
    code: str | None,
) -> tuple[str, TaxonomyCode] | None:
    """Resolve direct code, VanoHub alias, or BDD_/DMS_ prefix against `taxonomy`.

    Returns `(resolved_key, TaxonomyCode)` or `None` for truly unknown codes (e.g. `FOO-BAR`).
    """
    if not taxonomy or not code:
        return None
    norm = str(code).strip().upper()
    if norm in taxonomy:
        return (norm, taxonomy[norm])
    canonical = VANOHUB_CODE_ALIASES.get(norm)
    if canonical:
        if canonical in taxonomy:
            return (canonical, taxonomy[canonical])
        primary = map_code_to_primary_category(canonical)
        if primary and primary in taxonomy:
            return (primary, taxonomy[primary])
    if norm.startswith(("BDD_", "DMS_")):
        primary = map_code_to_primary_category(norm)
        if primary and primary in taxonomy:
            return (primary, taxonomy[primary])
    return None


def load_taxonomy(path: str | Path) -> dict[str, TaxonomyCode]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    out: dict[str, TaxonomyCode] = {}
    for error_type in data.get("error_types", []):
        code = str(error_type["code"])
        category = str(error_type.get("category", ""))
        out[code] = TaxonomyCode(
            owner=str(error_type["owner"]),
            severity=str(error_type.get("default_severity", error_type.get("severity", "major"))),
            name=str(error_type.get("name", "")),
            category=category,
            enabled=bool(error_type.get("enabled", True)),
            short_code=str(error_type.get("short_code", "")),
            target_scope=_infer_target_scope(
                code, category, str(error_type.get("target_scope", ""))
            ),
        )
    return out


def _effective_severity(code: TaxonomyCode, given: str | None) -> str:
    """Severity is owned by the defect definition (taxonomy), never by the reporter.

    `given` is accepted only for call-site compatibility and is ignored: a client-supplied
    `[minor]` / `[critical]` can neither soften nor escalate a defect.
    """
    del given
    return code.severity


def definition_severity(
    taxonomy: Mapping[str, TaxonomyCode], code: str, sub_code: str | None = None
) -> str:
    """Severity of a defect from its most specific definition (`sub_code` beats category `code`)."""
    sub_hit = lookup_taxonomy_entry(taxonomy, sub_code)
    if sub_hit is not None:
        return sub_hit[1].severity
    code_hit = lookup_taxonomy_entry(taxonomy, code)
    if code_hit is not None:
        return code_hit[1].severity
    return "major"


_VALID_VISIBILITY_PARAMS: tuple[str, ...] = ("context_image", "lidar", "both")
_VALID_UNCLEAR_ASPECT_PARAMS: tuple[str, ...] = ("class", "attribute", "both")


def validate_issue_params_tags(message: str | None) -> None:
    """Validates structured `[PARAMS:...]` keys (`visibility` and `unclear_aspect`) when present."""
    if not message:
        return
    params = parse_params_tag(message)
    if not params:
        return
    if "visibility" in params:
        vis = str(params["visibility"] or "").strip().lower()
        if vis not in _VALID_VISIBILITY_PARAMS:
            raise ValidationError(
                f"Invalid visibility param {params['visibility']!r}; "
                f"expected one of {', '.join(_VALID_VISIBILITY_PARAMS)}"
            )
    if "unclear_aspect" in params:
        aspect = str(params["unclear_aspect"] or "").strip().lower()
        if aspect not in _VALID_UNCLEAR_ASPECT_PARAMS:
            raise ValidationError(
                f"Invalid unclear_aspect param {params['unclear_aspect']!r}; "
                f"expected one of {', '.join(_VALID_UNCLEAR_ASPECT_PARAMS)}"
            )


def normalize_new_issue_message(message: str, taxonomy: Mapping[str, TaxonomyCode]) -> str:
    """Writes the severity of a new issue from its definition: `[GEO-HDG] x` becomes `[GEO-HDG][major] x`.

    Any client-supplied severity tag is discarded and replaced with the taxonomy severity of the
    most specific code (`[PARAMS:sub_code=...]` when present, otherwise the prefix code).
    Supports case-insensitive codes, VanoHub sub-code aliases, and BDD_/DMS_ prefixes.

    Preserves optional `[REF:<stable_key>]` tags. Messages without a code are kept as they are.
    Unknown codes are rejected.
    """

    stripped = message.strip()
    validate_issue_params_tags(stripped)
    prefix = _NEW_ISSUE_PREFIX.match(stripped)
    if not prefix:
        return message

    code = prefix.group("code").upper()
    if lookup_taxonomy_entry(taxonomy, code) is None:
        raise ValidationError(f"Unknown error code {code!r}")

    sub_code = parse_params_tag(stripped).get("sub_code")
    severity = definition_severity(taxonomy, code, sub_code if isinstance(sub_code, str) else None)
    ref = prefix.group("ref")
    ref_part = f"[REF:{ref}]" if ref else ""
    return f"[{code}][{severity}]{ref_part} {stripped[prefix.end():]}".rstrip()


def check_issue_type_unchanged(old_message: str, new_message: str) -> None:
    """Raises a validation error if an edit changes the error code, sub_code, severity, or [REF:...] tag."""

    def issue_type(message: str) -> tuple[str, str, str | None, str | None] | None:
        prefix = ISSUE_PREFIX.match(message.strip())
        if not prefix:
            return None
        params = parse_params_tag(message)
        sub_code = str(params.get("sub_code") or "").strip().upper() or None
        return (
            prefix.group("code").upper(),
            prefix.group("severity").lower(),
            prefix.group("ref"),
            sub_code,
        )

    if settings.ISSUE_GATE_ENABLED and issue_type(old_message) != issue_type(new_message):
        raise ValidationError(
            "The error code, sub_code, severity, and alert reference of an issue cannot be edited; "
            "resolve it and open a new issue instead"
        )


def is_issue_addressed(comments: Iterable[Any]) -> bool:
    """Whether an unresolved issue has `[ADDRESSED]` as its latest lifecycle marker."""

    ordered = sorted(comments, key=_comment_id)
    for comment in reversed(ordered):
        msg = (comment.message or "").lstrip()
        if msg.startswith(ADDRESSED_MARKER):
            return True
        if msg.startswith((REOPENED_MARKER, UNCLEAR_MARKER)):
            return False
    return False


def is_issue_unclear(comments: Iterable[Any]) -> bool:
    """Whether an unresolved issue has `[UNCLEAR]` as its latest lifecycle marker."""

    ordered = sorted(comments, key=_comment_id)
    for comment in reversed(ordered):
        msg = (comment.message or "").lstrip()
        if msg.startswith(UNCLEAR_MARKER):
            return True
        if msg.startswith((ADDRESSED_MARKER, REOPENED_MARKER)):
            return False
    return False


def is_issue_disputed_comments(comments: Iterable[Any]) -> bool:
    """Whether an issue has an active `[ADDRESSED]` dispute marker (preserved across `[UNCLEAR]`
    escalations until `[REOPENED]` or closed)."""

    return _domain_is_issue_disputed_comments(comments)


def get_issue_resolution_status(*, resolved: bool, comments: Iterable[Any]) -> str:
    """Lifecycle status matching cvat-ui/src/utils/issue-resolution.ts."""

    if not resolved:
        ordered_open = sorted(comments, key=_comment_id)
        for comment in reversed(ordered_open):
            msg = (comment.message or "").lstrip()
            if msg.startswith(ADDRESSED_MARKER):
                return "addressed"
            if msg.startswith(UNCLEAR_MARKER):
                return "unclear"
            if msg.startswith(REOPENED_MARKER):
                return "open"
        return "open"

    ordered = sorted(comments, key=_comment_id)
    for comment in reversed(ordered):
        msg = (comment.message or "").lstrip()
        if msg.startswith(PRELABEL_FP_MARKER):
            return "prelabel-fp"
        if msg.startswith(NOT_AN_ISSUE_MARKER):
            return "not-an-issue"
        if msg.startswith(REOPENED_MARKER):
            return "resolved"
    return "resolved"


LIFECYCLE_MARKERS: tuple[str, ...] = (
    ADDRESSED_MARKER,
    UNCLEAR_MARKER,
    NOT_AN_ISSUE_MARKER,
    PRELABEL_FP_MARKER,
    REOPENED_MARKER,
    RESOLVED_MARKER,
    QC_FIXED_MARKER,
)

# Attribute set (in memory) on an Issue instance by IssueGateEnforcer when a request reopens it, so
# the post_save signal can credit the [REOPENED] comment it adds to that user.
REOPEN_ACTOR_ATTR = "_cvat_ext_reopen_actor"


def is_lifecycle_marker(message: str | None) -> bool:
    return (message or "").lstrip().startswith(LIFECYCLE_MARKERS)


def needs_reopen_marker(comments: Iterable[Any]) -> bool:
    """Whether reopening an issue must add `[REOPENED]` so that it reads as plain "open".

    True when the latest lifecycle marker is anything but `[REOPENED]`: without it, a reopened
    issue that was `[ADDRESSED]` would still count as addressed (and pass the submission gate),
    and one marked `[NOT-AN-ISSUE]` would come back as a false alarm once resolved again.
    """

    for comment in sorted(comments, key=_comment_id, reverse=True):
        msg = (comment.message or "").lstrip()
        if msg.startswith(REOPENED_MARKER):
            return False
        if msg.startswith(LIFECYCLE_MARKERS):
            return True
    return False


def add_reopen_marker_if_needed(issue: Any, actor: Any) -> Any:
    """Adds `[REOPENED]` to an unresolved issue when `needs_reopen_marker` says so.

    Idempotent: called by every reopen path (atomic and bulk QC transitions, and the Issue
    post_save signal that covers a plain `PATCH /api/issues/<id> {"resolved": false}`), so the
    second caller finds the marker already there. Returns the created comment or None.
    """

    from cvat.apps.engine.models import Comment

    if not needs_reopen_marker(Comment.objects.filter(issue_id=issue.id).only("id", "message")):
        return None
    return Comment.objects.create(issue=issue, owner=actor, message=REOPENED_MARKER)


def find_blocking_issues(
    issues: Iterable[OpenIssue],
    taxonomy: Mapping[str, TaxonomyCode] | None,
    *,
    untyped_policy: str = "block",
) -> list[BlockingIssue]:
    blocking: list[BlockingIssue] = []
    for issue in issues:
        if taxonomy is None:
            prefix = ISSUE_PREFIX.match(issue.message.strip())
            code = prefix.group("code") if prefix else None
            sub_code = (parse_params_tag(issue.message).get("sub_code") or "").strip().upper() or None
            blocking.append(BlockingIssue(issue, BlockReason.FIX, sub_code or code))
            continue

        prefix = ISSUE_PREFIX.match(issue.message.strip())
        if not prefix:
            if untyped_policy != "warn":
                blocking.append(BlockingIssue(issue, BlockReason.UNTYPED))
            continue

        code = prefix.group("code").upper()
        sub_code = (parse_params_tag(issue.message).get("sub_code") or "").strip().upper() or None
        code_hit = lookup_taxonomy_entry(taxonomy, code)
        sub_hit = lookup_taxonomy_entry(taxonomy, sub_code) if sub_code else None
        if code_hit is None:
            blocking.append(BlockingIssue(issue, BlockReason.UNKNOWN_CODE, code))
        elif code_hit[1].owner == "pipeline":
            blocking.append(BlockingIssue(issue, BlockReason.HOLD, code))
        elif code_hit[1].owner == "escalation" and not issue.has_ruling:
            blocking.append(BlockingIssue(issue, BlockReason.HOLD, code))
        elif not issue.has_ruling and (
            sub_code in ("CLS-UNK", "CLS-UNCL")
            or (sub_hit is not None and sub_hit[1].owner in ("pipeline", "escalation"))
        ):
            blocking.append(BlockingIssue(issue, BlockReason.HOLD, sub_code))
        elif issue.has_ruling or _effective_severity(
            code_hit[1], prefix.group("severity").lower()
        ) in ("critical", "major", "minor"):
            blocking.append(BlockingIssue(issue, BlockReason.FIX, sub_code or code))

    return blocking


def describe_blocking_issues(blocking: list[BlockingIssue], action: str = "accepted") -> str:
    lines = [
        f"#{b.issue.id} on frame {b.issue.frame}"
        + (f" ({b.code})" if b.code else "")
        + f" {b.reason.value}"
        for b in blocking[:_MAX_LISTED_ISSUES]
    ]
    if len(blocking) > _MAX_LISTED_ISSUES:
        lines.append(f"and {len(blocking) - _MAX_LISTED_ISSUES} more")
    return (
        f"The job cannot be {action} while {len(blocking)} open issue(s) block it: "
        + "; ".join(lines)
    )


def is_job_acceptance(*, old_stage: str, old_state: str, new_stage: str, new_state: str) -> bool:
    """Whether a stage or state change accepts the job's annotations."""

    from cvat.apps.engine.models import StageChoice, StateChoice

    l2_qc_stage = str(getattr(StageChoice, "L2_QC", "l2_qc"))
    moved_to_l2_qc = new_stage == l2_qc_stage and old_stage != l2_qc_stage
    l2_qc_completed = (
        new_stage == l2_qc_stage
        and new_state == StateChoice.COMPLETED
        and (old_stage != l2_qc_stage or old_state != StateChoice.COMPLETED)
    )
    moved_to_acceptance = (
        new_stage == StageChoice.ACCEPTANCE and old_stage != StageChoice.ACCEPTANCE
    )
    acceptance_completed = (
        new_stage == StageChoice.ACCEPTANCE
        and new_state == StateChoice.COMPLETED
        and (old_stage != StageChoice.ACCEPTANCE or old_state != StateChoice.COMPLETED)
    )
    validation_completed = (
        new_stage == StageChoice.VALIDATION
        and new_state == StateChoice.COMPLETED
        and (old_stage != StageChoice.VALIDATION or old_state != StateChoice.COMPLETED)
    )
    return (
        moved_to_l2_qc
        or l2_qc_completed
        or moved_to_acceptance
        or acceptance_completed
        or validation_completed
    )


@dataclass(frozen=True)
class IssueRoles:
    """Who is who for an issue, as user IDs."""

    issue_owner_id: int | None
    job_assignee_id: int | None
    job_stage: str
    task_staff_ids: frozenset[int]  # task and project owners and assignees
    project_owner_id: int | None = None
    project_assignee_id: int | None = None
    task_owner_id: int | None = None
    task_assignee_id: int | None = None


_ROLE_TITLES: dict[str, str] = {
    "annotator": "Annotator",
    "l1_qc": "QC Lv1",
    "l2_qc": "QC Lv2",
    "dept_head": "PM",
}

VALID_QC_ROLES: tuple[str, ...] = (
    "annotator",
    "l1_qc",
    "l2_qc",
    "dept_head",
)

_ROLE_UNSET: Any = object()


def _resolve_qc_role_from_parts(
    *,
    user_id: int | None,
    privilege: str | None,
    org_role: str | None,
    roles: IssueRoles,
    roster: Mapping[str, int | None] | None = None,
) -> str | None:
    if user_id is None:
        return None

    raw_stage = roles.job_stage
    job_stage = raw_stage.value if isinstance(raw_stage, Enum) else str(raw_stage or "")
    has_explicit_staff = any(
        uid is not None
        for uid in (
            roles.project_owner_id,
            roles.project_assignee_id,
            roles.task_owner_id,
            roles.task_assignee_id,
        )
    )

    # An explicit roster QC slot always wins over platform privilege: an admin / org owner /
    # project owner rostered as L1 or L2 QC must act (and be gated) as that reviewer, not as
    # Dept Head. Privilege only grants `dept_head` when the user holds no reviewer slot.
    if roster is not None:
        if roster.get("dept_head_id") is not None and user_id == roster.get("dept_head_id"):
            return "dept_head"
        if roster.get("l2_qc_id") is not None and user_id == roster.get("l2_qc_id"):
            return "l2_qc"
        if roster.get("l1_qc_id") is not None and user_id == roster.get("l1_qc_id"):
            return "l1_qc"
        if roster.get("team_lead_id") is not None and user_id == roster.get("team_lead_id"):
            return "l1_qc"

    if (
        privilege == "admin"
        or org_role in ("owner", "maintainer")
        or (roles.project_owner_id is not None and user_id == roles.project_owner_id)
    ):
        return "dept_head"

    if (
        (roles.project_assignee_id is not None and user_id == roles.project_assignee_id)
        or (
            roles.task_owner_id is not None
            and user_id == roles.task_owner_id
            and org_role != "supervisor"
        )
        or (not has_explicit_staff and user_id in roles.task_staff_ids and org_role != "supervisor")
        or (
            job_stage in ("l2_qc", "acceptance")
            and roles.job_assignee_id is not None
            and user_id == roles.job_assignee_id
            and org_role != "worker"
        )
    ):
        return "l2_qc"

    has_rostered_supervisor = roster is not None and any(
        roster.get(k) is not None for k in ("l1_qc_id", "l2_qc_id", "dept_head_id")
    )
    is_rostered_annotator = (
        roster is not None
        and roster.get("annotator_id") is not None
        and user_id == roster.get("annotator_id")
    )
    is_annotation_assignee = (
        job_stage == "annotation"
        and roles.job_assignee_id is not None
        and user_id == roles.job_assignee_id
    )
    if (
        has_rostered_supervisor
        and is_rostered_annotator
        and (roles.task_assignee_id is None or user_id != roles.task_assignee_id)
    ):
        return "annotator"

    if (
        org_role == "supervisor"
        or (
            job_stage == "validation"
            and roles.job_assignee_id is not None
            and user_id == roles.job_assignee_id
            and org_role != "worker"
        )
        or (roles.task_assignee_id is not None and user_id == roles.task_assignee_id)
        or (
            roles.issue_owner_id is not None
            and user_id == roles.issue_owner_id
            and org_role != "worker"
            and not is_rostered_annotator
            and not is_annotation_assignee
        )
    ):
        return "l1_qc"

    if is_annotation_assignee or is_rostered_annotator:
        return "annotator"

    return None


def can_change_issue_resolution(
    *, user_id: int, privilege: str | None, org_role: str | None, roles: IssueRoles
) -> bool:
    """Whether a user may resolve or reopen a regular issue: QC L1/L2 and Dept Head may;
    annotators and unassigned users may not."""

    role = _resolve_qc_role_from_parts(
        user_id=user_id,
        privilege=privilege,
        org_role=org_role,
        roles=roles,
    )
    return role in ("dept_head", "l2_qc", "l1_qc")


def _job_roles(job: Any, issue_owner_id: int | None) -> IssueRoles:
    segment = getattr(job, "segment", None)
    task = getattr(segment, "task", None)
    project = getattr(task, "project", None)
    task_owner_id = getattr(task, "owner_id", None)
    task_assignee_id = getattr(task, "assignee_id", None)
    project_owner_id = getattr(project, "owner_id", None) if project is not None else None
    project_assignee_id = getattr(project, "assignee_id", None) if project is not None else None
    staff: set[int | None] = {
        task_owner_id,
        task_assignee_id,
        project_owner_id,
        project_assignee_id,
    }
    raw_stage = getattr(job, "stage", None)
    job_stage = raw_stage.value if isinstance(raw_stage, Enum) else str(raw_stage or "")
    return IssueRoles(
        issue_owner_id=issue_owner_id,
        job_assignee_id=getattr(job, "assignee_id", None),
        job_stage=job_stage,
        task_staff_ids=frozenset(uid for uid in staff if uid is not None),
        project_owner_id=project_owner_id,
        project_assignee_id=project_assignee_id,
        task_owner_id=task_owner_id,
        task_assignee_id=task_assignee_id,
    )


def resolve_user_qc_role(
    request: Any,
    job: Any,
    *,
    issue_owner_id: int | None = None,
) -> str | None:
    """Resolves the closed 4-role RBAC tier (`dept_head`, `l2_qc`, `l1_qc`, `annotator`),
    returning `None` when the user holds no assigned QC pipeline role on the job."""

    user = getattr(request, "user", None) if request is not None else None
    user_id = getattr(user, "id", None) if user is not None else None
    if user_id is None:
        return None

    from cvat.apps.iam import permissions as iam_permissions

    privilege: str | None = None
    org_role: str | None = None
    try:
        get_iam_context: Callable[[object, object], dict[str, Any]] = getattr(
            iam_permissions, "get_iam_context"
        )
        iam_context = get_iam_context(request, job)
        privilege = iam_context.get("group_name")
        org_role = iam_context.get("org_role")
    except Exception:
        privilege = None
        org_role = None

    if bool(getattr(user, "is_superuser", False)):
        privilege = "admin"

    from cvat_ext.job_roster import (
        get_db_inspection_state,
        get_effective_job_roster,
        get_job_annotator_rework_count,
        get_job_pipeline_step,
        get_job_review_round,
    )

    return _resolve_qc_role_from_parts(
        user_id=user_id,
        privilege=privilege,
        org_role=org_role,
        roles=_job_roles(job, issue_owner_id),
        roster=get_effective_job_roster(job),
    )


def check_user_has_job_role(request: Any, job: Any) -> str | None:
    """Resolves the caller's 5-tier QC role on `job` and raises `PermissionDenied` (`403`)
    when `settings.ISSUE_GATE_ENABLED` is True and `role not in VALID_QC_ROLES`."""

    role = resolve_user_qc_role(request, job)
    if not getattr(settings, "ISSUE_GATE_ENABLED", False):
        return role
    if role not in VALID_QC_ROLES:
        raise PermissionDenied("Access denied: user has no assigned QC pipeline role on this job")
    return role


def user_is_senior_qc(request: Any, job: Any) -> bool:
    """Whether the user is senior QC (`dept_head` or `l2_qc`) when the issue gate is enabled."""

    return not settings.ISSUE_GATE_ENABLED or resolve_user_qc_role(request, job) in (
        "dept_head",
        "l2_qc",
    )


def user_can_adjudicate_escalation(request: Any, job: Any) -> bool:
    """Whether the user may adjudicate/resolve `CLS-UNK` (`owner == 'escalation'`) issues."""

    return not settings.ISSUE_GATE_ENABLED or resolve_user_qc_role(request, job) in (
        "dept_head",
        "l2_qc",
        "l1_qc",
    )


def _is_qc(request: Any, job: Any, *, issue_owner_id: int | None) -> bool:
    return resolve_user_qc_role(request, job, issue_owner_id=issue_owner_id) in (
        "dept_head",
        "l2_qc",
        "l1_qc",
    )


def _all_issue_comments(issue: Any) -> list[Any]:
    comments_rel = getattr(issue, "comments", None)
    if comments_rel is None:
        return []
    if hasattr(comments_rel, "all"):
        return list(comments_rel.all())
    if hasattr(comments_rel, "order_by"):
        ordered = comments_rel.order_by("id")
        if hasattr(ordered, "all"):
            return list(ordered.all())
    if isinstance(comments_rel, Iterable):
        return list(comments_rel)
    return []


def _issue_comment_count(issue: Any) -> int:
    comments_rel = getattr(issue, "comments", None)
    if comments_rel is None:
        return 0
    count_fn = getattr(comments_rel, "count", None)
    if callable(count_fn):
        try:
            cnt = count_fn()
            if isinstance(cnt, int):
                return cnt
        except Exception:
            pass
    return len(_all_issue_comments(issue))


def _issue_code_and_owner(issue: Any) -> tuple[str | None, str | None]:
    first_msg = _first_comment_message(issue)
    if not first_msg:
        return (None, None)
    prefix = ISSUE_PREFIX.match(first_msg)
    if not prefix:
        return (None, None)
    code = prefix.group("code").upper()
    sub_code = (parse_params_tag(first_msg).get("sub_code") or "").strip().upper() or None
    issue_jid = getattr(getattr(issue, "job", None), "id", None)
    taxonomy = get_configured_taxonomy(job_id=issue_jid if isinstance(issue_jid, int) else None)
    if taxonomy:
        code_hit = lookup_taxonomy_entry(taxonomy, code)
        sub_hit = lookup_taxonomy_entry(taxonomy, sub_code) if sub_code else None
        if code_hit is not None:
            owner = code_hit[1].owner
            if sub_hit is not None and sub_hit[1].owner == "escalation":
                return (sub_code, "escalation")
            if sub_code in ("CLS-UNK", "CLS-UNCL"):
                return (sub_code, "escalation")
            return (code, owner)
        if sub_hit is not None:
            return (sub_code, sub_hit[1].owner)
    if code in ("CLS-UNK", "CLS-UNCL") or sub_code in ("CLS-UNK", "CLS-UNCL"):
        esc_code = sub_code if sub_code in ("CLS-UNK", "CLS-UNCL") else code
        return (esc_code, "escalation")
    return (code, None)


def extract_effective_issue_severity(
    issue: Any,
    taxonomy: Mapping[str, TaxonomyCode] | None = None,
) -> str:
    """Returns the effective normalized severity (`minor`, `major`, `critical`) of `issue`."""
    first_msg = _first_comment_message(issue)
    prefix = ISSUE_PREFIX.match(first_msg) if first_msg else None
    if not prefix:
        return "major"
    raw_sev = (prefix.group("severity") or "").strip().lower()
    if raw_sev in _SEVERITY_RANK:
        return raw_sev
    code = (prefix.group("code") or "").strip().upper()
    if taxonomy is None:
        issue_jid = getattr(getattr(issue, "job", None), "id", None)
        taxonomy = get_configured_taxonomy(job_id=issue_jid if isinstance(issue_jid, int) else None)
    if taxonomy and code in taxonomy:
        return str(taxonomy[code].severity or "major").strip().lower()
    return "major"


def can_qc_act_at_step(role: str | None, step: str | None) -> bool:
    """Hierarchical QC defect/adjudication authority across active and subordinate steps."""
    norm_step = "l1_qc" if step == "team_lead" else (step or "")
    if norm_step == "completed" or not norm_step:
        return False
    allowed: dict[str, tuple[str, ...]] = {
        "l1_qc": ("pre_qc", "annotator", "l1_qc"),
        "l2_qc": ("pre_qc", "annotator", "l1_qc", "l2_qc"),
        "dept_head": ("pre_qc", "annotator", "l1_qc", "l2_qc", "dept_head"),
    }
    return norm_step in allowed.get(role or "", ())


def can_qc_mutate_at_step(role: str | None, step: str | None) -> bool:
    """Hierarchical 3D annotation mutation authority across active and subordinate review steps.
    Reviewers never edit 3D cuboids during `annotator` step — they flag defects or pull the job.
    """
    norm_step = "l1_qc" if step == "team_lead" else (step or "")
    if norm_step == "completed" or not norm_step:
        return False
    allowed: dict[str, tuple[str, ...]] = {
        "l1_qc": ("pre_qc", "l1_qc"),
        "l2_qc": ("pre_qc", "l1_qc", "l2_qc"),
        "dept_head": ("pre_qc", "l1_qc", "l2_qc", "dept_head"),
    }
    return norm_step in allowed.get(role or "", ())


def check_qc_step_authority(request: Any, job: Any, verb: str = "change issues") -> None:
    """Server-side step gate shared by every QC issue mutation (resolve, reopen, adjudicate,
    QC-fix, not-an-issue, dismiss, mark addressed).

    - Completed jobs are frozen for everyone.
    - A QC role may only act while the job is at its own or a subordinate step
      (`can_qc_act_at_step`): L1 cannot touch issues once the job is with L2 / Dept Head.
    Non-QC callers are left to the role-specific checks.
    """
    if not settings.ISSUE_GATE_ENABLED or request is None or job is None:
        return
    from cvat_ext.job_roster import get_job_pipeline_step

    step = get_job_pipeline_step(job)
    if step == "completed":
        raise PermissionDenied(f"Completed jobs are locked; you cannot {verb} after final acceptance.")
    role = resolve_user_qc_role(request, job)
    if role in ("l1_qc", "l2_qc", "dept_head") and not can_qc_act_at_step(role, step):
        raise PermissionDenied(
            f"{_ROLE_TITLES.get(role, role)} cannot {verb} while the job is at step '{step or 'unknown'}'."
        )


def check_minor_defect_requires_annotator_fix(issue: Any, transition: str) -> None:
    """Enforces annotator accountability for `minor` defects:
    - QC may directly fix (`qc_fixed`) ONLY `major` and `critical` defects, never `minor`.
    - Unaddressed non-disputed `minor` defects cannot be resolved/accepted directly by QC;
      the Annotator must fix the 3D annotation and mark Fixed Full Track (`[ADDRESSED]`).
    """
    if not settings.ISSUE_GATE_ENABLED:
        return
    code, owner = _issue_code_and_owner(issue)
    comments = _all_issue_comments(issue)
    if (
        owner == "pipeline"
        or (code or "").upper().startswith("FMT-")
        or (owner == "escalation" and not has_active_ruling(comments))
    ):
        return
    if extract_effective_issue_severity(issue) != "minor":
        return
    if transition == "qc_fixed":
        raise ValidationError(
            "Minor-severity defects cannot be fixed directly by QC; return the job to the Annotator "
            "to fix across the full track (or upgrade severity to Major/Critical first)."
        )
    if transition == "resolve":
        status = get_issue_resolution_status(
            resolved=bool(getattr(issue, "resolved", False)),
            comments=comments,
        )
        if status != "addressed" and not _is_issue_disputed(issue):
            raise ValidationError(
                "Unaddressed minor defects cannot be accepted directly by QC; the Annotator must fix "
                "the annotation and mark Fixed Full Track first (or dismiss as Not an Issue if false alarm)."
            )


def _is_issue_disputed(issue: Any) -> bool:
    if bool(getattr(issue, "resolved", False)):
        return False
    return is_issue_disputed_comments(_all_issue_comments(issue))


def can_creator_delete_fresh_escalation_pin(request: Any, issue: Any) -> bool:
    """Allows an `annotator` or `l1_qc` pin creator to delete their own newly placed `CLS-UNK` / `CLS-UNCL`
    escalation pin before any follow-up comments are posted."""

    if not settings.ISSUE_GATE_ENABLED:
        return False
    user_id = getattr(getattr(request, "user", None), "id", None)
    owner_id = getattr(issue, "owner_id", None)
    if user_id is None or owner_id is None or user_id != owner_id:
        return False
    if bool(getattr(issue, "resolved", False)):
        return False
    _, owner = _issue_code_and_owner(issue)
    if owner != "escalation":
        return False
    role = resolve_user_qc_role(request, getattr(issue, "job", None), issue_owner_id=owner_id)
    if role not in ("annotator", "l1_qc"):
        return False
    return _issue_comment_count(issue) <= 1


def user_can_flag_issues(request: Any, job: Any) -> bool:
    """Whether the user may create issues in this job (QC/Dept Head can flag defects; annotators can escalate unknowns)."""
    if not settings.ISSUE_GATE_ENABLED:
        return True
    role = resolve_user_qc_role(request, job)
    return role in ("l1_qc", "l2_qc", "dept_head", "annotator")


def user_can_flag_defects(request: Any, job: Any) -> bool:
    """Whether the user may create QC defect issues (`l1_qc`, `l2_qc`, or `dept_head`) when the issue gate is enabled."""
    return not settings.ISSUE_GATE_ENABLED or resolve_user_qc_role(request, job) in (
        "l1_qc",
        "l2_qc",
        "dept_head",
    )


def user_can_resolve_issues(request: Any, job: Any) -> bool:
    """Whether the user may resolve or reopen regular QC defect issues (`dept_head`, `l2_qc`, `l1_qc`)."""
    return not settings.ISSUE_GATE_ENABLED or resolve_user_qc_role(request, job) in (
        "dept_head",
        "l2_qc",
        "l1_qc",
    )


def user_can_review_workspace(request: Any, job: Any) -> bool:
    """Whether the user may enter the Review workspace (`l1_qc`, `l2_qc`, `dept_head`)."""
    return not settings.ISSUE_GATE_ENABLED or resolve_user_qc_role(request, job) in (
        "l1_qc",
        "l2_qc",
        "dept_head",
    )


def user_can_mutate_annotations(
    request: Any,
    job: Any,
    *,
    _role: Any = _ROLE_UNSET,
) -> bool:
    """Boolean capability wrapper matching `check_user_can_mutate_annotations`."""
    if not settings.ISSUE_GATE_ENABLED:
        return True
    if request is None or job is None:
        return False
    try:
        check_user_can_mutate_annotations(request, job, _role=_role)
        return True
    except PermissionDenied:
        return False


def get_user_qc_capabilities(
    request: Any,
    job: Any,
    *,
    role: Any = _ROLE_UNSET,
) -> dict[str, Any]:
    """Computes the explicit 4-role RBAC capability dictionary for `(request, job)`."""
    raw_role = resolve_user_qc_role(request, job) if role is _ROLE_UNSET else role
    eff_role: str | None = (
        raw_role if isinstance(raw_role, str) and raw_role in VALID_QC_ROLES else None
    )
    gate_on = bool(getattr(settings, "ISSUE_GATE_ENABLED", True))
    # Capabilities mirror the server-side step gates exactly, so the UI never offers an
    # action the backend would reject (and never hides one it would allow).
    step: str | None = None
    if job is not None:
        try:
            from cvat_ext.job_roster import get_job_pipeline_step

            step = get_job_pipeline_step(job)
        except Exception:
            step = None
    is_qc_role = eff_role in ("l1_qc", "l2_qc", "dept_head")
    qc_active = is_qc_role and (step is None or can_qc_act_at_step(eff_role, step))
    annotator_active = eff_role == "annotator" and step in (None, "annotator")
    return {
        "user_role": eff_role,
        "pipeline_step": step,
        "can_flag": (not gate_on) or qc_active or annotator_active,
        "can_flag_defects": (not gate_on) or qc_active,
        "can_resolve": (not gate_on) or qc_active,
        "can_adjudicate_escalation": (not gate_on) or qc_active,
        "can_review_workspace": (not gate_on) or eff_role in ("l1_qc", "l2_qc", "dept_head"),
        "can_mutate_annotations": user_can_mutate_annotations(request, job, _role=eff_role),
        "can_manage_roster": eff_role in ("dept_head", "l2_qc", "l1_qc"),
        "can_manage_senior_roster": eff_role == "dept_head",
        "can_reopen_dismissed_fp": (not gate_on) or eff_role == "l1_qc",
        "can_execute_tools": eff_role in ("l1_qc", "l2_qc", "dept_head"),
        "can_manage_integrations": eff_role == "dept_head",
    }


def user_can_execute_tools(request: Any, job: Any) -> bool:
    """Whether the caller holds a QC tool-execution role (`l1_qc`, `l2_qc`, `dept_head`)."""
    return resolve_user_qc_role(request, job) in ("l1_qc", "l2_qc", "dept_head")


def user_is_dept_head(
    request: Any,
    job: Any = None,
    *,
    task_id: int | None = None,
) -> bool:
    """Whether the caller resolves strictly to `dept_head` (custom tools & webhooks manager)."""
    if job is not None:
        return resolve_user_qc_role(request, job) == "dept_head"

    user = getattr(request, "user", None) if request is not None else None
    user_id = getattr(user, "id", None) if user is not None else None
    if user_id is None:
        return False
    if bool(getattr(user, "is_superuser", False)):
        return True

    try:
        from cvat.apps.iam import permissions as iam_permissions

        iam_context = iam_permissions.get_iam_context(request, None)
        if iam_context.get("group_name") == "admin" or iam_context.get("org_role") == "owner":
            return True
    except Exception:
        pass

    if task_id is not None:
        try:
            from cvat.apps.engine import models as engine_models

            task_obj = (
                engine_models.Task.objects.select_related("project")
                .filter(id=int(task_id))
                .first()
            )
            if task_obj is not None and getattr(task_obj, "project", None) is not None:
                if getattr(task_obj.project, "owner_id", None) == user_id:
                    return True
        except Exception:
            pass
        try:
            from cvat_ext.models import TaskRoster

            if TaskRoster.objects.filter(
                task_id=int(task_id), dept_head_id=int(user_id)
            ).exists():
                return True
        except Exception:
            pass
        try:
            from cvat_ext.job_roster import get_effective_job_roster

            fake_job = SimpleNamespace(id=None, segment=SimpleNamespace(task_id=int(task_id)))
            if get_effective_job_roster(fake_job).get("dept_head_id") == user_id:
                return True
        except Exception:
            pass
        return False

    try:
        from cvat_ext.models import JobPipelineState, TaskRoster

        if TaskRoster.objects.filter(dept_head_id=int(user_id)).exists():
            return True
        if JobPipelineState.objects.filter(dept_head_id=int(user_id)).exists():
            return True
    except Exception:
        pass
    return False


def user_is_job_qc(request: Any, job: Any) -> bool:
    """Whether the user is QC for the job, *regardless of whether the issue gate is on*.

    Use this for data that must stay hidden from annotators even in upstream mode, such as
    Ground-Truth (honeypot) positions. `user_can_flag_issues` is true for everyone while the gate
    is off, which would leak the honeypot."""

    return _is_qc(request, job, issue_owner_id=None)


def check_user_can_create_issue(request: Any, job: Any, message: str = "") -> None:
    """Raises a permission error if the user is not permitted to create this issue.
    - L1 QC & L2 QC can create any defect issue.
    - `l1_qc`, `l2_qc`, and `dept_head` may create any defect issue (EXI-MISS, E2, etc.).
    - Annotators may ONLY escalate unknown or unclear objects / ask for clarification (CLS-UNK, CLS-UNCL).
    - Annotators CANNOT create EXI-MISS (missing objects), E2 Wrong Class, or other QC defects.
    - Unassigned users cannot create issues directly.
    """

    if not settings.ISSUE_GATE_ENABLED or request is None:
        return

    role = resolve_user_qc_role(request, job)
    from cvat_ext.job_roster import get_job_pipeline_step

    step = get_job_pipeline_step(job)
    if step == "completed":
        raise PermissionDenied("Completed jobs are locked; no new issues can be opened.")

    if role in ("l1_qc", "l2_qc", "dept_head"):
        if not can_qc_act_at_step(role, step):
            raise PermissionDenied(
                f"{_ROLE_TITLES.get(role, role)} cannot open issues while the job is at step "
                f"'{step or 'unknown'}'."
            )
        validate_issue_params_tags(message)
        return

    if role == "annotator":
        if step != "annotator":
            raise PermissionDenied(
                "Annotators can only flag unclear/unknown objects while the job is at the annotator step."
            )
        msg_str = (message or "").strip()
        prefix = _NEW_ISSUE_PREFIX.match(msg_str)
        code = (prefix.group("code") if prefix else "").upper()
        sub_code = (parse_params_tag(msg_str).get("sub_code") or "").strip().upper()
        if code in ("CLS-UNK", "CLS-UNCL") or (
            code in ("E2", "E4") and sub_code in ("CLS-UNK", "CLS-UNCL")
        ):
            validate_issue_params_tags(msg_str)
            return
        raise PermissionDenied(
            "Annotators may only escalate unknown objects (CLS-UNK / CLS-UNCL) for clarification; "
            "only QC reviewers can flag defects or missing objects."
        )

    raise PermissionDenied(
        "Only QC reviewers (or annotators escalating unknown/unclear objects) may open issues."
    )


def check_user_can_post_comment(request: Any, issue: Any, message: str = "") -> None:
    """Validates resolution-marker comments (`[NOT-AN-ISSUE]`, `[REOPENED]`, `[UNCLEAR]`, `[ADDRESSED]`).

    - `[NOT-AN-ISSUE]`, `[REOPENED]`, and `[UNCLEAR]` are restricted to QC.
    - `[ADDRESSED]` may only be posted by the assigned annotator (in `annotation` stage) or QC,
      never on an already-resolved issue or a pipeline-owned (`FMT-*`) defect.
    - When `message == ""` (used as a guard for 3D position rebinding on `PATCH /api/issues/:id`),
      either QC or the assigned annotator in `annotation` stage is permitted.
    """

    if not settings.ISSUE_GATE_ENABLED:
        return
    if message == "":
        is_qc = _is_qc(request, issue.job, issue_owner_id=issue.owner_id)
        is_assigned_annotator = (
            getattr(issue.job, "stage", None) == "annotation"
            and getattr(issue.job, "assignee_id", None) is not None
            and request.user.id == issue.job.assignee_id
        )
        if not (is_qc or is_assigned_annotator):
            raise PermissionDenied("Only QC or the assigned annotator can rebind an issue position")
        return

    stripped = message.lstrip()
    if has_ruling_tag_in_message(stripped):
        check_qc_step_authority(request, issue.job, "issue or alter a ruling")
        if not user_can_adjudicate_escalation(request, issue.job):
            raise PermissionDenied(
                "Only QC L1, QC L2, or Department Head may post or alter [RULING:...] tags"
            )
    if is_lifecycle_marker(stripped):
        check_qc_step_authority(request, issue.job, "change issue status")
    if stripped.startswith((NOT_AN_ISSUE_MARKER, REOPENED_MARKER, UNCLEAR_MARKER, RESOLVED_MARKER, QC_FIXED_MARKER)):
        if CONSENSUS_BASIS_TAG in stripped or CUSTOMER_BASIS_TAG in stripped:
            if not user_can_adjudicate_escalation(request, issue.job):
                raise PermissionDenied(
                    "Only QC L1, QC L2, or Department Head may adjudicate issues via consensus or customer ruling"
                )
            return
        code, owner = _issue_code_and_owner(issue)
        if owner == "escalation":
            if stripped.startswith(UNCLEAR_MARKER):
                if not (
                    _is_qc(request, issue.job, issue_owner_id=issue.owner_id)
                    or user_can_adjudicate_escalation(request, issue.job)
                ):
                    raise PermissionDenied(
                        "Only QC can escalate or adjudicate an escalation issue"
                    )
            elif not user_can_adjudicate_escalation(request, issue.job):
                raise PermissionDenied(
                    f"Escalation issue ({code or 'CLS-UNK'}) can only be resolved or dismissed by "
                    "QC L1, QC L2, or Department Head"
                )
            return

        if not _is_qc(request, issue.job, issue_owner_id=issue.owner_id):
            raise PermissionDenied(
                "Only QC can mark an issue as resolved, not an issue, unclear, or reopen it"
            )
        if stripped.startswith(QC_FIXED_MARKER):
            check_minor_defect_requires_annotator_fix(issue, "qc_fixed")
        elif stripped.startswith(RESOLVED_MARKER):
            check_minor_defect_requires_annotator_fix(issue, "resolve")
        return

    if stripped.startswith(PRELABEL_FP_MARKER):
        check_user_can_dismiss_prelabel_fp(request, issue)
        return

    if stripped.startswith(ADDRESSED_MARKER):
        check_user_can_mark_addressed(request, issue)
        addr_body = stripped[len(ADDRESSED_MARKER) :].strip()
        if re.match(r"^\[?dispute(?:d)?\]?\s*:?\s*$", addr_body, flags=re.IGNORECASE):
            raise ValidationError("A dispute reason is required")
        if (
            not _is_qc(request, issue.job, issue_owner_id=issue.owner_id)
            and not bool(re.search(r"\bdispute(?:d)?\b", addr_body, flags=re.IGNORECASE))
            and getattr(issue, "job", None) is not None
        ):
            check_track_frames_inspected_for_issue(issue.job, issue, request=request)


def check_user_can_dismiss_prelabel_fp(request: Any, issue: Any) -> None:
    """Allows the assigned annotator (during `annotator` step) or QC to dismiss a `prelabel`
    issue as a false positive. Strictly forbids dismissing `human_qc` or `pipeline` (`FMT-*`) issues."""
    if not settings.ISSUE_GATE_ENABLED:
        return
    from cvat_ext.job_roster import get_job_pipeline_step

    check_qc_step_authority(request, issue.job, "dismiss issues")
    is_qc = _is_qc(request, issue.job, issue_owner_id=issue.owner_id)
    step = get_job_pipeline_step(issue.job)
    is_assigned_annotator = (
        step == "annotator"
        and str(getattr(issue.job, "stage", "")) == "annotation"
        and getattr(issue.job, "assignee_id", None) is not None
        and getattr(getattr(request, "user", None), "id", None) == getattr(issue.job, "assignee_id", None)
    )
    if not (is_qc or is_assigned_annotator):
        raise PermissionDenied(
            "Only the assigned annotator (at the annotator step) or QC can dismiss a prelabelled false positive"
        )
    if bool(getattr(issue, "resolved", False)):
        raise ValidationError("Cannot dismiss an already closed issue")

    code, owner = _issue_code_and_owner(issue)
    if owner == "pipeline" or (code or "").upper().startswith("FMT-"):
        raise PermissionDenied(
            f"Pipeline data-hold issue ({code}) cannot be dismissed as a false positive"
        )

    cat_info = get_issue_category_info(issue)
    if cat_info.get("category") != "prelabel":
        raise PermissionDenied(
            "Only prelabelled issues may be dismissed as false positives; "
            "human-flagged QC issues must be fixed or disputed"
        )


def check_user_can_mark_addressed(request: Any, issue: Any) -> None:
    """Raises unless the user may post `[ADDRESSED]` on the issue: QC, or the job's assignee during
    annotation; never on a resolved issue or a pipeline defect.

    Shared by single comments, the atomic QC transition and bulk transitions, so none of them is a
    way around the others.
    """

    if not settings.ISSUE_GATE_ENABLED:
        return
    from cvat_ext.job_roster import get_job_pipeline_step

    check_qc_step_authority(request, issue.job, "mark issues addressed")
    is_qc = _is_qc(request, issue.job, issue_owner_id=issue.owner_id)
    is_assigned_annotator = (
        getattr(issue.job, "stage", None) == "annotation"
        and get_job_pipeline_step(issue.job) == "annotator"
        and getattr(issue.job, "assignee_id", None) is not None
        and request.user.id == issue.job.assignee_id
    )
    if not (is_qc or is_assigned_annotator):
        raise PermissionDenied("Only the assigned annotator or QC can mark an issue as addressed")
    if getattr(issue, "resolved", False):
        raise ValidationError("Cannot mark an already resolved issue as addressed")
    code, owner = _issue_code_and_owner(issue)
    if not is_qc and (
        owner == "pipeline"
        or (owner == "escalation" and not has_active_ruling(_all_issue_comments(issue)))
    ):
        raise ValidationError(
            f"Escalation issue or pipeline-owned defect ({code}) cannot be marked addressed by annotator"
        )


def _first_comment_message(issue: Any) -> str:
    comments_rel = getattr(issue, "comments", None)
    if comments_rel is None:
        return ""
    if hasattr(comments_rel, "order_by"):
        ordered = comments_rel.order_by("id")
        if hasattr(ordered, "first"):
            first_comment = ordered.first()
        elif hasattr(ordered, "all"):
            items = list(ordered.all())
            first_comment = items[0] if items else None
        else:
            first_comment = None
        return (first_comment.message if first_comment else "").strip()
    if isinstance(comments_rel, Iterable):
        items = list(comments_rel)
        if not items:
            return ""
        items.sort(key=lambda c: (getattr(c, "id", None) is None, getattr(c, "id", 0) or 0))
        return str(getattr(items[0], "message", "") or "").strip()
    return ""


def _is_first_comment(comment: Any, issue: Any) -> bool:
    comments_rel = getattr(issue, "comments", None)
    if comments_rel is None:
        return False
    if hasattr(comments_rel, "order_by"):
        ordered = comments_rel.order_by("id")
        if hasattr(ordered, "first"):
            first_comment = ordered.first()
        elif hasattr(ordered, "all"):
            items = list(ordered.all())
            first_comment = items[0] if items else None
        else:
            first_comment = None
        return first_comment is not None and first_comment.id == comment.id
    if isinstance(comments_rel, Iterable):
        items = list(comments_rel)
        if not items:
            return False
        items.sort(key=lambda c: (getattr(c, "id", None) is None, getattr(c, "id", 0) or 0))
        return getattr(items[0], "id", None) == getattr(comment, "id", None)
    return False


def _is_auto_filed(first_message: str) -> bool:
    prefix = ISSUE_PREFIX.match(first_message.strip())
    return bool(prefix and (prefix.group("ref") or "").startswith("auto:"))


def check_user_can_edit_comment(request: Any, comment: Any, new_message: str) -> None:
    """Comments carry the issue's type and lifecycle, so editing them is restricted while the gate is
    on (upstream lets any job staff member, including the annotator, edit any comment):

    - lifecycle markers are a record: they cannot be edited, nor can an edit add one;
    - the first comment holds the error code: only QC may edit its text, the code, severity and
      `[REF:...]` stay unchanged, and the first comment of an auto-filed issue cannot be edited at
      all (the auto-check reads its ref and frame span to track the defect);
    - any other comment can be edited only by its author.
    """

    if not settings.ISSUE_GATE_ENABLED:
        return
    issue = comment.issue
    old_message = str(getattr(comment, "message", "") or "")
    if has_ruling_tag_in_message(old_message) or has_ruling_tag_in_message(new_message):
        raise PermissionDenied(
            "Adjudication [RULING:...] tags cannot be added or altered by editing a comment"
        )
    if is_lifecycle_marker(old_message) or is_lifecycle_marker(new_message):
        raise PermissionDenied(
            "Resolution markers cannot be added or changed by editing a comment; "
            "use the issue's resolve, reopen or addressed actions instead"
        )
    if _is_first_comment(comment, issue):
        if _is_auto_filed(old_message):
            raise PermissionDenied(
                "The description of an auto-filed issue cannot be edited; "
                "mark it 'not an issue' if the finding is wrong"
            )
        if not _is_qc(request, issue.job, issue_owner_id=issue.owner_id):
            raise PermissionDenied("Only QC can edit the description of an issue")
        check_issue_type_unchanged(old_message, new_message)
        return
    if getattr(comment, "owner_id", None) != request.user.id:
        raise PermissionDenied("Only the author of a comment can edit it")


def check_user_can_delete_comment(request: Any, comment: Any) -> None:
    """While the gate is on: the first comment (the issue's code) and lifecycle markers cannot be
    deleted by anyone; other comments only by their author or QC."""

    if not settings.ISSUE_GATE_ENABLED:
        return
    issue = comment.issue
    if _is_first_comment(comment, issue):
        raise PermissionDenied(
            "The first comment holds the issue's error code and cannot be deleted; "
            "resolve or delete the issue instead"
        )
    if is_lifecycle_marker(getattr(comment, "message", "")) or has_ruling_tag_in_message(
        getattr(comment, "message", "")
    ):
        raise PermissionDenied("Resolution markers and rulings cannot be deleted; reopen or resolve the issue instead")
    if getattr(comment, "owner_id", None) != request.user.id and not _is_qc(
        request, issue.job, issue_owner_id=issue.owner_id
    ):
        raise PermissionDenied("Only the author of a comment or QC can delete it")


_FOUR_EYES_QC_ACTIONS: frozenset[str] = frozenset(
    {
        "not_an_issue",
        "resolve",
        "resolve_consensus",
        "resolve_customer",
        "adjudicate_ruling",
        "qc_fixed",
        "reopen",
        "reject_fix",
        "accept_job",
    }
)


def check_four_eyes_actor_conflict(
    request: Any,
    job: Any,
    *,
    action: str,
    final_acceptance: bool = False,
) -> None:
    """Enforces runtime four-eyes & anti-self-void invariants when `ISSUE_GATE_ENABLED` is True:

    - A user who is the job's annotator (rostered `annotator_id` or active annotation assignee)
      cannot resolve, void (`not_an_issue`), adjudicate, reopen, or accept their own job —
      even if they also hold `dept_head`, admin, org owner, or project owner privileges.
    - A user rostered as `l1_qc_id` cannot perform L2 QC / Dept Head acceptance or adjudication
      once the job is at `l2_qc`/`dept_head` (or on `final_acceptance`).
    """
    if not getattr(settings, "ISSUE_GATE_ENABLED", False) or request is None or job is None:
        return
    if action not in _FOUR_EYES_QC_ACTIONS:
        return
    actor_id = getattr(getattr(request, "user", None), "id", None)
    if not isinstance(actor_id, int) or isinstance(actor_id, bool):
        return

    from cvat_ext.job_roster import get_effective_job_roster, get_job_pipeline_step

    roster = get_effective_job_roster(job)
    step = get_job_pipeline_step(job)
    raw_stage = getattr(job, "stage", None)
    stage = raw_stage.value if isinstance(raw_stage, Enum) else str(raw_stage or "")

    annotator_ids: set[int] = set()
    rostered_ann = roster.get("annotator_id")
    if isinstance(rostered_ann, int) and not isinstance(rostered_ann, bool):
        annotator_ids.add(rostered_ann)
    job_assignee_id = getattr(job, "assignee_id", None)
    if (
        stage == "annotation"
        and step == "annotator"
        and isinstance(job_assignee_id, int)
        and not isinstance(job_assignee_id, bool)
    ):
        annotator_ids.add(job_assignee_id)

    if actor_id in annotator_ids:
        raise PermissionDenied(
            "Four-eyes violation: the job annotator cannot resolve, void, adjudicate, or accept their own job."
        )

    rostered_l1 = roster.get("l1_qc_id")
    if (
        isinstance(rostered_l1, int)
        and not isinstance(rostered_l1, bool)
        and actor_id == rostered_l1
        and (final_acceptance or step in ("l2_qc", "dept_head"))
    ):
        raise PermissionDenied(
            "Four-eyes violation: L1 QC reviewer cannot adjudicate or accept at L2 QC / Dept Head stage."
        )


def check_user_can_change_issue_resolution(request: Any, issue: Any) -> None:
    """Raises a permission error if the user may not resolve or reopen the issue."""

    if not settings.ISSUE_GATE_ENABLED:
        return
    check_qc_step_authority(request, issue.job, "resolve or reopen issues")
    code, owner = _issue_code_and_owner(issue)
    if owner == "escalation":
        if not user_can_adjudicate_escalation(request, issue.job):
            raise PermissionDenied(
                f"Escalation issue ({code or 'CLS-UNK'}) can only be resolved or dismissed by "
                "QC L1, QC L2, or Department Head"
            )
        check_four_eyes_actor_conflict(request, issue.job, action="resolve")
        return

    if not _is_qc(request, issue.job, issue_owner_id=issue.owner_id):
        raise PermissionDenied(
            "Only QC can resolve or reopen issues: the issue author, task or project staff, "
            "organization maintainers, or the job assignee during validation"
        )
    check_four_eyes_actor_conflict(request, issue.job, action="resolve")


def check_user_can_edit_issue(request: Any, issue: Any) -> None:
    """Authorizes structured defect edits (`IssueQcTransitionView` `edit_defect`).

    - Only `l1_qc`, `l2_qc`, and `dept_head` may edit defects, and only while the job is at their
      own active pipeline step (`l1_qc` at `pre_qc`/`l1_qc`; `l2_qc` at `l2_qc`; `dept_head` at
      `dept_head`).
    - Completed jobs, already-resolved issues (until reopened), and pipeline-owned `FMT-*` issues
      cannot be edited.
    """

    if not settings.ISSUE_GATE_ENABLED or request is None:
        return

    job = getattr(issue, "job", None)
    # Intentionally omit issue_owner_id so annotators who opened a CLS-UNK pin never gain QC privileges.
    role = resolve_user_qc_role(request, job) if job is not None else (
        "dept_head" if bool(getattr(getattr(request, "user", None), "is_superuser", False)) else None
    )
    if role not in ("l1_qc", "l2_qc", "dept_head"):
        raise PermissionDenied("Only L1 QC, L2 QC, or Department Head can edit defects.")

    if job is not None:
        from cvat_ext.job_roster import get_job_pipeline_step

        raw_stage = getattr(job, "stage", None)
        stage = raw_stage.value if isinstance(raw_stage, Enum) else str(raw_stage or "")
        raw_state = getattr(job, "state", None)
        state = raw_state.value if isinstance(raw_state, Enum) else str(raw_state or "")
        step = get_job_pipeline_step(job)

        if step == "completed" or (stage == "acceptance" and state == "completed"):
            raise PermissionDenied(
                "Completed jobs are locked; defects cannot be edited after final acceptance."
            )

        if not can_qc_act_at_step(role, step):
            raise PermissionDenied(
                f"{role.replace('_', ' ').title()} cannot edit defects while the job is at step '{step or 'unknown'}'."
            )

    if bool(getattr(issue, "resolved", False)):
        raise ValidationError("Reopen the closed issue before editing its defect details.")

    code, owner = _issue_code_and_owner(issue)
    if owner == "pipeline" or (code or "").upper().startswith("FMT-"):
        raise PermissionDenied(
            f"Pipeline data-hold issue ({code}) cannot be edited manually."
        )


@lru_cache(maxsize=1)
def _load_configured_taxonomy(path: str) -> dict[str, TaxonomyCode]:
    return load_taxonomy(path)


def clear_taxonomy_cache() -> None:
    """Clear the cached taxonomy — for use in tests."""
    _load_configured_taxonomy.cache_clear()


_TAXONOMY_CODE_RE = re.compile(r"^(?:E[1-6]|[A-Z]{3}-[A-Z0-9]{2,8})$")


def _job_taxonomy_store_path() -> Path | None:
    explicit = getattr(settings, "ISSUE_GATE_JOB_TAXONOMY_FILE", None)
    if explicit:
        return Path(explicit)
    data_root = getattr(settings, "DATA_ROOT", None)
    if data_root:
        return Path(data_root) / "cvat_ext_job_taxonomy.json"
    return None


def _job_taxonomy_cache_key(job_id: int) -> str:
    return f"cvat_ext:taxonomy:job:{int(job_id)}"


def _normalize_taxonomy_override_entry(
    raw_code: str,
    raw_entry: Mapping[str, Any],
    base_entry: TaxonomyCode | None = None,
) -> TaxonomyCode:
    code = str(raw_code).strip().upper()
    if not _TAXONOMY_CODE_RE.match(code):
        raise ValidationError(
            f"Invalid taxonomy code {raw_code!r}; expected pattern like 'GEO-HDG' or 'EXI-MISS'"
        )
    owner = str(raw_entry.get("owner", base_entry.owner if base_entry else "annotator")).strip().lower()
    if owner not in ("annotator", "pipeline", "escalation"):
        owner = base_entry.owner if base_entry else "annotator"

    sev_raw = str(
        raw_entry.get(
            "severity",
            raw_entry.get("default_severity", base_entry.severity if base_entry else "major"),
        )
    ).strip().lower()
    if sev_raw not in _SEVERITY_RANK:
        raise ValidationError(f"Invalid severity {sev_raw!r} for taxonomy code {code}")

    category = str(
        raw_entry.get("category", base_entry.category if base_entry else code.split("-")[0])
    ).strip().upper()
    name = str(raw_entry.get("name", base_entry.name if base_entry else code.lower())).strip()
    enabled_raw = raw_entry.get("enabled", base_entry.enabled if base_entry else True)
    enabled = bool(enabled_raw) if isinstance(enabled_raw, bool) else str(enabled_raw).lower() not in ("0", "false", "no", "off")
    short_code = str(
        raw_entry.get("short_code", base_entry.short_code if base_entry else "")
    ).strip().upper()[:2]
    target_scope = _infer_target_scope(
        code,
        category,
        str(raw_entry.get("target_scope", base_entry.target_scope if base_entry else "")).strip().lower(),
    )
    return TaxonomyCode(
        owner=owner,
        severity=sev_raw,
        name=name,
        category=category,
        enabled=enabled,
        short_code=short_code,
        target_scope=target_scope,
    )


def get_job_taxonomy_overrides(job_id: int | None) -> dict[str, dict[str, Any]]:
    """Returns per-job taxonomy code overrides persisted by QA/QC for `job_id`."""
    if job_id is None or not isinstance(job_id, int) or job_id <= 0:
        return {}
    try:
        from django.core.cache import cache

        cached = cache.get(_job_taxonomy_cache_key(job_id))
        if isinstance(cached, Mapping):
            return dict(cached)
    except Exception:
        cache = None  # type: ignore[assignment]

    path = _job_taxonomy_store_path()
    out: dict[str, dict[str, Any]] = {}
    if path is not None and path.is_file():
        try:
            store = json.loads(path.read_text(encoding="utf-8"))
            job_entry = store.get(str(int(job_id)))
            if isinstance(job_entry, Mapping):
                out = {str(k): dict(v) for k, v in job_entry.items() if isinstance(v, Mapping)}
        except (OSError, ValueError):
            pass
    if cache is not None:
        try:
            cache.set(_job_taxonomy_cache_key(job_id), out, timeout=30 * 86400)
        except Exception:
            pass
    return out


def save_job_taxonomy_overrides(
    job_id: int,
    updates: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> dict[str, TaxonomyCode]:
    """Saves per-job error taxonomy overrides adjusted by QA/QC and returns the merged job taxonomy."""
    try:
        from django.core.cache import cache
    except Exception:
        cache = None  # type: ignore[assignment]

    base: dict[str, TaxonomyCode] = {}
    if getattr(settings, "ISSUE_GATE_TAXONOMY_PATH", None):
        try:
            base = dict(_load_configured_taxonomy(settings.ISSUE_GATE_TAXONOMY_PATH))
        except Exception:
            base = {}

    if isinstance(updates, Mapping) and bool(updates.get("reset")):
        normalized_overrides: dict[str, dict[str, Any]] = {}
    else:
        existing = get_job_taxonomy_overrides(job_id)
        normalized_overrides = dict(existing)

        items_list: list[tuple[str, Mapping[str, Any]]] = []
        if isinstance(updates, Mapping):
            raw_codes = updates.get("codes")
            if isinstance(raw_codes, list):
                for item in raw_codes:
                    if isinstance(item, Mapping) and "code" in item:
                        items_list.append((str(item["code"]), item))
            elif isinstance(raw_codes, Mapping):
                for k, v in raw_codes.items():
                    if isinstance(v, Mapping):
                        items_list.append((str(k), v))
            else:
                for k, v in updates.items():
                    if isinstance(v, Mapping) and k not in ("codes", "reset"):
                        items_list.append((str(k), v))
        else:
            for item in updates:
                if isinstance(item, Mapping) and "code" in item:
                    items_list.append((str(item["code"]), item))

        for raw_code, raw_entry in items_list:
            code_key = str(raw_code).strip().upper()
            base_entry = base.get(code_key)
            tc = _normalize_taxonomy_override_entry(code_key, raw_entry, base_entry=base_entry)
            normalized_overrides[code_key] = {
                "owner": tc.owner,
                "severity": tc.severity,
                "name": tc.name,
                "category": tc.category,
                "enabled": tc.enabled,
                "short_code": tc.short_code,
                "target_scope": tc.target_scope,
            }

    if cache is not None:
        try:
            cache.set(_job_taxonomy_cache_key(job_id), normalized_overrides, timeout=30 * 86400)
        except Exception:
            pass

    path = _job_taxonomy_store_path()
    if path is not None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            lock_path = path.with_suffix(".json.lock")
            tmp_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            with open(lock_path, "a", encoding="utf-8") as lock_fh:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
                try:
                    store: dict[str, Any] = {}
                    if path.is_file():
                        try:
                            loaded = json.loads(path.read_text(encoding="utf-8"))
                            if isinstance(loaded, dict):
                                store = loaded
                        except ValueError:
                            store = {}
                    if normalized_overrides:
                        store[str(int(job_id))] = normalized_overrides
                    else:
                        store.pop(str(int(job_id)), None)
                    tmp_path.write_text(json.dumps(store, indent=2, sort_keys=True), encoding="utf-8")
                    os.replace(tmp_path, path)
                finally:
                    tmp_path.unlink(missing_ok=True)
                    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass

    return get_configured_taxonomy(job_id=job_id, include_disabled=True) or {}


def get_configured_taxonomy(
    job_id: int | None = None,
    *,
    include_disabled: bool = False,
) -> dict[str, TaxonomyCode] | None:
    """The taxonomy used by the gate (with per-job QA/QC overrides when `job_id` is given),
    or None if the gate is off or has no taxonomy configured."""

    if not settings.ISSUE_GATE_ENABLED:
        return None

    base: dict[str, TaxonomyCode] = {}
    if settings.ISSUE_GATE_TAXONOMY_PATH:
        base = dict(_load_configured_taxonomy(settings.ISSUE_GATE_TAXONOMY_PATH))

    overrides = get_job_taxonomy_overrides(job_id) if job_id is not None else {}
    if not base and not overrides:
        return None

    merged: dict[str, TaxonomyCode] = {**SIMPLIFIED_PRIMARY_CODES, **base}
    for code_key, ov in overrides.items():
        if not isinstance(ov, Mapping):
            continue
        try:
            merged[code_key] = _normalize_taxonomy_override_entry(
                code_key, ov, base_entry=merged.get(code_key)
            )
        except ValidationError:
            continue

    if not include_disabled:
        return {code: entry for code, entry in merged.items() if entry.enabled}
    return merged


def _comment_id(comment: Any) -> int:
    return comment.id


def _find_blocking_issues_of_job(job: Any) -> list[BlockingIssue]:
    if not settings.ISSUE_GATE_ENABLED:
        return []

    job_id = getattr(job, "id", None)
    taxonomy = get_configured_taxonomy(job_id=job_id if isinstance(job_id, int) else None)
    untyped_policy = getattr(settings, "ISSUE_GATE_UNTYPED_POLICY", "block")

    issues: list[OpenIssue] = []
    db_issues: Iterable[Any] = job.issues.filter(resolved=False).prefetch_related("comments")
    for db_issue in db_issues:
        comments = _all_issue_comments(db_issue)
        first_comment = min(comments, key=_comment_id, default=None)
        issues.append(
            OpenIssue(
                id=db_issue.id,
                frame=db_issue.frame,
                message=first_comment.message if first_comment else "",
                addressed=is_issue_addressed(comments),
                has_ruling=has_active_ruling(comments),
                unclear=is_issue_unclear(comments),
            )
        )

    return find_blocking_issues(issues, taxonomy, untyped_policy=untyped_policy)


def build_blocking_gate_payload(
    *,
    job: Any,
    gate: str,
    blocking: list[BlockingIssue],
    human_message: str,
) -> dict[str, Any]:
    job_id = getattr(job, "id", None)
    segment = getattr(job, "segment", None)
    task_id = getattr(segment, "task_id", None)
    return {
        "non_field_errors": [human_message],
        "issue_gate": {
            "gate": gate,
            "job_id": job_id,
            "task_id": task_id,
            "total_blocking": len(blocking),
            "blocking_issues": [
                {
                    "id": b.issue.id,
                    "frame": b.issue.frame,
                    "code": b.code or "UNTYPED",
                    "severity": (
                        m.group("severity")
                        if (m := ISSUE_PREFIX.match(b.issue.message.strip()))
                        else "major"
                    ),
                    "status": "addressed" if b.issue.addressed else "open",
                    "reason": b.reason.value,
                }
                for b in blocking[:100]
            ],
        },
    }


def check_job_can_be_accepted(
    job: Any,
    request: Any = None,
    *,
    final_acceptance: bool = False,
) -> None:
    """Raises a validation error if open or unaddressed issues block stage advancement.

    Addressed issues still block acceptance until QC verifies and resolves them.
    """

    if settings.ISSUE_GATE_ENABLED and request is not None:
        role = resolve_user_qc_role(request, job)
        if role not in ("l1_qc", "l2_qc", "dept_head"):
            raise PermissionDenied("Only QC reviewers and leads may approve jobs")
        if final_acceptance and role not in ("dept_head", "l2_qc"):
            raise PermissionDenied(
                "Only Senior QC (QC L2 or Dept Head) may finalize job acceptance"
            )
        check_four_eyes_actor_conflict(
            request, job, action="accept_job", final_acceptance=final_acceptance
        )

    if blocking := _find_blocking_issues_of_job(job):
        msg = describe_blocking_issues(blocking)
        if getattr(job, "id", None) is not None:
            raise ValidationError(
                build_blocking_gate_payload(
                    job=job, gate="acceptance", blocking=blocking, human_message=msg
                )
            )
        raise ValidationError(msg)

    if settings.ISSUE_GATE_ENABLED:
        seg = getattr(job, "segment", None)
        task = getattr(seg, "task", None) if seg is not None else None
        dim = str(getattr(task, "dimension", "") or "").strip().lower()
        if dim == "3d":
            from cvat_ext.job_roster import get_job_pipeline_step

            step_now = get_job_pipeline_step(job)
            if (not final_acceptance and step_now in ("l1_qc", "l2_qc")) or (
                final_acceptance and step_now == "dept_head"
            ):
                check_qc_sampling_gate(job, request=request)


def check_user_can_mutate_annotations(
    request: Any,
    job: Any,
    *,
    _role: Any = _ROLE_UNSET,
) -> None:
    """Enforces 5-tier pipeline role boundaries on `PUT/PATCH/POST/DELETE /api/jobs/:id/annotations`:
    - Completed jobs are strictly read-only for every role.
    - Annotators may only modify annotations when assigned (`assignee_id == user.id`) at `annotator` (`annotation` stage).
    - Review roles (`l1_qc`, `l2_qc`, `dept_head`) may modify annotations directly ONLY while the job is at their
      own active review step (`l1_qc` at `pre_qc`/`l1_qc`; `l2_qc` at `l2_qc`; `dept_head` at `dept_head`).
    - Out-of-turn roles and unassigned users (`role is None`) are denied access.
    """

    if not settings.ISSUE_GATE_ENABLED or request is None or job is None:
        return

    raw_role = resolve_user_qc_role(request, job) if _role is _ROLE_UNSET else _role
    role = raw_role if isinstance(raw_role, str) and raw_role in VALID_QC_ROLES else None
    if role is None:
        raise PermissionDenied("Access denied: user has no assigned QC pipeline role on this job")

    from cvat_ext.job_roster import get_job_pipeline_step

    raw_stage = getattr(job, "stage", None)
    stage = raw_stage.value if isinstance(raw_stage, Enum) else str(raw_stage or "")
    raw_state = getattr(job, "state", None)
    state = raw_state.value if isinstance(raw_state, Enum) else str(raw_state or "")
    step = get_job_pipeline_step(job)

    if step == "completed" or (stage == "acceptance" and state == "completed"):
        raise PermissionDenied(
            "Completed jobs are locked; annotations are strictly read-only after final acceptance."
        )

    if role == "annotator":
        if step != "annotator" or stage != "annotation":
            raise PermissionDenied(
                "Annotators can only modify annotations while the job is at the annotator step."
            )
        user_id = getattr(getattr(request, "user", None), "id", None)
        assignee_id = getattr(job, "assignee_id", None)
        if assignee_id is None or user_id is None or assignee_id != user_id:
            raise PermissionDenied(
                "Only the assigned annotator can modify annotations while the job is at the annotator step."
            )
        return

    if not can_qc_mutate_at_step(role, step):
        raise PermissionDenied(
            f"{role.replace('_', ' ').title()} cannot modify annotations while the job is at step '{step or 'unknown'}'."
        )


def _scope_user_is_senior_qc(
    request: Any,
    obj: Any,
    *,
    task_ids: list[int],
    job_ids: list[int],
) -> bool:
    user = getattr(request, "user", None)
    uid = getattr(user, "id", None)
    if uid is None:
        return False
    if bool(getattr(user, "is_superuser", False)):
        return True

    privilege: str | None = None
    org_role: str | None = None
    try:
        from cvat.apps.iam import permissions as iam_permissions

        iam_ctx = iam_permissions.get_iam_context(request, obj)
        privilege = iam_ctx.get("group_name")
        org_role = iam_ctx.get("org_role")
    except Exception:
        privilege = None
        org_role = None

    if privilege == "admin" or org_role in ("owner", "maintainer"):
        return True

    project = getattr(obj, "project", None)
    if project is None and getattr(obj, "_export_kind", "") == "project":
        project = obj
    elif hasattr(obj, "tasks") and not hasattr(obj, "segment"):
        project = obj

    if project is not None and uid in (
        getattr(project, "owner_id", None),
        getattr(project, "assignee_id", None),
    ):
        return True

    if (
        hasattr(obj, "owner_id")
        and not hasattr(obj, "tasks")
        and uid == getattr(obj, "owner_id", None)
        and org_role != "supervisor"
    ):
        return True

    from cvat_ext.job_roster import is_user_rostered_senior_qc

    return is_user_rostered_senior_qc(uid, task_ids=task_ids, job_ids=job_ids)


def check_resource_can_be_exported(request: Any, obj: Any) -> None:
    """Enforces Senior QC (`l2_qc` / `dept_head`) export authorization and requires all
    production annotation jobs in scope to be finalized (`acceptance` + `completed`) with
    zero open blocking issues before dataset or backup export."""

    if not settings.ISSUE_GATE_ENABLED or request is None or obj is None:
        return

    from cvat.apps.engine import models

    is_job = isinstance(obj, models.Job) or (
        hasattr(obj, "stage") and hasattr(obj, "state") and hasattr(obj, "segment")
    )
    if is_job:
        if not user_is_senior_qc(request, obj):
            raise PermissionDenied(
                "Only Senior QC (QC L2 or Dept Head) may export datasets or backups"
            )
        job_type = str(
            getattr(getattr(obj, "type", None), "value", getattr(obj, "type", "annotation"))
            or "annotation"
        )
        if job_type != "ground_truth":
            stage = str(getattr(getattr(obj, "stage", None), "value", getattr(obj, "stage", "")))
            state = str(getattr(getattr(obj, "state", None), "value", getattr(obj, "state", "")))
            if stage != "acceptance" or state != "completed":
                raise ValidationError(
                    f"Job #{getattr(obj, 'id', '?')} cannot be exported before Department Head "
                    f"final acceptance (current: stage={stage}, state={state})"
                )
            if hasattr(obj, "issues"):
                if blocking := _find_blocking_issues_of_job(obj):
                    raise ValidationError(describe_blocking_issues(blocking, action="exported"))
        return

    is_task = isinstance(obj, models.Task) or getattr(obj, "_export_kind", "") == "task"
    is_project = isinstance(obj, models.Project) or getattr(obj, "_export_kind", "") == "project"
    if not (is_task or is_project):
        return

    mock_jobs = getattr(obj, "_jobs", None)
    if isinstance(mock_jobs, list):
        jobs = mock_jobs
    elif is_task and getattr(obj, "id", None) is not None:
        jobs = list(
            models.Job.objects.select_related("segment")
            .prefetch_related("issues__comments")
            .filter(segment__task_id=int(obj.id))
        )
    elif is_project and getattr(obj, "id", None) is not None:
        jobs = list(
            models.Job.objects.select_related("segment")
            .prefetch_related("issues__comments")
            .filter(segment__task__project_id=int(obj.id))
        )
    else:
        jobs = []

    task_ids: list[int] = []
    if is_task and isinstance(getattr(obj, "id", None), int):
        task_ids.append(int(obj.id))
    else:
        for j in jobs:
            seg = getattr(j, "segment", None)
            tid = getattr(seg, "task_id", None)
            if isinstance(tid, int) and tid not in task_ids:
                task_ids.append(tid)
    job_ids = [int(j.id) for j in jobs if isinstance(getattr(j, "id", None), int)]

    if not _scope_user_is_senior_qc(request, obj, task_ids=task_ids, job_ids=job_ids):
        raise PermissionDenied(
            "Only Senior QC (QC L2 or Dept Head) may export datasets or backups"
        )

    ann_jobs = [
        j
        for j in jobs
        if str(getattr(getattr(j, "type", None), "value", getattr(j, "type", "annotation")) or "annotation")
        == "annotation"
    ]
    unaccepted = [
        int(j.id)
        for j in ann_jobs
        if (
            str(getattr(getattr(j, "stage", None), "value", getattr(j, "stage", ""))) != "acceptance"
            or str(getattr(getattr(j, "state", None), "value", getattr(j, "state", ""))) != "completed"
        )
        and isinstance(getattr(j, "id", None), int)
    ]
    if unaccepted:
        raise ValidationError(
            f"Export blocked: {len(unaccepted)} annotation job(s) have not completed Department Head "
            f"final acceptance (job IDs: {unaccepted[:20]})"
        )

    for j in ann_jobs:
        if hasattr(j, "issues"):
            if blocking := _find_blocking_issues_of_job(j):
                raise ValidationError(
                    f"Export blocked on Job #{getattr(j, 'id', '?')}: "
                    + describe_blocking_issues(blocking, action="exported")
                )


def is_job_submission(*, old_stage: str, old_state: str, new_stage: str, new_state: str) -> bool:
    """Whether a change hands the job from the annotator to the reviewer: completing the
    annotation stage."""

    from cvat.apps.engine.models import StageChoice, StateChoice

    return (
        new_stage == StageChoice.ANNOTATION
        and old_stage == StageChoice.ANNOTATION
        and new_state == StateChoice.COMPLETED
        and old_state != StateChoice.COMPLETED
    )


def find_open_unknown_unclear_issues(job: Any) -> list[dict[str, Any]]:
    """Returns open Unknown / Unclear escalations (`CLS-UNK`, `CLS-UNCL`, or `[UNCLEAR]` without an
    active ruling) that trigger a submission warning while still permitting Annotator -> L1 QC."""

    if job is None or not hasattr(job, "issues") or not hasattr(job.issues, "filter"):
        return []
    job_id = getattr(job, "id", None)
    taxonomy = get_configured_taxonomy(job_id=job_id if isinstance(job_id, int) else None)
    warnings: list[dict[str, Any]] = []
    for db_issue in job.issues.filter(resolved=False).prefetch_related("comments"):
        comments = _all_issue_comments(db_issue)
        if has_active_ruling(comments):
            continue
        first_comment = min(comments, key=_comment_id, default=None)
        first_msg = (first_comment.message if first_comment else "").strip()
        prefix = ISSUE_PREFIX.match(first_msg)
        code = (prefix.group("code") if prefix else "").strip().upper()
        sub_code = (parse_params_tag(first_msg).get("sub_code") or "").strip().upper()
        eff_code = sub_code or code
        is_esc_owner = bool(
            taxonomy is not None
            and (
                (code in taxonomy and taxonomy[code].owner == "escalation")
                or (sub_code in taxonomy and taxonomy[sub_code].owner == "escalation")
            )
        )
        unclear_flag = is_issue_unclear(comments)
        if eff_code in ("CLS-UNK", "CLS-UNCL") or code in ("CLS-UNK", "CLS-UNCL") or is_esc_owner or unclear_flag:
            warnings.append(
                {
                    "id": db_issue.id,
                    "frame": db_issue.frame,
                    "code": eff_code or "UNCLEAR",
                }
            )
    return warnings


def check_user_can_submit_job(request: Any, job: Any) -> None:
    """An annotator cannot return the job to the reviewer while unaddressed blocking issues exist.

    Annotator-owned blocking issues marked ``[ADDRESSED]`` pass submission for QC verification;
    open Unknown / Unclear object escalations (``CLS-UNK``, ``CLS-UNCL``, or ``[UNCLEAR]`` without
    an active ruling) pass submission with a warning for L1 QC adjudication; pipeline ``HOLD``
    issues still block because annotators cannot fix pipeline errors.
    """

    if not settings.ISSUE_GATE_ENABLED or request is None:
        return
    if _is_qc(request, job, issue_owner_id=None):
        return

    taxonomy = get_configured_taxonomy(job_id=getattr(job, "id", None))
    blocking = [
        b
        for b in _find_blocking_issues_of_job(job)
        if not (b.issue.addressed and b.reason != BlockReason.HOLD)
        and not (
            not b.issue.has_ruling
            and (
                getattr(b, "code", "") in ("CLS-UNK", "CLS-UNCL")
                or "[CLS-UNK]" in str(getattr(b.issue, "message", "") or "")
                or "[CLS-UNCL]" in str(getattr(b.issue, "message", "") or "")
                or (b.issue.unclear and b.reason != BlockReason.HOLD)
                or (
                    taxonomy is not None
                    and getattr(b, "code", None) in taxonomy
                    and taxonomy[b.code].owner == "escalation"
                )
            )
        )
    ]
    if blocking:
        msg = (
            describe_blocking_issues(blocking, action="returned to the reviewer")
            + ". Mark fixed issues as Fixed Full Track, submit a Dispute, or Ask QC to resolve them first"
        )
        if getattr(job, "id", None) is not None:
            raise ValidationError(
                build_blocking_gate_payload(
                    job=job, gate="submission", blocking=blocking, human_message=msg
                )
            )
        raise ValidationError(msg)

    seg = getattr(job, "segment", None)
    task = getattr(seg, "task", None) if seg is not None else None
    dim = str(getattr(task, "dimension", "") or "").strip().lower()
    if dim == "3d":
        from cvat_ext.job_roster import get_job_pipeline_step

        if get_job_pipeline_step(job) == "annotator":
            sampling = compute_qc_sampling_status(job, request=request, qc_tier="annotator")
            incomplete_tracks = [
                tc for tc in (sampling.get("faulty_track_checks") or []) if isinstance(tc, dict) and not tc.get("complete")
            ]
            if incomplete_tracks:
                first = incomplete_tracks[0]
                tid = first.get("track_id")
                checked = int(first.get("checked_frames", 0) or 0)
                total = int(first.get("total_frames", 0) or 0)
                missing = list(first.get("missing_frames") or [])
                sample_missing = ", ".join(str(f) for f in missing[:5])
                suffix = "..." if len(missing) > 5 else ""
                raise ValidationError(
                    {
                        "non_field_errors": [
                            f"Faulty track #{tid} has only {checked}/{total} frames checked "
                            f"(unchecked frames: {sample_missing}{suffix}). Inspect every frame of a faulty track before submitting to L1 QC."
                        ],
                        "qc_sampling": sampling,
                    }
                )
            if (
                sampling.get("policy") == "block"
                and int(sampling.get("total_cuboids", 0) or 0) > 0
                and not bool(sampling.get("annotator_threshold_met", True))
            ):
                insp_c = int(sampling.get("inspected_cuboids", 0) or 0)
                req_c = int(sampling.get("annotator_required_cuboids", 0) or 0)
                tot_c = int(sampling.get("total_cuboids", 0) or 0)
                target_pct = round(float(sampling.get("annotator_cuboid_rate", 1.0)) * 100.0, 1)
                raise ValidationError(
                    {
                        "non_field_errors": [
                            f"Annotator cuboid check threshold not met: {insp_c}/{tot_c} cuboids checked "
                            f"({req_c} required at {target_pct:g}% target). Check remaining cuboids before submitting to L1 QC."
                        ],
                        "qc_sampling": sampling,
                    }
                )


def check_track_frames_inspected_for_issue(job: Any, issue: Any, request: Any = None) -> None:
    """Require annotators to inspect/edit every visible frame of a faulty multi-frame track."""
    if job is None or issue is None:
        return
    try:
        bound_tid = int(getattr(issue, "track_id", None) or 0)
    except (TypeError, ValueError):
        bound_tid = 0
    if bound_tid <= 0:
        return
    seg = getattr(job, "segment", None)
    task = getattr(seg, "task", None) if seg is not None else None
    dim = str(getattr(task, "dimension", "") or "").strip().lower()
    if dim != "3d":
        return
    sampling = compute_qc_sampling_status(job, request=request, qc_tier="annotator")
    for tc in sampling.get("faulty_track_checks") or []:
        if not isinstance(tc, dict):
            continue
        if tc.get("track_id") == bound_tid and not tc.get("complete"):
            checked = int(tc.get("checked_frames", 0) or 0)
            total = int(tc.get("total_frames", 0) or 0)
            missing = list(tc.get("missing_frames") or [])
            sample_missing = ", ".join(str(f) for f in missing[:5])
            suffix = "..." if len(missing) > 5 else ""
            raise ValidationError(
                {
                    "non_field_errors": [
                        f"Track #{bound_tid} has only {checked}/{total} frames checked "
                        f"(unchecked frames: {sample_missing}{suffix}). Check every frame in the track before marking fixed."
                    ],
                    "faulty_track": tc,
                }
            )


def _decode_safe_id_slot(value: float, slot_name: str) -> int | None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
        or not float(value).is_integer()
    ):
        raise ValidationError(
            f"3D issue position {slot_name} must be a non-negative integer, got {value!r}"
        )
    encoded = int(value)
    if encoded > MAX_SAFE_INT:
        raise ValidationError(
            f"3D issue position {slot_name} exceeds IEEE-754 safe integer limit ({MAX_SAFE_INT})"
        )
    return encoded - 1 if encoded > 0 else None


def validate_2d_issue_position(
    position: Sequence[Any],
    job: Any = None,
) -> list[float]:
    """Validates 2D issue positions: non-empty even-length finite numeric coordinates (no booleans)."""
    del job
    if isinstance(position, (str, bytes)) or not isinstance(position, Sequence):
        raise ValidationError("2D issue position must be a list of finite floats")
    clean: list[float] = []
    for val in position:
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ValidationError("2D issue position coordinates must be numeric floats")
        fv = float(val)
        if not math.isfinite(fv):
            raise ValidationError("2D issue position coordinates must be finite numbers")
        clean.append(fv)
    if len(clean) < 2 or len(clean) % 2 != 0:
        raise ValidationError(
            f"2D issue position must contain an even count of >= 2 coordinates (got {len(clean)})"
        )
    return clean


def validate_3d_issue_position(
    position: list[float],
    job: Any,
    *,
    check_object_exists: bool = True,
) -> tuple[int | None, int | None]:
    """Validates 3D issue positions (`[x,y,z]` point pin, 9-DoF pose, or 16-float bound cuboid)
    against booleans, NaN/Inf, reserved padding corruption, and dangling IDs.
    """

    from cvat.apps.engine import models

    task = getattr(getattr(job, "segment", None), "task", None)
    if getattr(task, "dimension", None) != models.DimensionType.DIM_3D:
        return (None, None)

    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in position):
        raise ValidationError("3D issue position coordinates must be numeric floats")
    if position and not all(math.isfinite(float(v)) for v in position):
        raise ValidationError("3D issue position coordinates must be finite numbers")

    if len(position) not in (3, 9, 16):
        raise ValidationError(
            f"3D issue position must have 3, 9, or 16 finite floats (got {len(position)})"
        )

    if len(position) != 16:
        return (None, None)

    if any(position[i] != 0 for i in range(PADDING_START, 16)):
        raise ValidationError("3D issue position slots 12..15 are reserved padding and must be 0")

    track_id = _decode_safe_id_slot(position[TRACK_ID_SLOT], "slot 10 (track_id + 1)")
    shape_id = _decode_safe_id_slot(position[SHAPE_ID_SLOT], "slot 11 (shape_id + 1)")

    if track_id is not None and shape_id is not None:
        raise ValidationError("3D issue position cannot bind both a track_id and a shape_id")

    if check_object_exists and getattr(job, "id", None) is not None:
        if track_id is not None and not models.LabeledTrack.objects.filter(
            id=track_id, job_id=job.id
        ).exists():
            raise ValidationError(f"Track {track_id} does not exist in job {job.id}")
        if shape_id is not None and not models.LabeledShape.objects.filter(
            id=shape_id, job_id=job.id
        ).exists():
            raise ValidationError(f"Shape {shape_id} does not exist in job {job.id}")

    return (track_id, shape_id)


def extract_3d_issue_binding(position: Iterable[float] | None) -> tuple[int | None, int | None]:
    """Safely extracts `(track_id, shape_id)` from a stored 16-float position without raising."""
    return decode_3d_binding(list(position) if position is not None else None)


def wilson_score_interval(
    successes: int, total: int, z: float = 1.959963984540054
) -> tuple[float, float]:
    """95% Wilson score interval `(lower, upper)` for binomial proportion `successes / total`."""
    low, high = wilson_interval(successes, total, z=z)
    return (round(low, 6), round(high, 6))


def compute_defect_analytics(
    *,
    job_ids: list[int],
    scope: dict[str, int | None],
    taxonomy: Mapping[str, TaxonomyCode] | None = None,
) -> dict[str, Any]:
    """Computes scoped 3D defect rates (per-track, per-cuboid-frame, EXI-MISS) and Wilson FP bounds."""

    from django.core.cache import cache
    from django.db.models import Count, Max

    from cvat.apps.engine import models

    if not job_ids:
        return {
            "scope": scope,
            "total_jobs": 0,
            "total_frames": 0,
            "total_tracks": 0,
            "total_cuboid_frames": 0,
            "total_issues": 0,
            "detached_track_issues": 0,
            "rates": {
                "track_defect_rate": 0.0,
                "defective_tracks": 0,
                "cuboid_frame_defect_rate": 0.0,
                "defective_cuboid_frames": 0,
                "missing_object_density": 0.0,
                "missing_objects": 0,
            },
            "by_code": [],
        }

    issue_qs = models.Issue.objects.filter(job_id__in=job_ids)
    issue_agg = issue_qs.aggregate(total=Count("id"), latest=Max("updated_date"))
    total_issues: int = issue_agg["total"] or 0
    if total_issues > MAX_ANALYTICS_ISSUES:
        raise ValidationError(
            f"Scope contains {total_issues} issues (limit {MAX_ANALYTICS_ISSUES}); "
            "narrow the query by task_id or job_id"
        )

    comment_agg = models.Comment.objects.filter(issue__job_id__in=job_ids).aggregate(
        total=Count("id"), latest=Max("updated_date")
    )
    raw_stamp = (
        f"{sorted(job_ids)}|{total_issues}|{issue_agg['latest']}|"
        f"{comment_agg['total']}|{comment_agg['latest']}"
    )
    stamp_hash = hashlib.sha256(raw_stamp.encode("utf-8")).hexdigest()[:16]
    cache_key = (
        f"defect_analytics:{scope.get('project_id')}:{scope.get('task_id')}:"
        f"{scope.get('job_id')}:{stamp_hash}"
    )
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    # Denominators: total frames, tracks, and interpolated active cuboid-frames
    jobs = list(
        models.Job.objects.filter(id__in=job_ids).select_related("segment__task__data")
    )
    job_bounds_step: dict[int, tuple[int, int, int]] = {}
    total_frames = 0
    for job in jobs:
        seg = job.segment
        data = getattr(seg.task, "data", None)
        step = max(1, int(data.get_frame_step() or 1) if data and hasattr(data, "get_frame_step") else 1)
        seg_fc = getattr(seg, "frame_count", None)
        start_f = getattr(seg, "start_frame", 0)
        stop_f = getattr(seg, "stop_frame", 0)
        if (
            step == 1
            and isinstance(seg_fc, int)
            and seg_fc > 1
            and isinstance(start_f, int)
            and isinstance(stop_f, int)
            and (stop_f - start_f + 1) > seg_fc
        ):
            inferred_step = (stop_f - start_f) // (seg_fc - 1)
            if inferred_step > 1:
                step = inferred_step
        if isinstance(seg_fc, int) and seg_fc > 0:
            job_frame_count = seg_fc
        elif isinstance(start_f, int) and isinstance(stop_f, int) and stop_f >= start_f:
            job_frame_count = (stop_f - start_f) // step + 1
        else:
            job_frame_count = 0
        total_frames += job_frame_count
        job_bounds_step[job.id] = (
            int(start_f) if isinstance(start_f, int) else 0,
            int(stop_f) if isinstance(stop_f, int) else max(0, job_frame_count - 1),
            step,
        )

    existing_track_ids = set(
        models.LabeledTrack.objects.filter(job_id__in=job_ids).values_list("id", flat=True)
    )
    total_tracks = len(existing_track_ids)
    total_shapes = models.LabeledShape.objects.filter(job_id__in=job_ids).count()

    active_track_frames = 0
    track_frame_counts: dict[int, int] = {}
    current_tid: int | None = None
    prev_frame = 0
    prev_outside = True
    prev_job_id = 0
    for tid, jid, frame, outside in (
        models.TrackedShape.objects.filter(track__job_id__in=job_ids)
        .values_list("track_id", "track__job_id", "frame", "outside")
        .order_by("track_id", "frame")
    ):
        if tid != current_tid:
            if current_tid is not None and not prev_outside and prev_job_id in job_bounds_step:
                start_f, stop_f, step = job_bounds_step[prev_job_id]
                eff_start = max(prev_frame, start_f)
                if eff_start <= stop_f:
                    span_cnt = (stop_f - eff_start) // step + 1
                    active_track_frames += span_cnt
                    track_frame_counts[current_tid] = track_frame_counts.get(current_tid, 0) + span_cnt
            current_tid = tid
        else:
            if not prev_outside and prev_job_id in job_bounds_step:
                start_f, stop_f, step = job_bounds_step[prev_job_id]
                eff_start = max(prev_frame, start_f)
                eff_end = min(frame, stop_f + step)
                if eff_end > eff_start:
                    span_cnt = (eff_end - eff_start) // step
                    active_track_frames += span_cnt
                    track_frame_counts[current_tid] = track_frame_counts.get(current_tid, 0) + span_cnt
        prev_frame = frame
        prev_outside = outside
        prev_job_id = jid
    if current_tid is not None and not prev_outside and prev_job_id in job_bounds_step:
        start_f, stop_f, step = job_bounds_step[prev_job_id]
        eff_start = max(prev_frame, start_f)
        if eff_start <= stop_f:
            span_cnt = (stop_f - eff_start) // step + 1
            active_track_frames += span_cnt
            track_frame_counts[current_tid] = track_frame_counts.get(current_tid, 0) + span_cnt

    total_cuboid_frames = total_shapes + active_track_frames

    code_counts: dict[str, dict[str, int]] = {}
    defective_track_keys: set[tuple[str, int, int]] = set()
    defective_shape_ids: set[int] = set()
    unbound_defective_cuboid_frames = 0
    missing_objects = 0
    detached_track_issues = 0

    for db_issue in issue_qs.prefetch_related("comments"):
        comments = list(db_issue.comments.all())
        status = get_issue_resolution_status(resolved=db_issue.resolved, comments=comments)
        first_comment = min(comments, key=_comment_id, default=None)
        first_msg = (first_comment.message if first_comment else "").strip()
        prefix = ISSUE_PREFIX.match(first_msg)
        code = prefix.group("code") if prefix else "UNTYPED"
        severity = prefix.group("severity") if prefix else "major"

        bucket = code_counts.setdefault(
            code,
            {
                "total": 0,
                "open": 0,
                "addressed": 0,
                "unclear": 0,
                "resolved": 0,
                "not_an_issue": 0,
            },
        )
        bucket["total"] += 1
        status_key = "not_an_issue" if status in ("not-an-issue", "prelabel-fp") else status
        bucket[status_key] = bucket.get(status_key, 0) + 1

        track_id, shape_id = extract_3d_issue_binding(db_issue.position)
        if track_id is not None and track_id not in existing_track_ids:
            detached_track_issues += 1

        if status in ("not-an-issue", "prelabel-fp"):
            continue

        code_owner = taxonomy[code].owner if (taxonomy and code in taxonomy) else "annotator"
        sub_code = (parse_params_tag(first_msg).get("sub_code") or "").strip().upper()
        if (
            code in ("CLS-UNK", "CLS-UNCL")
            or sub_code in ("CLS-UNK", "CLS-UNCL")
            or code_owner in ("pipeline", "escalation")
        ):
            continue

        category = taxonomy[code].category if (taxonomy and code in taxonomy) else code.split("-")[0]
        if code == "EXI-MISS" or (code == "E1" and track_id is None and shape_id is None):
            missing_objects += 1
        elif track_id is not None:
            # 1 defect on 1 frame marks the entire 3D track across all its active frames as defective
            defective_track_keys.add(("track", db_issue.job_id, track_id))
        elif (
            category in ("TRK", "E6")
            or code in ("CLS-LABEL", "E2", "E6")
            or (code == "GEO-HDG" and severity == "critical")
        ):
            defective_track_keys.add(("issue", db_issue.job_id, db_issue.id))
        elif category in ("GEO", "CLS", "EXI", "E1", "E3", "E4", "E5"):
            if shape_id is not None:
                defective_shape_ids.add(shape_id)
            else:
                unbound_defective_cuboid_frames += 1

    defective_track_frames = sum(
        track_frame_counts.get(tid, 0)
        for kind, _, tid in defective_track_keys
        if kind == "track" and tid in existing_track_ids
    )
    defective_cuboid_frames = (
        len(defective_shape_ids)
        + unbound_defective_cuboid_frames
        + defective_track_frames
    )
    if total_cuboid_frames > 0 and defective_cuboid_frames > total_cuboid_frames:
        defective_cuboid_frames = total_cuboid_frames

    by_code: list[dict[str, Any]] = []
    for code, counts in sorted(code_counts.items()):
        fp_count = counts["not_an_issue"]
        tot = counts["total"]
        lo, hi = wilson_score_interval(fp_count, tot)
        by_code.append(
            {
                "code": code,
                **counts,
                "false_positive_rate": round(fp_count / tot, 6) if tot else 0.0,
                "false_positive_wilson_95": [lo, hi],
            }
        )

    # Denominator for track rate includes detached deleted tracks so redrawing never >100% or 0-divides
    detached_defective_tracks = sum(
        1 for kind, _, tid in defective_track_keys if kind == "track" and tid not in existing_track_ids
    )
    effective_total_tracks = total_tracks + detached_defective_tracks

    result: dict[str, Any] = {
        "scope": scope,
        "total_jobs": len(jobs),
        "total_frames": total_frames,
        "total_tracks": total_tracks,
        "total_cuboid_frames": total_cuboid_frames,
        "total_issues": total_issues,
        "detached_track_issues": detached_track_issues,
        "rates": {
            "track_defect_rate": (
                round(len(defective_track_keys) / effective_total_tracks, 6)
                if effective_total_tracks > 0
                else 0.0
            ),
            "defective_tracks": len(defective_track_keys),
            "cuboid_frame_defect_rate": (
                round(defective_cuboid_frames / total_cuboid_frames, 6)
                if total_cuboid_frames > 0
                else 0.0
            ),
            "defective_cuboid_frames": defective_cuboid_frames,
            "missing_object_density": (
                round(missing_objects / total_frames, 6) if total_frames > 0 else 0.0
            ),
            "missing_objects": missing_objects,
        },
        "by_code": by_code,
    }
    cache.set(cache_key, result, timeout=300)
    return result


def summarize_issue_metadata(db_issue: Any, comments: list[Any] | None = None) -> dict[str, Any]:
    """Computes first-class issue metadata (`resolution_status`, `defect_code`, `severity`, `params`,
    3D bindings, and sidecar `IssueCategoryMeta` fields) with zero upstream CVAT schema changes."""

    if comments is None:
        comments_rel = getattr(db_issue, "comments", None)
        comments = list(comments_rel.all()) if comments_rel is not None else []
    status = get_issue_resolution_status(resolved=bool(getattr(db_issue, "resolved", False)), comments=comments)
    first_comment = min(comments, key=_comment_id, default=None)
    first_msg = (first_comment.message if first_comment else "").strip()
    prefix = ISSUE_PREFIX.match(first_msg)
    defect_code = prefix.group("code") if prefix else None
    severity = prefix.group("severity") if prefix else None
    track_id, shape_id = extract_3d_issue_binding(getattr(db_issue, "position", None))
    span = parse_frames_tag(first_msg)
    is_resolved = bool(getattr(db_issue, "resolved", False))
    qc_fixed = any(
        (getattr(c, "message", "") or "").lstrip().startswith(QC_FIXED_MARKER)
        for c in comments
    )
    is_disputed = (not is_resolved) and is_issue_disputed_comments(comments)
    cat_info = get_issue_category_info(db_issue, first_message=first_msg)
    return {
        "resolution_status": status,
        "resolution_basis": extract_resolution_basis(comments) if is_resolved else None,
        "qc_fixed": qc_fixed,
        "disputed": is_disputed,
        "defect_code": defect_code,
        "primary_category": map_code_to_primary_category(defect_code),
        "severity": severity,
        "bound_track_id": track_id,
        "bound_shape_id": shape_id,
        "params": parse_params_tag(first_msg),
        "frames_span": [span[0], span[1]] if span else None,
        "issue_category": cat_info["category"],
        "issue_source": cat_info["source"],
        "is_dismissed_fp": cat_info["is_dismissed_fp"],
        "dismissed_by": cat_info["dismissed_by"],
        "dismiss_reason": cat_info["dismiss_reason"],
        "dismissed_at": cat_info["dismissed_at"],
    }


def validate_3d_issue_track_rebind(
    old_position: list[float],
    new_position: list[float],
    job: Any,
) -> int:
    """Validates a 3D track or single-shape rebind on `PATCH /api/issues/:id` after Split, Merge, or Redraw.

    Only slot 10 (`track_id + 1`) or slot 11 (`shape_id + 1`) may change; pose slots stay within float32 tolerance.
    """

    if len(old_position) != 16 or len(new_position) != 16:
        raise ValidationError("Issue position can only be rebound for 16-float 3D positions")
    if not all(math.isfinite(float(v)) for v in new_position):
        raise ValidationError("3D issue position coordinates must be finite numbers")
    for idx in range(16):
        if idx in (TRACK_ID_SLOT, SHAPE_ID_SLOT):
            continue
        if abs(float(old_position[idx]) - float(new_position[idx])) > 1e-4:
            raise ValidationError(
                f"Issue position slot {idx} is immutable; only object binding slots (10..11) may be rebound"
            )
    track_id, shape_id = validate_3d_issue_position(new_position, job, check_object_exists=True)
    if track_id is not None:
        return track_id
    if shape_id is not None:
        return shape_id
    raise ValidationError(
        "Rebound 3D issue position must specify a valid existing track_id (slot 10) or shape_id (slot 11)"
    )


_RECENT_QC_CLIENT_EVENTS: collections.deque[dict[str, Any]] = collections.deque(maxlen=2000)


def clear_recent_qc_client_events() -> None:
    _RECENT_QC_CLIENT_EVENTS.clear()


def _safe_nonneg_int(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val if val >= 0 else None
    if isinstance(val, float):
        return int(val) if math.isfinite(val) and val >= 0 and val.is_integer() else None
    if isinstance(val, str):
        s = val.strip()
        if s.isdigit():
            return int(s)
    return None


def _parse_utc_ts(val: Any) -> datetime | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc) if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
    if isinstance(val, (int, float)):
        if not math.isfinite(float(val)):
            return None
        ts_sec = float(val) / 1000.0 if float(val) > 1e11 else float(val)
        try:
            return datetime.fromtimestamp(ts_sec, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
            return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def record_recent_qc_client_events(user_id: int | None, events: Iterable[dict[str, Any]]) -> None:
    now_str = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    for ev in events:
        if not isinstance(ev, Mapping):
            continue
        raw_payload = ev.get("payload")
        payload_map: Mapping[str, Any] = {}
        if isinstance(raw_payload, Mapping):
            payload_map = raw_payload
        elif isinstance(raw_payload, str) and raw_payload.strip().startswith("{"):
            try:
                loaded_pl = json.loads(raw_payload)
                if isinstance(loaded_pl, Mapping):
                    payload_map = loaded_pl
            except ValueError:
                pass

        params_map: dict[str, Any] = {}
        if isinstance(ev.get("params"), Mapping):
            params_map.update(ev["params"])
        if payload_map:
            for k in ("dwell_ms", "track_ids", "shape_ids", "frame", "job_id"):
                if k in payload_map and k not in params_map:
                    params_map[k] = payload_map[k]

        jid = _safe_nonneg_int(ev.get("job_id"))
        if jid is None:
            jid = _safe_nonneg_int(params_map.get("job_id"))
        if jid is None:
            jid = _safe_nonneg_int(ev.get("obj_id"))
        frame_num = _safe_nonneg_int(
            ev.get("frame")
            if ev.get("frame") is not None
            else ev.get("frame_number", params_map.get("frame"))
        )
        raw_dwell = (
            ev.get("dwell_ms")
            if ev.get("dwell_ms") is not None
            else params_map.get("dwell_ms", ev.get("duration"))
        )
        if raw_dwell is not None and not isinstance(raw_dwell, bool) and "dwell_ms" not in params_map:
            try:
                fd = float(raw_dwell)
                if math.isfinite(fd) and fd >= 0.0:
                    params_map["dwell_ms"] = fd
            except (TypeError, ValueError):
                pass

        ev_type = str(ev.get("event_type") or ev.get("scope") or "qc_frame_dwell").strip()
        _RECENT_QC_CLIENT_EVENTS.append(
            {
                "timestamp_utc": str(
                    ev.get("timestamp_utc") or ev.get("timestamp") or ev.get("ts") or now_str
                ),
                "event_type": ev_type,
                "job_id": jid,
                "user_id": user_id if user_id is not None else _safe_nonneg_int(ev.get("user_id")),
                "actor_role": ev.get("actor_role"),
                "frame_number": frame_num,
                "track_id": _safe_nonneg_int(ev.get("track_id")),
                "shape_id": _safe_nonneg_int(ev.get("shape_id")),
                "params": params_map,
            }
        )


def compute_random_sample_frames(
    job: Any = None,
    all_frames: Any = None,
    *,
    review_round: int = 1,
    sample_rate: float = 0.20,
    required_frames: int | None = None,
    prior_inspected: Any = None,
    exclude_frames: Iterable[int] = (),
    **kwargs: Any,
) -> list[int]:
    del kwargs
    frames_pool: list[int] = []
    if isinstance(all_frames, Iterable):
        frames_pool = sorted({int(f) for f in all_frames if _safe_nonneg_int(f) is not None})
    elif job is not None:
        seg = getattr(job, "segment", None)
        start_f = int(getattr(seg, "start_frame", 0) or 0)
        stop_f = int(getattr(seg, "stop_frame", start_f) or start_f)
        fc = _safe_nonneg_int(getattr(seg, "frame_count", None))
        if fc is not None and fc > 0 and stop_f == 0 and start_f == 0:
            stop_f = fc - 1
        if stop_f >= start_f:
            frames_pool = list(range(start_f, stop_f + 1))

    if not frames_pool:
        return []
    count = (
        int(required_frames)
        if required_frames is not None
        else math.ceil(len(frames_pool) * max(0.0, min(1.0, float(sample_rate))))
    )
    if count <= 0:
        return []
    count = min(count, len(frames_pool))

    excluded: set[int] = {int(f) for f in exclude_frames if _safe_nonneg_int(f) is not None}
    if isinstance(prior_inspected, Iterable):
        excluded.update(int(f) for f in prior_inspected if _safe_nonneg_int(f) is not None)

    jid = getattr(job, "id", 0) if job is not None else 0
    seed_bytes = hashlib.sha256(f"{jid}:r{max(1, int(review_round))}".encode("utf-8")).digest()
    rng = random.Random(int.from_bytes(seed_bytes, "big"))
    fresh = [f for f in frames_pool if f not in excluded]
    seen = [f for f in frames_pool if f in excluded]
    rng.shuffle(fresh)
    rng.shuffle(seen)
    return sorted((fresh + seen)[:count])


def _fetch_clickhouse_job_events(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
    del args, kwargs
    return []


def _safe_finite_dwell_ms(raw_val: Any, *, default: float = 0.0) -> float:
    if isinstance(raw_val, bool) or raw_val is None or raw_val == "":
        return default
    try:
        val = float(raw_val)
    except (TypeError, ValueError):
        return default
    return val if math.isfinite(val) and val >= 0.0 else 0.0


def _collect_valid_job_frames(seg: Any, start_frame: int, stop_frame: int, total_frames: int) -> list[int]:
    if seg is not None:
        get_fs = getattr(seg, "get_frame_set", None)
        seg_type = getattr(seg, "type", None)
        if callable(get_fs) and seg_type is not None:
            try:
                fset = sorted({int(f) for f in get_fs() if isinstance(f, int) and not isinstance(f, bool) and f >= 0})
                if fset:
                    return fset
            except Exception:
                pass
        task = getattr(seg, "task", None)
        task_data = getattr(task, "data", None) if task is not None else None
        step_fn = getattr(task_data, "get_frame_step", None) if task_data is not None else None
        frame_step = 1
        if callable(step_fn):
            try:
                frame_step = max(1, int(step_fn() or 1))
            except Exception:
                frame_step = 1
        if stop_frame >= start_frame and (total_frames > 0 or hasattr(seg, "stop_frame")):
            stepped = list(range(start_frame, stop_frame + 1, frame_step))
            if stepped:
                return stepped
    if total_frames > 0:
        return list(range(start_frame, start_frame + total_frames))
    return []


def _resolve_stage_sampling_spec(
    job_id: int | None,
    task_id: int | None,
    thresholds: Mapping[str, Any],
    qc_tier: str,
    *,
    has_saved_override: bool,
    is_l1_configurable: bool,
    normalize_policy_fn: Callable[..., str],
    normalize_optional_policy_fn: Callable[..., str | None],
    normalize_stage_rate_fn: Callable[..., float],
    normalize_l1_rates_fn: Callable[..., list[float]],
    normalize_l2_rates_fn: Callable[..., list[float]],
    default_annotator_rate: float,
    default_l1_rates: Sequence[float],
    default_l2_rates: Sequence[float],
    default_dept_head_rate: float,
) -> dict[str, dict[str, Any]]:
    base_policy = _resolve_effective_qc_round_policy(
        job_id,
        task_id,
        thresholds,
        has_saved_override=has_saved_override,
        normalize_policy_fn=normalize_policy_fn,
    )
    ann_rate = normalize_stage_rate_fn(thresholds.get("annotator_cuboid_rate"), default_annotator_rate)
    l1_rates = normalize_l1_rates_fn(thresholds.get("qc_round_cuboid_rates"), default_l1_rates)
    l2_rates = normalize_l2_rates_fn(thresholds.get("l2_qc_round_cuboid_rates"), default_l2_rates)
    dh_rate = normalize_stage_rate_fn(thresholds.get("dept_head_cuboid_rate"), default_dept_head_rate)

    if base_policy == "off":
        ann_pol = "off"
        l1_pol = "off"
    else:
        ann_pol = (
            normalize_optional_policy_fn(thresholds.get("annotator_policy")) or "block"
            if is_l1_configurable
            else "block"
        )
        l1_pol = (
            normalize_optional_policy_fn(thresholds.get("l1_qc_policy")) or base_policy
            if is_l1_configurable
            else "block"
        )
    l2_pol = normalize_optional_policy_fn(thresholds.get("l2_qc_policy")) or base_policy
    dh_pol = normalize_optional_policy_fn(thresholds.get("dept_head_policy")) or base_policy

    return {
        "annotator": {
            "rates": [ann_rate] if is_l1_configurable else [1.0],
            "policy": ann_pol,
            "require_all_track_frames": (
                bool(thresholds.get("annotator_require_all_track_frames", True))
                if is_l1_configurable
                else True
            ),
            "require_all_job_frames": False,
            "locked": not is_l1_configurable,
        },
        "l1_qc": {
            "rates": l1_rates if is_l1_configurable else [1.0],
            "policy": l1_pol,
            "require_all_track_frames": (
                bool(thresholds.get("l1_qc_require_all_track_frames", True))
                if is_l1_configurable
                else True
            ),
            "require_all_job_frames": (
                bool(thresholds.get("l1_qc_require_all_job_frames", False))
                if is_l1_configurable
                else True
            ),
            "locked": not is_l1_configurable,
        },
        "l2_qc": {
            "rates": l2_rates,
            "policy": l2_pol,
            "require_all_track_frames": False,
            "require_all_job_frames": False,
            "locked": False,
        },
        "dept_head": {
            "rates": [dh_rate],
            "policy": dh_pol,
            "require_all_track_frames": False,
            "require_all_job_frames": False,
            "locked": False,
        },
    }


def _resolve_effective_qc_round_policy(
    job_id: int | None,
    task_id: int | None,
    thresholds: Mapping[str, Any],
    *,
    has_saved_override: bool,
    normalize_policy_fn: Callable[..., str],
) -> str:
    del job_id, task_id
    threshold_policy = normalize_policy_fn(thresholds.get("qc_round_policy"), "warn")
    if has_saved_override:
        return threshold_policy

    def _map_policy_token(raw_val: Any) -> str | None:
        if not isinstance(raw_val, str):
            return None
        tok = raw_val.strip().lower()
        if tok == "enforce":
            return "block"
        if tok in ("warn", "block", "off"):
            return tok
        return None

    wrapped = getattr(settings, "_wrapped", None)
    if hasattr(wrapped, "default_settings") and "QC_SAMPLING_GATE_POLICY" in getattr(
        wrapped, "__dict__", {}
    ):
        mapped = _map_policy_token(getattr(settings, "QC_SAMPLING_GATE_POLICY", None))
        if mapped is not None:
            return mapped

    env_round = _map_policy_token(os.environ.get("CVAT_QC_ROUND_POLICY"))
    if env_round is not None:
        return env_round

    env_legacy = _map_policy_token(os.environ.get("CVAT_QC_SAMPLING_GATE_POLICY"))
    if env_legacy is not None:
        return env_legacy

    return threshold_policy


def _required_faulty_track_frames(cub: Mapping[str, Any]) -> list[int]:
    """Frames an annotator must explicitly inspect on a faulty multi-frame track.

    Short tracks (<= 12 visible frames) require every visible frame. Longer interpolated tracks
    require first + last visible frame plus all visible keyframes, padded with evenly spaced
    checkpoints if fewer than 5 keyframes exist so long extrapolated tracks cannot be rubber-stamped.
    """
    vis_f = sorted(int(fn) for fn in (cub.get("frames") or ()))
    if len(vis_f) <= 12:
        return vis_f
    vis_set = set(vis_f)
    req: set[int] = {vis_f[0], vis_f[-1]}
    raw_kf = cub.get("keyframes")
    if isinstance(raw_kf, Iterable):
        req.update(
            int(k)
            for k in raw_kf
            if _safe_nonneg_int(k) is not None and int(k) in vis_set
        )
    if len(req) < 5:
        step = max(1, (len(vis_f) - 1) // 6)
        req.update(vis_f[::step])
    return sorted(req)


def _collect_live_cuboid_pool(
    job: Any,
    job_id: int | None,
    stop_frame: int,
    interpolate_fn: Callable[[list[Any], int], dict[int, list[float]]],
    *,
    live_cuboids_override: Iterable[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []

    if live_cuboids_override is not None:
        for idx, raw_c in enumerate(live_cuboids_override):
            if not isinstance(raw_c, Mapping):
                continue
            tid = _safe_nonneg_int(raw_c.get("track_id"))
            sid = _safe_nonneg_int(raw_c.get("shape_id"))
            key = str(
                raw_c.get("key")
                or (f"t:{tid}" if tid is not None else (f"s:{sid}" if sid is not None else f"c:{idx}"))
            )
            raw_frames = raw_c.get("frames") or ()
            frames = {int(f) for f in raw_frames if _safe_nonneg_int(f) is not None}
            raw_kf = raw_c.get("keyframes")
            keyframes = (
                {int(f) for f in raw_kf if _safe_nonneg_int(f) is not None and int(f) in frames}
                if isinstance(raw_kf, Iterable)
                else None
            )
            raw_xy = raw_c.get("xy")
            xy_map: dict[int, tuple[float, float]] = {}
            if isinstance(raw_xy, Mapping):
                for fk, pt in raw_xy.items():
                    fi = _safe_nonneg_int(fk)
                    if fi is not None and isinstance(pt, (list, tuple)) and len(pt) >= 2:
                        xy_map[fi] = (float(pt[0]), float(pt[1]))
            items.append(
                {
                    "key": key,
                    "track_id": tid,
                    "shape_id": sid,
                    "label": str(raw_c.get("label") or ""),
                    "frames": frames,
                    "keyframes": keyframes,
                    "xy": xy_map,
                }
            )
        return items

    if hasattr(job, "_meta") and job_id is not None:
        try:
            from cvat.apps.engine.models import LabeledShape, LabeledTrack, ShapeType

            for trk in (
                LabeledTrack.objects.filter(job_id=job_id)
                .select_related("label")
                .prefetch_related("shapes")
                .order_by("id")
            ):
                sh_list = [
                    s
                    for s in trk.shapes.all()
                    if getattr(s, "type", ShapeType.CUBOID) == ShapeType.CUBOID
                    and len(getattr(s, "points", None) or ()) >= 2
                ]
                if not sh_list:
                    continue
                eff_stop = max([stop_frame] + [int(s.frame) for s in sh_list])
                # Pad 2..8 point mocks to 9 floats if needed so interpolate_track_poses works cleanly
                norm_shapes = [
                    {
                        "frame": int(s.frame),
                        "outside": bool(getattr(s, "outside", False)),
                        "points": (
                            list(s.points)[:9]
                            if len(s.points) >= 9
                            else list(s.points) + [0.0] * (9 - len(s.points))
                        ),
                    }
                    for s in sh_list
                ]
                poses = interpolate_fn(norm_shapes, eff_stop)
                if not poses:
                    continue
                keyframes = {
                    int(s.frame)
                    for s in sh_list
                    if not bool(getattr(s, "outside", False)) and int(s.frame) in poses
                }
                items.append(
                    {
                        "key": f"t:{int(trk.id)}",
                        "track_id": int(trk.id),
                        "shape_id": None,
                        "label": str(getattr(getattr(trk, "label", None), "name", "") or ""),
                        "frames": set(poses.keys()),
                        "keyframes": keyframes,
                        "xy": {f: (float(p[0]), float(p[1])) for f, p in poses.items()},
                    }
                )

            for shp in LabeledShape.objects.filter(
                job_id=job_id, type=ShapeType.CUBOID
            ).select_related("label").order_by("id"):
                pts = list(getattr(shp, "points", None) or ())
                if bool(getattr(shp, "outside", False)) or len(pts) < 2:
                    continue
                f_num = int(shp.frame)
                items.append(
                    {
                        "key": f"s:{int(shp.id)}",
                        "track_id": None,
                        "shape_id": int(shp.id),
                        "label": str(getattr(getattr(shp, "label", None), "name", "") or ""),
                        "frames": {f_num},
                        "keyframes": {f_num},
                        "xy": {f_num: (float(pts[0]), float(pts[1]))},
                    }
                )
            return items
        except Exception:
            return []

    mock_tracks = getattr(job, "tracks", None)
    if isinstance(mock_tracks, Iterable):
        for idx, trk in enumerate(mock_tracks):
            tid = _safe_nonneg_int(
                trk.get("id") if isinstance(trk, Mapping) else getattr(trk, "id", idx + 1)
            )
            raw_shapes = (
                trk.get("shapes")
                if isinstance(trk, Mapping)
                else getattr(trk, "shapes", None)
            )
            if hasattr(raw_shapes, "all"):
                raw_shapes = raw_shapes.all()
            sh_seq = list(raw_shapes or [])
            norm_shapes = []
            for s in sh_seq:
                pts = list(
                    (s.get("points") if isinstance(s, Mapping) else getattr(s, "points", None))
                    or ()
                )
                if len(pts) < 2:
                    continue
                f_val = int(s["frame"] if isinstance(s, Mapping) else getattr(s, "frame", 0))
                out_val = bool(
                    s.get("outside", False)
                    if isinstance(s, Mapping)
                    else getattr(s, "outside", False)
                )
                norm_shapes.append(
                    {
                        "frame": f_val,
                        "outside": out_val,
                        "points": pts[:9] if len(pts) >= 9 else pts + [0.0] * (9 - len(pts)),
                    }
                )
            if not norm_shapes:
                continue
            eff_stop = max([stop_frame] + [s["frame"] for s in norm_shapes])
            poses = interpolate_fn(norm_shapes, eff_stop)
            if not poses:
                continue
            keyframes = {
                int(s["frame"])
                for s in norm_shapes
                if not s["outside"] and int(s["frame"]) in poses
            }
            mock_lbl = (
                trk.get("label") if isinstance(trk, Mapping) else getattr(trk, "label", None)
            )
            mock_lbl_name = (
                str(mock_lbl.get("name") if isinstance(mock_lbl, Mapping) else getattr(mock_lbl, "name", mock_lbl) or "")
            )
            items.append(
                {
                    "key": f"t:{tid if tid is not None else idx + 1}",
                    "track_id": tid,
                    "shape_id": None,
                    "label": mock_lbl_name,
                    "frames": set(poses.keys()),
                    "keyframes": keyframes,
                    "xy": {f: (float(p[0]), float(p[1])) for f, p in poses.items()},
                }
            )

    mock_shapes = getattr(job, "shapes", None)
    if isinstance(mock_shapes, Iterable):
        for idx, shp in enumerate(mock_shapes):
            out_val = bool(
                shp.get("outside", False)
                if isinstance(shp, Mapping)
                else getattr(shp, "outside", False)
            )
            pts = list(
                (shp.get("points") if isinstance(shp, Mapping) else getattr(shp, "points", None))
                or ()
            )
            if out_val or len(pts) < 2:
                continue
            sid = _safe_nonneg_int(
                shp.get("id") if isinstance(shp, Mapping) else getattr(shp, "id", idx + 1)
            )
            f_val = int(shp["frame"] if isinstance(shp, Mapping) else getattr(shp, "frame", 0))
            items.append(
                {
                    "key": f"s:{sid if sid is not None else idx + 1}",
                    "track_id": None,
                    "shape_id": sid,
                    "frames": {f_val},
                    "xy": {f_val: (float(pts[0]), float(pts[1]))},
                }
            )

    return items


def _build_s0_cuboid_items(
    s0_rows: Iterable[Mapping[str, Any]],
    stop_frame: int,
    interpolate_fn: Callable[[list[Any], int], dict[int, list[float]]],
) -> list[dict[str, Any]]:
    s0_items: list[dict[str, Any]] = []
    for idx, row in enumerate(s0_rows):
        if not isinstance(row, Mapping):
            continue
        kind = str(row.get("kind") or row.get("source") or "track").strip().lower()
        raw_shapes = [s for s in (row.get("shapes") or []) if isinstance(s, Mapping)]
        if not raw_shapes and isinstance(row.get("points"), (list, tuple)):
            raw_shapes = [
                {
                    "frame": row.get("frame", 0),
                    "outside": row.get("outside", False),
                    "points": row.get("points"),
                }
            ]
        if kind == "track":
            tid = _safe_nonneg_int(row.get("id"))
            norm_shapes = []
            for s in raw_shapes:
                pts = list(s.get("points") or ())
                if len(pts) < 2:
                    continue
                norm_shapes.append(
                    {
                        "frame": int(s.get("frame", 0)),
                        "outside": bool(s.get("outside", False)),
                        "points": pts[:9] if len(pts) >= 9 else pts + [0.0] * (9 - len(pts)),
                    }
                )
            if not norm_shapes:
                continue
            eff_stop = max([stop_frame] + [s["frame"] for s in norm_shapes])
            poses = interpolate_fn(norm_shapes, eff_stop)
            if not poses:
                continue
            s0_items.append(
                {
                    "key": f"t:{tid}" if tid is not None else f"s0:t:{idx}",
                    "track_id": tid,
                    "shape_id": None,
                    "frames": set(poses.keys()),
                    "xy": {f: (float(p[0]), float(p[1])) for f, p in poses.items()},
                }
            )
        else:
            raw_sid = str(row.get("id") or "").strip()
            sid = (
                int(raw_sid[1:])
                if raw_sid.startswith("s") and raw_sid[1:].isdigit()
                else _safe_nonneg_int(raw_sid)
            )
            frames: set[int] = set()
            xy_map: dict[int, tuple[float, float]] = {}
            for s in raw_shapes:
                if bool(s.get("outside", False)):
                    continue
                pts = list(s.get("points") or ())
                if len(pts) < 2:
                    continue
                f_val = int(s.get("frame", 0))
                frames.add(f_val)
                xy_map[f_val] = (float(pts[0]), float(pts[1]))
            if not frames:
                continue
            s0_items.append(
                {
                    "key": f"s:{sid}" if sid is not None else f"s0:s:{idx}",
                    "track_id": None,
                    "shape_id": sid,
                    "frames": frames,
                    "xy": xy_map,
                }
            )
    return s0_items


def _match_s0_pool(
    s0_items: list[dict[str, Any]],
    live_cuboids: list[dict[str, Any]],
    *,
    match_distance_m: float = 3.0,
) -> list[dict[str, Any]]:
    live_by_key = {item["key"]: idx for idx, item in enumerate(live_cuboids)}
    used_live_indices: set[int] = set()
    pool: list[dict[str, Any]] = []

    # Pass 1: exact stable key match ("t:<id>" or "s:<id>")
    unmatched_s0: list[tuple[int, dict[str, Any]]] = []
    matched_by_s0_idx: dict[int, dict[str, Any]] = {}
    for s0_idx, s0_item in enumerate(s0_items):
        live_idx = live_by_key.get(s0_item["key"])
        if live_idx is not None and live_idx not in used_live_indices:
            used_live_indices.add(live_idx)
            matched_by_s0_idx[s0_idx] = live_cuboids[live_idx]
        else:
            unmatched_s0.append((s0_idx, s0_item))

    # Pass 2: XY proximity <= match_distance_m on any shared frame
    for s0_idx, s0_item in unmatched_s0:
        best_live_idx: int | None = None
        best_dist = float(match_distance_m) + 1e-9
        s0_frames = s0_item["frames"]
        s0_xy = s0_item["xy"]
        for live_idx, live_item in enumerate(live_cuboids):
            if live_idx in used_live_indices:
                continue
            shared_frames = s0_frames & live_item["frames"]
            if not shared_frames:
                continue
            live_xy = live_item["xy"]
            min_frame_dist = min(
                math.hypot(s0_xy[f][0] - live_xy[f][0], s0_xy[f][1] - live_xy[f][1])
                for f in shared_frames
                if f in s0_xy and f in live_xy
            )
            if min_frame_dist <= match_distance_m and min_frame_dist < best_dist:
                best_dist = min_frame_dist
                best_live_idx = live_idx
        if best_live_idx is not None:
            used_live_indices.add(best_live_idx)
            matched_by_s0_idx[s0_idx] = live_cuboids[best_live_idx]
        else:
            # Prelabeled cuboid was deleted; retain S0 entry so Round-1 denominator & frame audit cover it
            matched_by_s0_idx[s0_idx] = s0_item

    for s0_idx in range(len(s0_items)):
        pool.append(matched_by_s0_idx[s0_idx])
    return pool


def compute_task_l2_sampled_job_ids(
    task_id: int | None,
    all_job_ids: Iterable[Any],
    sample_rate: float = 0.50,
) -> set[int]:
    """Deterministically selects `ceil(N * sample_rate)` jobs from a task for L2 QC audit."""
    clean_ids = sorted(
        {
            int(x)
            for x in all_job_ids
            if isinstance(x, int) and not isinstance(x, bool) and x > 0
        }
    )
    if not clean_ids or sample_rate <= 0.0:
        return set()
    if sample_rate >= 1.0:
        return set(clean_ids)
    target_count = min(len(clean_ids), max(1, math.ceil(len(clean_ids) * float(sample_rate))))
    seed_bytes = hashlib.sha256(f"l2_task_sample:{int(task_id or 0)}".encode("utf-8")).digest()
    rng = random.Random(int.from_bytes(seed_bytes, "big"))
    shuffled = list(clean_ids)
    rng.shuffle(shuffled)
    return set(shuffled[:target_count])


def is_job_selected_for_l2_qc(
    job: Any,
    *,
    thresholds: Mapping[str, Any] | None = None,
    all_task_job_ids: Iterable[Any] | None = None,
    qc_events: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Determines whether `job` must pass through L2 QC (either selected in the task's
    deterministic L2 job sample, default 50%, or escalated to L2)."""
    from cvat_ext.defect_matrix import (
        DEFAULT_L2_QC_JOB_SAMPLE_RATE,
        get_job_defect_thresholds,
        normalize_qc_job_sample_rate,
        normalize_thresholds,
    )
    from cvat_ext.qc_event_log import read_qc_events

    job_id = _safe_nonneg_int(getattr(job, "id", None))
    seg = getattr(job, "segment", None)
    task = getattr(seg, "task", None) if seg is not None else None
    task_id = _safe_nonneg_int(getattr(seg, "task_id", None) if seg is not None else None)
    if task_id is None and task is not None:
        task_id = _safe_nonneg_int(getattr(task, "id", None))

    is_orm_or_isolated_fs = bool(
        hasattr(job, "_meta")
        or os.environ.get("CVAT_EXT_LOG_ROOT")
        or os.environ.get("CVAT_EXT_SNAPSHOT_ROOT")
        or str(getattr(settings, "DATA_ROOT", "/home/django/data")) != "/home/django/data"
    )

    eff_thresholds = thresholds
    if eff_thresholds is None:
        try:
            if job_id is not None and (
                is_orm_or_isolated_fs or getattr(settings, "DEFECT_MATRIX_THRESHOLDS_FILE", None)
            ):
                eff_thresholds = get_job_defect_thresholds(job_id, task_id=task_id)
            else:
                eff_thresholds = normalize_thresholds(
                    getattr(settings, "DEFECT_MATRIX_DEFAULT_THRESHOLDS", None)
                )
        except Exception:
            eff_thresholds = {"l2_qc_job_sample_rate": DEFAULT_L2_QC_JOB_SAMPLE_RATE}

    sample_rate = normalize_qc_job_sample_rate(
        eff_thresholds.get("l2_qc_job_sample_rate"),
        DEFAULT_L2_QC_JOB_SAMPLE_RATE,
    )

    if all_task_job_ids is not None:
        all_ids = [
            int(x)
            for x in all_task_job_ids
            if isinstance(x, int) and not isinstance(x, bool) and x > 0
        ]
    elif hasattr(job, "_meta") and task_id is not None:
        try:
            all_ids = [
                int(x)
                for x in models.Job.objects.filter(segment__task_id=int(task_id))
                .order_by("id")
                .values_list("id", flat=True)
            ]
        except Exception:
            all_ids = [job_id] if job_id is not None else []
    else:
        all_ids = [job_id] if job_id is not None else []

    if job_id is not None and job_id not in all_ids:
        all_ids.append(job_id)

    sampled_ids = compute_task_l2_sampled_job_ids(task_id, all_ids, sample_rate)
    in_sample = (job_id in sampled_ids) if job_id is not None else (sample_rate > 0.0)

    ev_list: list[Mapping[str, Any]]
    if qc_events is not None:
        ev_list = [e for e in qc_events if isinstance(e, Mapping)]
    elif job_id is not None and is_orm_or_isolated_fs:
        try:
            ev_list = read_qc_events(job_id, limit=500)
        except Exception:
            ev_list = []
    else:
        ev_list = []

    escalated = False
    for ev in ev_list:
        ev_t = str(ev.get("event_type") or "").strip().lower()
        params = ev.get("params") if isinstance(ev.get("params"), Mapping) else {}
        act = str(params.get("action") or "").strip().lower()
        if ev_t == "job_escalated_to_l2" or act == "escalate_l2":
            escalated = True
            break

    return {
        "l2_required": bool(in_sample or escalated),
        "l2_job_sampled": bool(in_sample),
        "l2_escalated": bool(escalated),
        "l2_job_sample_rate": sample_rate,
        "task_l2_sampled_jobs": len(sampled_ids),
        "task_total_jobs": len(all_ids),
        "sampled_job_ids": sorted(sampled_ids),
    }


def compute_qc_sampling_status(
    job: Any,
    *,
    request: Any = None,
    now_ms: float | None = None,
    ch_events_override: list[dict[str, Any]] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    del request, now_ms
    from cvat_ext.defect_matrix import (
        DEFAULT_ANNOTATOR_CUBOID_RATE,
        DEFAULT_DEPT_HEAD_CUBOID_RATE,
        DEFAULT_L2_QC_JOB_SAMPLE_RATE,
        DEFAULT_L2_QC_ROUND_CUBOID_RATES,
        DEFAULT_QC_ROUND_CUBOID_RATES,
        get_job_defect_thresholds,
        get_max_rework_count_for_job,
        has_saved_thresholds_entry,
        interpolate_track_poses,
        is_l1_threshold_configurable,
        normalize_l2_qc_round_rates,
        normalize_optional_qc_round_policy,
        normalize_qc_job_sample_rate,
        normalize_qc_round_policy,
        normalize_qc_round_rates,
        normalize_stage_cuboid_rate,
        normalize_thresholds,
    )
    from cvat_ext.job_roster import (
        get_db_inspection_state,
        get_effective_job_roster,
        get_job_annotator_rework_count,
        get_job_pipeline_step,
        get_job_review_round,
    )
    from cvat_ext.qc_event_log import read_qc_events
    from cvat_ext.snapshots import read_snapshot

    job_id = _safe_nonneg_int(getattr(job, "id", None))
    seg = getattr(job, "segment", None)
    task = getattr(seg, "task", None) if seg is not None else None
    task_id = _safe_nonneg_int(getattr(seg, "task_id", None) if seg is not None else None)
    if task_id is None and task is not None:
        task_id = _safe_nonneg_int(getattr(task, "id", None))

    dimension = str(getattr(task, "dimension", "3d") or "3d").strip().lower()
    start_frame = int(getattr(seg, "start_frame", 0) or 0) if seg is not None else 0
    stop_frame = int(getattr(seg, "stop_frame", start_frame) or start_frame) if seg is not None else 0
    raw_fc = _safe_nonneg_int(getattr(seg, "frame_count", None)) if seg is not None else None
    if raw_fc is not None and raw_fc > 0:
        if stop_frame == 0 and start_frame == 0 and raw_fc > 1:
            stop_frame = raw_fc - 1
    valid_job_frames = _collect_valid_job_frames(seg, start_frame, stop_frame, raw_fc or 0)
    total_frames = len(valid_job_frames) if valid_job_frames else (
        raw_fc if (raw_fc is not None and raw_fc > 0) else (
            max(0, stop_frame - start_frame + 1)
            if seg is not None and (hasattr(seg, "stop_frame") or hasattr(seg, "start_frame"))
            else 0
        )
    )

    is_orm_or_isolated_fs = bool(
        hasattr(job, "_meta")
        or os.environ.get("CVAT_EXT_LOG_ROOT")
        or os.environ.get("CVAT_EXT_SNAPSHOT_ROOT")
        or str(getattr(settings, "DATA_ROOT", "/home/django/data")) != "/home/django/data"
    )

    # 1. Load per-job / per-task / global thresholds
    has_saved_override = False
    thresholds: dict[str, Any]
    if kwargs.get("thresholds_override") is not None:
        thresholds = dict(kwargs["thresholds_override"])
    else:
        try:
            if job_id is not None and (
                is_orm_or_isolated_fs or getattr(settings, "DEFECT_MATRIX_THRESHOLDS_FILE", None)
            ):
                has_saved_override = has_saved_thresholds_entry(job_id, task_id=task_id)
                thresholds = get_job_defect_thresholds(job_id, task_id=task_id)
            else:
                thresholds = normalize_thresholds(
                    getattr(settings, "DEFECT_MATRIX_DEFAULT_THRESHOLDS", None)
                )
        except Exception:
            thresholds = {
                "annotator_cuboid_rate": DEFAULT_ANNOTATOR_CUBOID_RATE,
                "annotator_policy": "block",
                "annotator_require_all_track_frames": True,
                "qc_round_cuboid_rates": list(DEFAULT_QC_ROUND_CUBOID_RATES),
                "l1_qc_policy": "block",
                "l1_qc_require_all_track_frames": True,
                "l1_qc_require_all_job_frames": True,
                "l2_qc_round_cuboid_rates": list(DEFAULT_L2_QC_ROUND_CUBOID_RATES),
                "l2_qc_job_sample_rate": DEFAULT_L2_QC_JOB_SAMPLE_RATE,
                "dept_head_cuboid_rate": DEFAULT_DEPT_HEAD_CUBOID_RATE,
                "qc_round_policy": "block",
                "qc_min_dwell_ms": 600,
                "s0_deletion_match_distance_m": 3.0,
            }

    current_step = str(kwargs.get("qc_tier") or get_job_pipeline_step(job) or "l1_qc").strip().lower()
    if current_step == "annotator":
        qc_tier = "annotator"
    elif current_step == "l2_qc":
        qc_tier = "l2_qc"
    elif current_step == "dept_head":
        qc_tier = "dept_head"
    else:
        qc_tier = "l1_qc"

    l1_configurable = is_l1_threshold_configurable()
    stage_specs = _resolve_stage_sampling_spec(
        job_id,
        task_id,
        thresholds,
        qc_tier,
        has_saved_override=has_saved_override,
        is_l1_configurable=l1_configurable,
        normalize_policy_fn=normalize_qc_round_policy,
        normalize_optional_policy_fn=normalize_optional_qc_round_policy,
        normalize_stage_rate_fn=normalize_stage_cuboid_rate,
        normalize_l1_rates_fn=normalize_qc_round_rates,
        normalize_l2_rates_fn=normalize_l2_qc_round_rates,
        default_annotator_rate=DEFAULT_ANNOTATOR_CUBOID_RATE,
        default_l1_rates=DEFAULT_QC_ROUND_CUBOID_RATES,
        default_l2_rates=DEFAULT_L2_QC_ROUND_CUBOID_RATES,
        default_dept_head_rate=DEFAULT_DEPT_HEAD_CUBOID_RATE,
    )
    active_spec = stage_specs[qc_tier]
    ann_spec = stage_specs["annotator"]
    l1_spec = stage_specs["l1_qc"]
    l2_spec = stage_specs["l2_qc"]
    dh_spec = stage_specs["dept_head"]

    annotator_rate = float(ann_spec["rates"][0])
    l1_rates = list(l1_spec["rates"])
    l2_rates = list(l2_spec["rates"])
    l2_job_sample_rate = normalize_qc_job_sample_rate(
        thresholds.get("l2_qc_job_sample_rate"),
        DEFAULT_L2_QC_JOB_SAMPLE_RATE,
    )
    dept_head_rate = float(dh_spec["rates"][0])
    rates = list(active_spec["rates"])
    min_dwell_ms = int(thresholds.get("qc_min_dwell_ms", 600) or 600)
    min_dwell_ms = max(100, min(10000, min_dwell_ms))
    policy = str(active_spec["policy"])
    require_all_track_frames = bool(active_spec["require_all_track_frames"])
    max_defective_sample_rate = float(getattr(settings, "QC_MAX_DEFECTIVE_SAMPLE_RATE", 0.05) or 0.05)

    # 2. Read QC event log & determine review_round (>= 1) + round_start_dt
    qc_events: list[dict[str, Any]] = []
    if kwargs.get("qc_events_override") is not None:
        qc_events = [dict(e) for e in kwargs["qc_events_override"] if isinstance(e, Mapping)]
    elif job_id is not None and is_orm_or_isolated_fs:
        try:
            qc_events = read_qc_events(job_id, limit=1000)
        except Exception:
            qc_events = []

    stage_tx_events = [
        ev
        for ev in qc_events
        if str(ev.get("event_type") or "").strip().lower()
        in ("job_stage_transition", "stage_transition")
    ]
    rejection_count = 0
    latest_submission_dt: datetime | None = None
    latest_rejection_dt: datetime | None = None
    latest_l2_entry_dt: datetime | None = None

    for ev in qc_events:
        ev_type_low = str(ev.get("event_type") or "").strip().lower()
        ev_dt = _parse_utc_ts(ev.get("timestamp_utc"))
        params = ev.get("params") if isinstance(ev.get("params"), Mapping) else {}
        action = str(params.get("action") or "").strip().lower()
        from_step = str(params.get("from_step") or "").strip().lower()
        to_step = str(params.get("to_step") or "").strip().lower()

        is_submission = ev_type_low == "job_submitted" or (
            ev_type_low in ("job_stage_transition", "stage_transition") and to_step == "l1_qc"
        )
        if is_submission and ev_dt is not None:
            if latest_submission_dt is None or ev_dt > latest_submission_dt:
                latest_submission_dt = ev_dt

        is_l2_entry = ev_type_low in ("job_accepted_l1", "job_escalated_to_l2") or (
            ev_type_low in ("job_stage_transition", "stage_transition") and to_step == "l2_qc"
        )
        if is_l2_entry and ev_dt is not None:
            if latest_l2_entry_dt is None or ev_dt > latest_l2_entry_dt:
                latest_l2_entry_dt = ev_dt

        if stage_tx_events:
            if ev_type_low in ("job_stage_transition", "stage_transition"):
                is_rej = action in ("reject", "return_for_rework", "return_to_annotator") or (
                    to_step == "annotator" and from_step not in ("", "pre_qc", "annotator")
                )
                if is_rej:
                    rejection_count += 1
                    if ev_dt is not None and (
                        latest_rejection_dt is None or ev_dt > latest_rejection_dt
                    ):
                        latest_rejection_dt = ev_dt
        elif ev_type_low == "job_returned_for_rework":
            rejection_count += 1
            if ev_dt is not None and (latest_rejection_dt is None or ev_dt > latest_rejection_dt):
                latest_rejection_dt = ev_dt

    db_round, db_round_started_iso = get_job_review_round(job)
    db_round_dt = _parse_utc_ts(db_round_started_iso) if db_round_started_iso else None
    review_round = max(db_round, 1 + rejection_count)
    rework_count = get_job_annotator_rework_count(job, qc_events=qc_events)
    max_rework_count = get_max_rework_count_for_job(
        job_id,
        task_id=task_id,
        thresholds=thresholds,
        has_saved_override=has_saved_override,
    )
    can_request_rework = rework_count < max_rework_count
    round_candidates = [
        dt for dt in (latest_submission_dt, latest_rejection_dt, db_round_dt) if dt is not None
    ]
    if qc_tier == "l2_qc" and latest_l2_entry_dt is not None:
        round_candidates.append(latest_l2_entry_dt)
    round_start_dt: datetime | None = max(round_candidates) if round_candidates else None

    l2_sel = is_job_selected_for_l2_qc(
        job,
        thresholds=thresholds,
        all_task_job_ids=kwargs.get("all_task_job_ids"),
        qc_events=qc_events,
    )

    target_cuboid_rate = float(rates[min(max(0, review_round - 1), len(rates) - 1)])
    require_all_job_frames = (
        False
        if policy == "off"
        else (
            bool(active_spec["require_all_job_frames"])
            if bool(active_spec["locked"])
            else (bool(active_spec["require_all_job_frames"]) and target_cuboid_rate >= 1.0)
        )
    )

    # Short-circuit cleanly when policy == "off" or non-3D
    if policy == "off" or dimension != "3d":
        return {
            "job_id": job_id,
            "dimension": dimension,
            "policy": policy if dimension == "3d" else "off",
            "qc_tier": qc_tier,
            "review_round": review_round,
            "cuboid_pool_scope": "all_cuboids",
            "round_rates": rates,
            "l1_round_rates": l1_rates,
            "l2_round_rates": l2_rates,
            "l2_job_sample_rate": l2_job_sample_rate,
            "l2_job_sampled": bool(l2_sel["l2_job_sampled"]),
            "l2_required": bool(l2_sel["l2_required"]),
            "task_l2_sampled_jobs": int(l2_sel["task_l2_sampled_jobs"]),
            "task_total_jobs": int(l2_sel["task_total_jobs"]),
            "target_cuboid_rate": round(target_cuboid_rate, 4),
            "annotator_cuboid_rate": round(annotator_rate, 4),
            "annotator_required_cuboids": 0,
            "annotator_threshold_met": True,
            "dept_head_cuboid_rate": round(dept_head_rate, 4),
            "total_cuboids": 0,
            "required_cuboids": 0,
            "inspected_cuboids": 0,
            "inspected_cuboid_rate": 1.0,
            "threshold_met": True,
            "frame_threshold_met": True,
            "l1_configurable": l1_configurable,
            "require_all_track_frames": False,
            "require_all_job_frames": False,
            "faulty_track_checks": [],
            "faulty_track_frames_complete": True,
            "warning_active": False,
            "total_frames": total_frames,
            "required_frames": 0,
            "target_sample_frames": [],
            "inspected_frames": 0,
            "inspected_sample_frames": 0,
            "inspected_frame_numbers": [],
            "defective_sampled_frames": 0,
            "sample_defect_rate": 0.0,
            "max_defective_sample_rate": max_defective_sample_rate,
            "min_dwell_ms": min_dwell_ms,
            "rework_count": rework_count,
            "max_rework_count": max_rework_count,
            "can_request_rework": can_request_rework,
            "rework_recommended": False,
            "lot_rejected": False,
            "passed": True,
        }

    # 3. Build cuboid pool (Round 1 -> S0 prelabeled if S0 exists; Round 2+ -> all live cuboids)
    live_cuboids = _collect_live_cuboid_pool(
        job,
        job_id,
        stop_frame,
        interpolate_track_poses,
        live_cuboids_override=kwargs.get("live_cuboids_override"),
    )
    cuboid_pool_scope = "all_cuboids"
    pool = list(live_cuboids)

    # Round 1 L1 partial schedules (< 100%) focus on S0 prelabeled cuboids; 100% schedules audit all cuboids.
    if review_round == 1 and qc_tier == "l1_qc" and target_cuboid_rate < 1.0:
        s0_rows: list[Mapping[str, Any]] = []
        if kwargs.get("s0_rows_override") is not None:
            s0_rows = [r for r in kwargs["s0_rows_override"] if isinstance(r, Mapping)]
        elif job_id is not None and is_orm_or_isolated_fs:
            try:
                s0_snap = read_snapshot(job_id, "S0")
                if isinstance(s0_snap, Mapping) and isinstance(s0_snap.get("rows"), list):
                    s0_rows = [r for r in s0_snap["rows"] if isinstance(r, Mapping)]
            except Exception:
                s0_rows = []
        if s0_rows:
            s0_items = _build_s0_cuboid_items(s0_rows, stop_frame, interpolate_track_poses)
            if s0_items:
                cuboid_pool_scope = "prelabeled"
                match_dist = float(thresholds.get("s0_deletion_match_distance_m", 3.0) or 3.0)
                pool = _match_s0_pool(s0_items, live_cuboids, match_distance_m=match_dist)

    total_cuboids = len(pool)
    required_cuboids = (
        math.ceil(total_cuboids * target_cuboid_rate)
        if (total_cuboids > 0 and target_cuboid_rate > 0.0)
        else 0
    )

    # 4. Collect QC inspection evidence (both prior rounds and current round >= round_start_dt)
    valid_live_tids: set[int] = {
        int(c["track_id"]) for c in live_cuboids if isinstance(c.get("track_id"), int)
    }
    valid_live_sids: set[int] = {
        int(c["shape_id"]) for c in live_cuboids if isinstance(c.get("shape_id"), int)
    }
    for p_cub in pool:
        if isinstance(p_cub.get("track_id"), int):
            valid_live_tids.add(int(p_cub["track_id"]))
        if isinstance(p_cub.get("shape_id"), int):
            valid_live_sids.add(int(p_cub["shape_id"]))

    cuboids_per_frame: dict[int, int] = {}
    for cub in (live_cuboids or pool):
        for fn in cub.get("frames", ()):
            cuboids_per_frame[int(fn)] = cuboids_per_frame.get(int(fn), 0) + 1

    inspected_frames_set: set[int] = set()
    inspected_track_ids: set[int] = set()
    inspected_shape_ids: set[int] = set()
    inspected_track_frames: dict[int, set[int]] = {}
    prior_frames_set: set[int] = set()
    prior_track_ids: set[int] = set()
    prior_shape_ids: set[int] = set()
    annotator_track_ids: set[int] = set()
    annotator_shape_ids: set[int] = set()
    annotator_frames_set: set[int] = set()
    annotator_track_frames: dict[int, set[int]] = {}
    faulty_track_ids: set[int] = set()

    if job_id is not None:
        if qc_tier == "l2_qc":
            db_l2 = get_db_inspection_state(job_id, review_round, role="l2_qc")
            db_dh = get_db_inspection_state(job_id, review_round, role="dept_head")
            db_qc = {
                "inspected_frames": set(db_l2.get("inspected_frames") or ())
                | set(db_dh.get("inspected_frames") or ()),
                "inspected_cuboids": set(db_l2.get("inspected_cuboids") or ())
                | set(db_dh.get("inspected_cuboids") or ()),
                "track_frames": {},
            }
        elif qc_tier == "dept_head":
            db_qc = get_db_inspection_state(job_id, review_round, role="dept_head")
        elif qc_tier == "l1_qc":
            db_qc = get_db_inspection_state(job_id, review_round, role="l1_qc")
        else:
            db_qc = get_db_inspection_state(job_id, review_round)
        inspected_frames_set |= set(db_qc.get("inspected_frames") or ())
        for tid_k, f_set_k in (db_qc.get("track_frames") or {}).items():
            if not valid_live_tids or tid_k in valid_live_tids:
                inspected_track_frames.setdefault(int(tid_k), set()).update(int(x) for x in f_set_k)
        for ck in db_qc.get("inspected_cuboids") or ():
            if ck.startswith("t:") and ck[2:].isdigit():
                tid_v = int(ck[2:])
                if not valid_live_tids or tid_v in valid_live_tids:
                    inspected_track_ids.add(tid_v)
            elif ck.startswith("s:") and ck[2:].isdigit():
                sid_v = int(ck[2:])
                if not valid_live_sids or sid_v in valid_live_sids:
                    inspected_shape_ids.add(sid_v)

        db_ann = get_db_inspection_state(job_id, review_round, role="annotator")
        annotator_frames_set |= set(db_ann.get("inspected_frames") or ())
        for tid_k, f_set_k in (db_ann.get("track_frames") or {}).items():
            if not valid_live_tids or tid_k in valid_live_tids:
                annotator_track_frames.setdefault(int(tid_k), set()).update(int(x) for x in f_set_k)
        for ck in db_ann.get("inspected_cuboids") or ():
            if ck.startswith("t:") and ck[2:].isdigit():
                tid_v = int(ck[2:])
                if not valid_live_tids or tid_v in valid_live_tids:
                    annotator_track_ids.add(tid_v)
            elif ck.startswith("s:") and ck[2:].isdigit():
                sid_v = int(ck[2:])
                if not valid_live_sids or sid_v in valid_live_sids:
                    annotator_shape_ids.add(sid_v)

    def _record_evidence(
        *,
        is_current: bool,
        frame_num: int | None = None,
        tid: int | None = None,
        sid: int | None = None,
        extra_tids: Iterable[Any] = (),
        extra_sids: Iterable[Any] = (),
        validate_ids: bool = False,
    ) -> None:
        f_set = inspected_frames_set if is_current else prior_frames_set
        t_set = inspected_track_ids if is_current else prior_track_ids
        s_set = inspected_shape_ids if is_current else prior_shape_ids
        if frame_num is not None:
            f_set.add(frame_num)
        if tid is not None and (not validate_ids or not valid_live_tids or tid in valid_live_tids):
            t_set.add(tid)
        if sid is not None and (not validate_ids or not valid_live_sids or sid in valid_live_sids):
            s_set.add(sid)
        for raw_t in extra_tids:
            parsed_t = _safe_nonneg_int(raw_t)
            if parsed_t is not None and (
                not validate_ids or not valid_live_tids or parsed_t in valid_live_tids
            ):
                t_set.add(parsed_t)
        for raw_s in extra_sids:
            parsed_s = _safe_nonneg_int(raw_s)
            if parsed_s is not None and (
                not validate_ids or not valid_live_sids or parsed_s in valid_live_sids
            ):
                s_set.add(parsed_s)

    combined_events: list[Mapping[str, Any]] = list(qc_events)
    if job_id is not None:
        for mem_ev in _RECENT_QC_CLIENT_EVENTS:
            if mem_ev.get("job_id") == job_id:
                combined_events.append(mem_ev)
    if ch_events_override:
        for ch_ev in ch_events_override:
            if isinstance(ch_ev, Mapping):
                combined_events.append(ch_ev)

    for ev in combined_events:
        raw_ev_type = str(ev.get("event_type") or ev.get("scope") or "").strip().lower()
        norm_ev_type = (
            raw_ev_type[len("client_") :]
            if raw_ev_type.startswith("client_")
            else raw_ev_type
        )
        actor_role = str(ev.get("actor_role") or "").strip().lower()
        params = ev.get("params") if isinstance(ev.get("params"), Mapping) else {}
        f_num = _safe_nonneg_int(
            ev.get("frame_number") if ev.get("frame_number") is not None else ev.get("frame")
        )
        tid = _safe_nonneg_int(ev.get("track_id"))
        sid = _safe_nonneg_int(ev.get("shape_id"))
        if norm_ev_type == "qc_frame_dwell":
            tids_list = (
                params.get("focused_track_ids")
                if isinstance(params.get("focused_track_ids"), list)
                else ()
            )
            sids_list = (
                params.get("focused_shape_ids")
                if isinstance(params.get("focused_shape_ids"), list)
                else ()
            )
        else:
            tids_list = (
                params.get("focused_track_ids")
                if isinstance(params.get("focused_track_ids"), list)
                else (params.get("track_ids") if isinstance(params.get("track_ids"), list) else ())
            )
            sids_list = (
                params.get("focused_shape_ids")
                if isinstance(params.get("focused_shape_ids"), list)
                else (params.get("shape_ids") if isinstance(params.get("shape_ids"), list) else ())
            )

        if actor_role == "annotator":
            ev_dt = _parse_utc_ts(ev.get("timestamp_utc") or ev.get("timestamp") or ev.get("ts"))
            is_ann_current = round_start_dt is None or (ev_dt is not None and ev_dt >= round_start_dt)
            if is_ann_current and norm_ev_type in ("qc_cuboid_inspect", "qc_cuboid_inspected", "qc_frame_dwell"):
                raw_d = params.get("dwell_ms", ev.get("dwell_ms", ev.get("duration")))
                d_val = _safe_finite_dwell_ms(
                    raw_d,
                    default=float(min_dwell_ms) if norm_ev_type == "qc_frame_dwell" else 350.0,
                )
                req_d = float(min_dwell_ms) if norm_ev_type == "qc_frame_dwell" else 200.0
                if d_val < req_d:
                    continue
                if f_num is not None:
                    annotator_frames_set.add(f_num)
                if tid is not None and (not valid_live_tids or tid in valid_live_tids):
                    annotator_track_ids.add(tid)
                    if f_num is not None:
                        annotator_track_frames.setdefault(tid, set()).add(f_num)
                for rt in tids_list:
                    pt = _safe_nonneg_int(rt)
                    if pt is not None and (not valid_live_tids or pt in valid_live_tids):
                        annotator_track_ids.add(pt)
                        if f_num is not None and (
                            norm_ev_type != "qc_frame_dwell"
                            or cuboids_per_frame.get(int(f_num), 0) <= 1
                            or isinstance(params.get("focused_track_ids"), list)
                        ):
                            annotator_track_frames.setdefault(pt, set()).add(f_num)
                for rs in sids_list:
                    ps = _safe_nonneg_int(rs)
                    if ps is not None and (not valid_live_sids or ps in valid_live_sids):
                        annotator_shape_ids.add(ps)
            continue

        if qc_tier == "dept_head":
            allowed_qc_actors = ("dept_head",)
        elif qc_tier == "l2_qc":
            allowed_qc_actors = ("l2_qc", "dept_head")
        else:
            allowed_qc_actors = ("l1_qc", "l2_qc", "dept_head")
        is_qc_actor = actor_role in allowed_qc_actors
        is_explicit_inspect_event = norm_ev_type in (
            "qc_frame_dwell",
            "qc_cuboid_inspected",
            "qc_cuboid_inspect",
        )
        if not is_qc_actor:
            continue

        if norm_ev_type == "qc_frame_dwell":
            raw_dwell = params.get("dwell_ms", ev.get("dwell_ms", ev.get("duration")))
            dwell_val = _safe_finite_dwell_ms(raw_dwell, default=0.0)
            if dwell_val < float(min_dwell_ms):
                continue
        elif norm_ev_type in ("qc_cuboid_inspect", "qc_cuboid_inspected"):
            raw_dwell = params.get("dwell_ms", ev.get("dwell_ms", 350))
            dwell_val = _safe_finite_dwell_ms(raw_dwell, default=350.0)
            if dwell_val < 200.0:
                continue
        elif not is_explicit_inspect_event:
            if norm_ev_type not in (
                "issue_created",
                "qc_fixed",
                "issue_resolve",
                "issue_not_an_issue",
                "issue_reject_fix",
                "issue_reopen",
                "issue_adjudicate_ruling",
                "issue_resolve_consensus",
                "issue_resolve_customer",
            ):
                continue

        ev_dt = _parse_utc_ts(ev.get("timestamp_utc") or ev.get("timestamp") or ev.get("ts"))
        is_current = round_start_dt is None or (ev_dt is not None and ev_dt >= round_start_dt)
        _record_evidence(
            is_current=is_current,
            frame_num=f_num,
            tid=tid,
            sid=sid,
            extra_tids=tids_list,
            extra_sids=sids_list,
            validate_ids=is_explicit_inspect_event,
        )
        if is_current and is_explicit_inspect_event and f_num is not None:
            if tid is not None and (not valid_live_tids or tid in valid_live_tids):
                inspected_track_frames.setdefault(tid, set()).add(f_num)
            for rt in tids_list:
                pt = _safe_nonneg_int(rt)
                if pt is not None and (not valid_live_tids or pt in valid_live_tids) and (
                    norm_ev_type != "qc_frame_dwell"
                    or cuboids_per_frame.get(int(f_num), 0) <= 1
                    or isinstance(params.get("focused_track_ids"), list)
                ):
                    inspected_track_frames.setdefault(pt, set()).add(f_num)

    # Issues & comments created/posted by QC on the job
    open_issue_frames: set[int] = set()
    try:
        eff_roster = get_effective_job_roster(job)
    except Exception:
        eff_roster = {}
    if qc_tier == "dept_head":
        qc_uid_slots = ("dept_head_id",)
    elif qc_tier == "l2_qc":
        qc_uid_slots = ("l2_qc_id", "dept_head_id")
    else:
        qc_uid_slots = ("l1_qc_id", "l2_qc_id", "dept_head_id")
    qc_uids = {
        int(uid)
        for slot in qc_uid_slots
        if isinstance((uid := eff_roster.get(slot)), int) and not isinstance(uid, bool)
    }
    ann_uid = eff_roster.get("annotator_id")
    if (
        ann_uid is None
        and str(getattr(job, "stage", "")) == "annotation"
        and isinstance(getattr(job, "assignee_id", None), int)
    ):
        ann_uid = int(job.assignee_id)

    try:
        issues_rel = getattr(job, "issues", None)
        issues_iter: Iterable[Any] = ()
        if issues_rel is not None:
            if hasattr(issues_rel, "prefetch_related"):
                issues_iter = issues_rel.prefetch_related("comments").all()
            elif hasattr(issues_rel, "all"):
                issues_iter = issues_rel.all()
            elif isinstance(issues_rel, Iterable):
                issues_iter = issues_rel

        for iss in issues_iter:
            iss_frame = _safe_nonneg_int(getattr(iss, "frame", None))
            if not bool(getattr(iss, "resolved", False)) and iss_frame is not None:
                open_issue_frames.add(iss_frame)
            raw_pos = getattr(iss, "position", None)
            bound_tid, bound_sid = extract_3d_issue_binding(
                list(raw_pos) if isinstance(raw_pos, (list, tuple)) else None
            )
            cmts_rel = getattr(iss, "comments", None)
            cmts = (
                sorted(list(cmts_rel.all()), key=lambda c: getattr(c, "id", 0))
                if hasattr(cmts_rel, "all")
                else (list(cmts_rel) if isinstance(cmts_rel, Iterable) else [])
            )
            first_msg = (
                str(getattr(cmts[0], "message", "") or "")
                if cmts
                else str(getattr(iss, "message", "") or "")
            )
            first_sub_code = str(parse_params_tag(first_msg).get("sub_code") or "").strip().upper()
            is_pipeline_or_esc = (
                "[FMT-" in first_msg
                or first_sub_code.startswith("FMT-")
                or "[CLS-UNK]" in first_msg
                or "[CLS-UNCL]" in first_msg
                or first_sub_code in ("CLS-UNK", "CLS-UNCL")
            )
            if (
                not bool(getattr(iss, "resolved", False))
                and bound_tid is not None
                and not is_pipeline_or_esc
            ):
                faulty_track_ids.add(int(bound_tid))
            iss_owner = _safe_nonneg_int(getattr(iss, "owner_id", None))
            iss_dt = _parse_utc_ts(getattr(iss, "created_date", None))
            is_qc_issue = iss_owner in qc_uids or (
                iss_owner is not None
                and ann_uid is not None
                and iss_owner != ann_uid
                and not is_pipeline_or_esc
                and "[AUTO-CHECK]" not in first_msg
            )
            if is_qc_issue and iss_dt is not None:
                _record_evidence(
                    is_current=(round_start_dt is None or iss_dt >= round_start_dt),
                    frame_num=iss_frame,
                    tid=bound_tid,
                    sid=bound_sid,
                )
            for c in cmts:
                c_dt = _parse_utc_ts(getattr(c, "created_date", None))
                if c_dt is None:
                    continue
                c_msg = str(getattr(c, "message", "") or "")
                c_stripped = c_msg.lstrip()
                c_owner = _safe_nonneg_int(getattr(c, "owner_id", None))
                if c_owner in qc_uids or c_stripped.startswith(
                    (RESOLVED_MARKER, NOT_AN_ISSUE_MARKER, QC_FIXED_MARKER, REOPENED_MARKER)
                ):
                    _record_evidence(
                        is_current=(round_start_dt is None or c_dt >= round_start_dt),
                        frame_num=iss_frame,
                        tid=bound_tid,
                        sid=bound_sid,
                    )
    except Exception:
        pass

    # Credit specific frames where the annotator changed geometry vs baseline snapshot (S1_LATEST / S1 / S0)
    if faulty_track_ids and (live_cuboids or pool):
        try:
            from cvat_ext.snapshots import LATEST_SUBMISSION_STAGE, job_rows as _snap_job_rows, read_snapshot as _read_snap

            _base_snap = (
                (_read_snap(job_id, LATEST_SUBMISSION_STAGE) or _read_snap(job_id, "S1"))
                if review_round > 1
                else None
            )
            if _base_snap is None:
                _base_snap = _read_snap(job_id, "S0")
            if isinstance(_base_snap, dict) and isinstance(_base_snap.get("rows"), list):
                def _row_track_id(_row: Mapping[str, Any]) -> int | None:
                    raw_id = _row.get("id")
                    if _row.get("kind") == "track" and isinstance(raw_id, int) and not isinstance(raw_id, bool):
                        return int(raw_id)
                    _rid = str(raw_id or "")
                    if _rid.startswith("t") and _rid[1:].isdigit():
                        return int(_rid[1:])
                    return None

                _base_by_tid: dict[int, dict[int, dict[str, Any]]] = {}
                for _row in _base_snap["rows"]:
                    _rtid = _row_track_id(_row)
                    if _rtid is not None and _rtid in faulty_track_ids:
                        _base_by_tid[_rtid] = {
                            int(_sh.get("frame")): _sh
                            for _sh in (_row.get("shapes") or ())
                            if _sh.get("frame") is not None
                        }
                _live_rows = _snap_job_rows(job)
                for _row in _live_rows:
                    _rtid = _row_track_id(_row)
                    if _rtid is None or _rtid not in faulty_track_ids:
                        continue
                    _b_frames = _base_by_tid.get(_rtid, {})
                    _seen_live_f: set[int] = set()
                    for _sh in _row.get("shapes") or ():
                        _fn = _safe_nonneg_int(_sh.get("frame"))
                        if _fn is None:
                            continue
                        _seen_live_f.add(_fn)
                        _b_sh = _b_frames.get(_fn)
                        if _b_sh is None:
                            annotator_track_frames.setdefault(_rtid, set()).add(_fn)
                            continue
                        if (
                            bool(_sh.get("outside")) != bool(_b_sh.get("outside"))
                            or bool(_sh.get("occluded")) != bool(_b_sh.get("occluded"))
                        ):
                            annotator_track_frames.setdefault(_rtid, set()).add(_fn)
                            continue
                        _p0 = _b_sh.get("points") or ()
                        _p1 = _sh.get("points") or ()
                        if len(_p0) != len(_p1) or any(
                            abs(float(a) - float(b)) > 1e-3 for a, b in zip(_p0, _p1)
                        ):
                            annotator_track_frames.setdefault(_rtid, set()).add(_fn)
                    for _bf in _b_frames:
                        if _bf not in _seen_live_f:
                            annotator_track_frames.setdefault(_rtid, set()).add(_bf)
        except Exception:
            pass

    # 5. Deterministic Sample Cuboids & Representative Frames
    def _is_cuboid_seen(
        cub: Mapping[str, Any],
        f_set: set[int],
        t_set: set[int],
        s_set: set[int],
        track_frames_map: Mapping[int, set[int]] | None = None,
    ) -> bool:
        tid = cub.get("track_id")
        sid = cub.get("shape_id")
        vis_frames = cub.get("frames") or ()
        if (
            track_frames_map is not None
            and isinstance(tid, int)
            and tid in faulty_track_ids
            and len(vis_frames) > 1
        ):
            req_frames = _required_faulty_track_frames(cub)
            seen_for_tid = track_frames_map.get(tid, ())
            return all(int(fn) in seen_for_tid for fn in req_frames)
        if tid is not None and tid in t_set:
            return True
        if sid is not None and sid in s_set:
            return True
        # Passive frame-dwell only auto-credits a cuboid when it is the SOLE cuboid on that frame!
        return any((fn in f_set) and cuboids_per_frame.get(int(fn), 0) <= 1 for fn in vis_frames)

    sampled_cuboids: list[Mapping[str, Any]] = []
    target_sample_frames: list[int] = []
    if total_cuboids > 0 and required_cuboids > 0:
        sorted_pool = sorted(pool, key=lambda c: str(c["key"]))
        unseen_prior = [
            c
            for c in sorted_pool
            if not _is_cuboid_seen(c, prior_frames_set, prior_track_ids, prior_shape_ids)
        ]
        seen_prior = [
            c
            for c in sorted_pool
            if _is_cuboid_seen(c, prior_frames_set, prior_track_ids, prior_shape_ids)
        ]
        seed_tag = f"{job_id}:l2:r{review_round}" if qc_tier == "l2_qc" else f"{job_id}:r{review_round}"
        seed_bytes = hashlib.sha256(seed_tag.encode("utf-8")).digest()
        rng = random.Random(int.from_bytes(seed_bytes, "big"))
        rng.shuffle(unseen_prior)
        rng.shuffle(seen_prior)
        sampled_cuboids = (unseen_prior + seen_prior)[:required_cuboids]

        chosen_frames: set[int] = set()
        for cub in sampled_cuboids:
            vis_frames = sorted(cub["frames"])
            if not vis_frames:
                continue
            unchosen_vis = [f for f in vis_frames if f not in chosen_frames]
            pick_pool = unchosen_vis if unchosen_vis else vis_frames
            chosen_frames.add(pick_pool[rng.randrange(len(pick_pool))])
        target_sample_frames = sorted(chosen_frames)

    annotator_req_track_frames = bool(ann_spec["require_all_track_frames"])
    annotator_total = len(live_cuboids) if live_cuboids else total_cuboids
    annotator_required_cuboids = (
        0
        if ann_spec["policy"] == "off" or annotator_total == 0 or annotator_rate <= 0.0
        else min(annotator_total, max(1, math.ceil(annotator_total * annotator_rate)))
    )
    annotator_inspected_cuboids = sum(
        1
        for cub in (live_cuboids or pool)
        if _is_cuboid_seen(
            cub,
            annotator_frames_set,
            annotator_track_ids,
            annotator_shape_ids,
            track_frames_map=annotator_track_frames if annotator_req_track_frames else None,
        )
    )
    annotator_coverage_pct = (
        round((annotator_inspected_cuboids / annotator_total) * 100.0, 1)
        if annotator_total > 0
        else 100.0
    )

    def _compute_faulty_checks(
        tf_map: Mapping[int, set[int]],
        role_tids: set[int],
        role_fset: set[int],
    ) -> tuple[list[dict[str, Any]], bool]:
        checks: list[dict[str, Any]] = []
        if not faulty_track_ids:
            return checks, True
        cub_by_tid: dict[int, Mapping[str, Any]] = {}
        for cub in (live_cuboids or pool):
            tid_c = cub.get("track_id")
            if isinstance(tid_c, int) and tid_c in faulty_track_ids:
                cub_by_tid[tid_c] = cub
        for tid_c in sorted(faulty_track_ids):
            cub = cub_by_tid.get(tid_c)
            if cub is None:
                continue
            req_f = _required_faulty_track_frames(cub)
            if not req_f:
                continue
            seen_f = set(tf_map.get(tid_c, ()))
            if len(req_f) == 1 and (
                tid_c in role_tids
                or (cuboids_per_frame.get(req_f[0], 0) <= 1 and req_f[0] in role_fset)
            ):
                seen_f.add(req_f[0])
            checked_f = [fn for fn in req_f if fn in seen_f]
            missing_f = [fn for fn in req_f if fn not in seen_f]
            checks.append(
                {
                    "track_id": tid_c,
                    "label": str(cub.get("label") or ""),
                    "total_frames": len(req_f),
                    "visible_frames": len(cub.get("frames") or ()),
                    "checked_frames": len(checked_f),
                    "missing_frames": missing_f,
                    "complete": len(missing_f) == 0,
                }
            )
        return checks, all(bool(tc["complete"]) for tc in checks)

    annotator_faulty_checks, annotator_faulty_complete = _compute_faulty_checks(
        annotator_track_frames, annotator_track_ids, annotator_frames_set
    )
    annotator_threshold_met = (
        ann_spec["policy"] == "off"
        or annotator_total == 0
        or annotator_rate <= 0.0
        or (
            annotator_inspected_cuboids >= annotator_required_cuboids
            and (not annotator_req_track_frames or annotator_faulty_complete)
        )
    )

    if qc_tier == "annotator":
        faulty_track_checks = annotator_faulty_checks if require_all_track_frames else []
        faulty_track_frames_complete = annotator_faulty_complete if require_all_track_frames else True
    elif require_all_track_frames:
        faulty_track_checks, faulty_track_frames_complete = _compute_faulty_checks(
            inspected_track_frames, inspected_track_ids, inspected_frames_set
        )
    else:
        faulty_track_checks = []
        faulty_track_frames_complete = True

    active_frames_set, active_track_ids, active_shape_ids = (
        (annotator_frames_set, annotator_track_ids, annotator_shape_ids)
        if qc_tier == "annotator"
        else (inspected_frames_set, inspected_track_ids, inspected_shape_ids)
    )
    active_track_frames_map: Mapping[int, set[int]] | None = (
        annotator_track_frames
        if (qc_tier == "annotator" and require_all_track_frames)
        else (inspected_track_frames if require_all_track_frames else None)
    )
    inspected_cuboids = sum(
        1
        for cub in pool
        if _is_cuboid_seen(
            cub,
            active_frames_set,
            active_track_ids,
            active_shape_ids,
            track_frames_map=active_track_frames_map,
        )
    )

    uninspected_target_cuboids: list[dict[str, Any]] = []
    candidate_targets = list(sampled_cuboids) + [
        c for c in pool if c not in sampled_cuboids
    ]
    for cub in candidate_targets:
        if _is_cuboid_seen(
            cub,
            active_frames_set,
            active_track_ids,
            active_shape_ids,
            track_frames_map=active_track_frames_map,
        ):
            continue
        tid_c = cub.get("track_id")
        sid_c = cub.get("shape_id")
        vis_f = sorted(cub.get("frames") or ())
        if not vis_f:
            continue
        if isinstance(tid_c, int):
            next_f = int(vis_f[0])
            if active_track_frames_map is not None and tid_c in faulty_track_ids:
                seen_f = active_track_frames_map.get(tid_c, ())
                next_f = next((int(fn) for fn in vis_f if int(fn) not in seen_f), next_f)
            elif active_frames_set and qc_tier == "l1_qc" and require_all_job_frames:
                next_f = next((int(fn) for fn in vis_f if int(fn) not in active_frames_set), next_f)
            uninspected_target_cuboids.append(
                {
                    "key": f"t:{tid_c}",
                    "kind": "track",
                    "object_id": tid_c,
                    "frame": next_f,
                    "label": str(cub.get("label") or ""),
                }
            )
        elif isinstance(sid_c, int):
            uninspected_target_cuboids.append(
                {
                    "key": f"s:{sid_c}",
                    "kind": "shape",
                    "object_id": sid_c,
                    "frame": int(vis_f[0]),
                    "label": str(cub.get("label") or ""),
                }
            )
        if len(uninspected_target_cuboids) >= 50:
            break
    inspected_cuboid_rate = (
        round(inspected_cuboids / total_cuboids, 4) if total_cuboids > 0 else 1.0
    )
    if require_all_job_frames and valid_job_frames:
        target_sample_frames = list(valid_job_frames)
    sample_set = set(target_sample_frames)
    inspected_sample_frames = len(sample_set & active_frames_set)
    cuboid_threshold_met = (total_cuboids == 0) or (inspected_cuboids >= required_cuboids)
    frame_threshold_met = (not require_all_job_frames) or (len(sample_set) == 0) or (
        inspected_sample_frames >= len(sample_set)
    )
    track_frames_met = (not require_all_track_frames) or faulty_track_frames_complete
    threshold_met = cuboid_threshold_met and frame_threshold_met and track_frames_met
    warning_active = policy == "warn" and not threshold_met
    passed = True if policy in ("off", "warn") else bool(threshold_met)

    defective_sampled_frames = len(sample_set & open_issue_frames)
    sample_defect_rate = (
        round(defective_sampled_frames / len(target_sample_frames), 4)
        if target_sample_frames
        else 0.0
    )

    return {
        "job_id": job_id,
        "dimension": dimension,
        "policy": policy,
        "qc_tier": qc_tier,
        "review_round": review_round,
        "cuboid_pool_scope": cuboid_pool_scope,
        "round_rates": rates,
        "l1_round_rates": l1_rates,
        "l2_round_rates": l2_rates,
        "l2_job_sample_rate": l2_job_sample_rate,
        "l2_job_sampled": bool(l2_sel["l2_job_sampled"]),
        "l2_required": bool(l2_sel["l2_required"]),
        "task_l2_sampled_jobs": int(l2_sel["task_l2_sampled_jobs"]),
        "task_total_jobs": int(l2_sel["task_total_jobs"]),
        "target_cuboid_rate": round(target_cuboid_rate, 4),
        "annotator_cuboid_rate": round(annotator_rate, 4),
        "annotator_required_cuboids": annotator_required_cuboids,
        "annotator_threshold_met": annotator_threshold_met,
        "dept_head_cuboid_rate": round(dept_head_rate, 4),
        "total_cuboids": total_cuboids,
        "required_cuboids": required_cuboids,
        "inspected_cuboids": inspected_cuboids,
        "inspected_cuboid_rate": inspected_cuboid_rate,
        "annotator_inspected_cuboids": annotator_inspected_cuboids,
        "annotator_coverage_pct": annotator_coverage_pct,
        "uninspected_target_cuboids": uninspected_target_cuboids,
        "threshold_met": threshold_met,
        "frame_threshold_met": frame_threshold_met,
        "l1_configurable": l1_configurable,
        "require_all_track_frames": require_all_track_frames,
        "require_all_job_frames": require_all_job_frames,
        "faulty_track_checks": faulty_track_checks,
        "faulty_track_frames_complete": faulty_track_frames_complete,
        "warning_active": warning_active,
        "total_frames": total_frames,
        "required_frames": len(target_sample_frames),
        "target_sample_frames": target_sample_frames,
        "inspected_frames": len(active_frames_set),
        "inspected_sample_frames": inspected_sample_frames,
        "inspected_frame_numbers": sorted(active_frames_set),
        "defective_sampled_frames": defective_sampled_frames,
        "sample_defect_rate": sample_defect_rate,
        "max_defective_sample_rate": max_defective_sample_rate,
        "min_dwell_ms": min_dwell_ms,
        "rework_count": rework_count,
        "max_rework_count": max_rework_count,
        "can_request_rework": can_request_rework,
        "rework_recommended": False,
        "lot_rejected": False,
        "passed": passed,
    }


def check_qc_sampling_gate(job: Any, request: Any = None) -> None:
    status = compute_qc_sampling_status(job, request=request)
    if status.get("policy") == "block" and not bool(status.get("threshold_met", True)):
        review_round = int(status.get("review_round", 1))
        qc_tier = str(status.get("qc_tier") or "l1_qc").strip().lower()
        incomplete_tracks = [
            tc for tc in (status.get("faulty_track_checks") or []) if isinstance(tc, dict) and not tc.get("complete")
        ]
        prefix = (
            "Dept Head sign-off"
            if qc_tier == "dept_head"
            else ("Round {review_round} L1 QC" if qc_tier == "l1_qc" else f"Round {review_round} QC")
        ).format(review_round=review_round)
        if incomplete_tracks:
            first = incomplete_tracks[0]
            tid = first.get("track_id")
            checked = int(first.get("checked_frames", 0) or 0)
            total = int(first.get("total_frames", 0) or 0)
            msg = (
                f"{prefix} track-frame inspection incomplete: Track #{tid} has {checked}/{total} frames checked."
            )
            raise ValidationError({"non_field_errors": [msg], "qc_sampling": status})
        inspected_cuboids = int(status.get("inspected_cuboids", 0))
        total_cuboids = int(status.get("total_cuboids", 0))
        required_cuboids = int(status.get("required_cuboids", 0))
        target_pct = round(float(status.get("target_cuboid_rate", 0.0)) * 100.0, 1)
        scope_label = (
            "prelabeled cuboids"
            if status.get("cuboid_pool_scope") == "prelabeled"
            else "cuboids"
        )
        if total_cuboids > 0 and inspected_cuboids < required_cuboids:
            msg = (
                f"{prefix} cuboid inspection threshold not met: "
                f"{inspected_cuboids}/{total_cuboids} {scope_label} inspected "
                f"({required_cuboids} required at {target_pct:g}% target)."
            )
            raise ValidationError({"non_field_errors": [msg], "qc_sampling": status})
        if bool(status.get("require_all_job_frames")) and not bool(status.get("frame_threshold_met", True)):
            inspected_frames = int(status.get("inspected_sample_frames", status.get("inspected_frames", 0)))
            required_frames = int(status.get("required_frames", status.get("total_frames", 0)))
            msg = (
                f"{prefix} frame coverage threshold not met: "
                f"{inspected_frames}/{required_frames} frames inspected (100% required)."
            )
            raise ValidationError({"non_field_errors": [msg], "qc_sampling": status})
