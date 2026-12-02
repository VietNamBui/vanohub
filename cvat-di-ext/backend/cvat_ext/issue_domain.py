# SPDX-License-Identifier: MIT
"""
issue_domain.py - Unified issue envelope encoding/decoding, 3D position slot binding,
and lifecycle marker semantics for pre-QC and human QC issue management.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

TRACK_ID_SLOT = 10
SHAPE_ID_SLOT = 11
PADDING_START = 12
MAX_SAFE_INT = (1 << 53) - 1

ADDRESSED_MARKER = "[ADDRESSED]"
UNCLEAR_MARKER = "[UNCLEAR]"
NOT_AN_ISSUE_MARKER = "[NOT-AN-ISSUE]"
PRELABEL_FP_MARKER = "[PRELABEL-FP]"
REOPENED_MARKER = "[REOPENED]"
RESOLVED_MARKER = "[RESOLVED]"
QC_FIXED_MARKER = "[QC-FIXED]"
RULING_MARKER = "[RULING]"
CONSENSUS_BASIS_TAG = "[BASIS:consensus]"
CUSTOMER_BASIS_TAG = "[BASIS:customer]"

_DISPUTE_WORD_RE = re.compile(r"\bdispute(?:d)?\b", re.IGNORECASE)
RULING_TAG_RE = re.compile(r"\[RULING(?::([^\r\n\]]*))?\]", re.IGNORECASE)

LIFECYCLE_MARKERS = frozenset(
    [
        ADDRESSED_MARKER,
        UNCLEAR_MARKER,
        NOT_AN_ISSUE_MARKER,
        PRELABEL_FP_MARKER,
        REOPENED_MARKER,
        RESOLVED_MARKER,
        QC_FIXED_MARKER,
    ]
)

# Standard envelope: [CODE][severity][REF:source:target:sub_key] message [FRAMES:a-b]
CODE_TOKEN_PATTERN = r"E[1-6]|[A-Z]{3}-[A-Z0-9]{2,8}|(?:BDD|DMS)_[A-Z0-9_]{1,28}"

ISSUE_PREFIX_RE = re.compile(
    rf"^\[(?P<code>{CODE_TOKEN_PATTERN})\]\[(?P<severity>critical|major|minor)\]"
    r"(?:\[REF:(?P<ref>[^\]\r\n]+)\])?",
    re.IGNORECASE,
)

NEW_ISSUE_PREFIX_RE = re.compile(
    rf"^\[(?P<code>{CODE_TOKEN_PATTERN})\](?:\[(?P<severity>critical|major|minor)\])?"
    r"(?:\[REF:(?P<ref>[^\]\r\n]+)\])?\s*",
    re.IGNORECASE,
)

MAX_RULING_ATTRIBUTES_KEYS = 32
MAX_RULING_ATTRIBUTE_KEY_LEN = 64
MAX_RULING_ATTRIBUTE_STR_LEN = 255

FRAMES_TAG_RE = re.compile(r"\[FRAMES:(\d+)-(\d+)\]")
PARAMS_TAG_RE = re.compile(r"\[PARAMS:([^\]\r\n]+)\]")


def is_lifecycle_marker(message: str | None) -> bool:
    if not message:
        return False
    return message.lstrip().startswith(tuple(LIFECYCLE_MARKERS))


def has_ruling_tag_in_message(message: str | None) -> bool:
    if not message:
        return False
    return bool(RULING_TAG_RE.search(message))


def _ordered_comment_messages(comments_or_messages: Iterable[Any]) -> list[str]:
    indexed: list[tuple[int, int, str]] = []
    has_explicit_ids = False
    for idx, item in enumerate(comments_or_messages):
        if isinstance(item, str):
            indexed.append((idx, idx, item))
        else:
            raw_id = getattr(item, "id", None)
            if isinstance(raw_id, int) and not isinstance(raw_id, bool):
                has_explicit_ids = True
                sort_id = raw_id
            else:
                sort_id = idx
            indexed.append((sort_id, idx, str(getattr(item, "message", "") or "")))
    if has_explicit_ids:
        indexed.sort(key=lambda t: (t[0], t[1]))
    return [t[2] for t in indexed]


def is_issue_disputed_comments(comments_or_messages: Iterable[Any]) -> bool:
    """Whether an unresolved issue carries an active `[ADDRESSED] Dispute: ...` marker.

    Preserves dispute status across `[UNCLEAR]` escalations (only cleared by `[REOPENED]`
    or closing markers).
    """
    disputed = False
    for raw_msg in _ordered_comment_messages(comments_or_messages):
        msg = raw_msg.lstrip()
        if msg.startswith(ADDRESSED_MARKER):
            rest = msg[len(ADDRESSED_MARKER) :].strip()
            disputed = bool(_DISPUTE_WORD_RE.search(rest))
        elif msg.startswith(UNCLEAR_MARKER):
            continue
        elif msg.startswith(
            (
                REOPENED_MARKER,
                NOT_AN_ISSUE_MARKER,
                PRELABEL_FP_MARKER,
                RESOLVED_MARKER,
                QC_FIXED_MARKER,
            )
        ):
            disputed = False
    return disputed


def extract_resolution_basis(comments_or_messages: Iterable[Any]) -> str | None:
    """Returns `'consensus'` or `'customer'` when the latest closing comment starts with
    `[RESOLVED]` and carries `[BASIS:consensus]` or `[BASIS:customer]`."""
    for raw_msg in reversed(_ordered_comment_messages(comments_or_messages)):
        msg = raw_msg.lstrip()
        if msg.startswith(RESOLVED_MARKER):
            low = msg.lower()
            if CONSENSUS_BASIS_TAG.lower() in low:
                return "consensus"
            if CUSTOMER_BASIS_TAG.lower() in low:
                return "customer"
            return None
        if msg.startswith(
            (
                NOT_AN_ISSUE_MARKER,
                PRELABEL_FP_MARKER,
                QC_FIXED_MARKER,
                REOPENED_MARKER,
                ADDRESSED_MARKER,
                UNCLEAR_MARKER,
            )
        ):
            return None
    return None


def format_ruling_tag(
    ruling_label: str,
    ruling_attributes: Mapping[str, Any] | None = None,
) -> str:
    clean_label = re.sub(r"[\[\];\r\n]+", " ", str(ruling_label or "")).strip()
    if not clean_label:
        raise ValueError("ruling_label must not be empty")
    attrs_part = ""
    if isinstance(ruling_attributes, Mapping) and ruling_attributes:
        clean_attrs: dict[str, Any] = {}
        for raw_k, raw_v in ruling_attributes.items():
            k = re.sub(r"[\[\];,\r\n=]+", "_", str(raw_k or "").strip())
            if not k or raw_v is None or raw_v == "":
                continue
            if isinstance(raw_v, (bool, int, float)):
                clean_attrs[k] = raw_v
            else:
                clean_attrs[k] = re.sub(r"[\[\]\r\n]+", " ", str(raw_v)).strip()
        if clean_attrs:
            json_str = json.dumps(clean_attrs, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
            if "[" not in json_str and "]" not in json_str and ";" not in json_str:
                attrs_part = f";attrs={json_str}"
            else:
                kv_pairs = [
                    f"{k}={re.sub(r'[;,]+', ' ', str(v)).strip()}"
                    for k, v in sorted(clean_attrs.items())
                ]
                attrs_part = f";attrs={','.join(kv_pairs)}"
    return f"[RULING:class={clean_label}{attrs_part}]"


def parse_ruling_tag(message: str | None) -> dict[str, Any] | None:
    if not message:
        return None
    m = RULING_TAG_RE.search(message)
    if not m:
        return None
    inner = (m.group(1) or "").strip()
    ruling_label = ""
    ruling_attributes: dict[str, Any] = {}
    if inner:
        cls_m = re.search(r"(?:^|;)\s*class\s*=\s*([^;]+)", inner, re.IGNORECASE)
        if cls_m:
            ruling_label = cls_m.group(1).strip()
        elif "=" not in inner:
            ruling_label = inner.strip()

        attrs_m = re.search(r"(?:^|;)\s*attrs\s*=\s*(.+)$", inner, re.IGNORECASE)
        if attrs_m:
            raw_attrs = attrs_m.group(1).strip()
            if raw_attrs.startswith("{"):
                try:
                    parsed = json.loads(raw_attrs)
                    if isinstance(parsed, dict):
                        ruling_attributes = parsed
                except (ValueError, TypeError):
                    ruling_attributes = {"raw": raw_attrs}
            elif raw_attrs:
                for pair in raw_attrs.split(","):
                    if "=" in pair:
                        k, v = pair.split("=", 1)
                        if k.strip():
                            ruling_attributes[k.strip()] = v.strip()

    if not ruling_label:
        fb_m = re.search(r'Set\s+label\s+to\s+["\']([^"\']+)["\']', message, re.IGNORECASE)
        if fb_m:
            ruling_label = fb_m.group(1).strip()

    return {
        "ruling_label": ruling_label,
        "ruling_attributes": ruling_attributes,
    }


def extract_ruling_from_comments(comments_or_messages: Iterable[Any]) -> dict[str, Any] | None:
    """Returns the latest active `[RULING:...]` metadata from comments unless superseded
    by `[UNCLEAR]`, `[NOT-AN-ISSUE]`, or `[PRELABEL-FP]`."""
    for raw_msg in reversed(_ordered_comment_messages(comments_or_messages)):
        msg = raw_msg.strip()
        if not msg:
            continue
        parsed = parse_ruling_tag(msg)
        if parsed is not None:
            note = RULING_TAG_RE.sub("", msg)
            if note.lstrip().startswith(REOPENED_MARKER):
                note = note.lstrip()[len(REOPENED_MARKER) :]
            note = note.strip()
            return {
                "ruling_label": parsed["ruling_label"],
                "ruling_attributes": parsed["ruling_attributes"],
                "ruling_note": note,
                "raw": msg,
            }
        if msg.startswith((UNCLEAR_MARKER, NOT_AN_ISSUE_MARKER, PRELABEL_FP_MARKER)):
            return None
    return None


def has_active_ruling(comments_or_messages: Iterable[Any]) -> bool:
    return extract_ruling_from_comments(comments_or_messages) is not None


def parse_frames_tag(message: str | None) -> tuple[int, int] | None:
    if not message:
        return None
    m = FRAMES_TAG_RE.search(message)
    if not m:
        return None
    a, b = int(m.group(1)), int(m.group(2))
    return (a, b) if a <= b else None


def format_frames_tag(frames: Iterable[int] | None) -> str:
    if not frames:
        return ""
    sorted_frames = sorted({int(f) for f in frames})
    if not sorted_frames:
        return ""
    return f" [FRAMES:{sorted_frames[0]}-{sorted_frames[-1]}]"


def sanitize_param_token(val: Any, *, is_key: bool = False, max_len: int = 80) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        raw = "true" if val else "false"
    elif isinstance(val, int):
        raw = str(val)
    elif isinstance(val, float):
        if not math.isfinite(val):
            raw = str(val)
        else:
            raw = f"{val:.4f}".rstrip("0").rstrip(".") or "0"
    elif isinstance(val, (list, tuple)):
        parts = [sanitize_param_token(x, max_len=24) for x in val[:6]]
        raw = ",".join(p for p in parts if p)
    else:
        raw = str(val)
    cleaned = re.sub(r"[\[\];\r\n]+", " ", raw).strip()
    if is_key:
        cleaned = re.sub(r"[^a-zA-Z0-9_.-]", "_", cleaned.replace("=", "_")).strip("_")
    else:
        cleaned = cleaned.replace("=", ":")
    return cleaned[:max_len]


def parse_params_tag(message: str | None) -> dict[str, str]:
    if not message:
        return {}
    out: dict[str, str] = {}
    for m in PARAMS_TAG_RE.finditer(message):
        payload = m.group(1).strip()
        if not payload:
            continue
        for token in re.split(r"[;&]", payload):
            tok = token.strip()
            if "=" not in tok:
                continue
            k, v = tok.split("=", 1)
            key = k.strip()
            val = v.strip()
            if key and val:
                out[key] = val
    return out


def format_params_tag(params: Mapping[str, Any] | None) -> str:
    if not params:
        return ""
    pairs: list[str] = []
    for raw_k, raw_v in params.items():
        if raw_v is None or raw_v == "" or raw_v == [] or raw_v == {}:
            continue
        k = sanitize_param_token(raw_k, is_key=True, max_len=36)
        v = sanitize_param_token(raw_v, is_key=False, max_len=80)
        if k and v:
            pairs.append(f"{k}={v}")
    if not pairs:
        return ""
    return f" [PARAMS:{';'.join(pairs)}]"


def validate_ruling_attributes(raw: Any) -> dict[str, Any]:
    """Validate structured PM/QC ruling attributes (<=32 primitive keys, finite floats, bounded strings)."""
    if raw is None or raw == "":
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("ruling_attributes must be a JSON object")
    if len(raw) > MAX_RULING_ATTRIBUTES_KEYS:
        raise ValueError(f"ruling_attributes may contain at most {MAX_RULING_ATTRIBUTES_KEYS} keys")
    clean: dict[str, Any] = {}
    for raw_k, raw_v in raw.items():
        if not isinstance(raw_k, str):
            raise ValueError("ruling_attributes keys must be strings")
        k = raw_k.strip()
        if not k or len(k) > MAX_RULING_ATTRIBUTE_KEY_LEN:
            raise ValueError(
                f"ruling_attributes key {raw_k!r} must be 1..{MAX_RULING_ATTRIBUTE_KEY_LEN} characters"
            )
        if raw_v is None or isinstance(raw_v, bool):
            clean[k] = raw_v
        elif isinstance(raw_v, int):
            clean[k] = raw_v
        elif isinstance(raw_v, float):
            if not math.isfinite(raw_v):
                raise ValueError(f"ruling_attributes[{k!r}] must be a finite number")
            clean[k] = raw_v
        elif isinstance(raw_v, str):
            if len(raw_v) > MAX_RULING_ATTRIBUTE_STR_LEN:
                raise ValueError(
                    f"ruling_attributes[{k!r}] exceeds max length {MAX_RULING_ATTRIBUTE_STR_LEN}"
                )
            clean[k] = raw_v
        else:
            raise ValueError(
                f"ruling_attributes[{k!r}] must be a primitive (string, number, boolean, or null)"
            )
    return clean


@dataclass(frozen=True)
class IssueEnvelope:
    code: str
    severity: str
    ref: str | None
    clean_message: str
    frames_span: tuple[int, int] | None = None
    params: dict[str, str] = field(default_factory=dict)

    @classmethod
    def parse(cls, raw_message: str | None) -> IssueEnvelope | None:
        if not raw_message:
            return None
        stripped = raw_message.strip()
        m = ISSUE_PREFIX_RE.match(stripped)
        if not m:
            return None
        code = m.group("code").upper()
        severity = m.group("severity").lower()
        ref = m.group("ref")
        body = stripped[m.end():].strip()
        span = parse_frames_tag(body)
        if span:
            body = FRAMES_TAG_RE.sub("", body).strip()
        params = parse_params_tag(body)
        if params:
            body = PARAMS_TAG_RE.sub("", body).strip()
        return cls(
            code=code,
            severity=severity,
            ref=ref,
            clean_message=body,
            frames_span=span,
            params=params,
        )

    def format(self) -> str:
        ref_tag = f"[REF:{self.ref}]" if self.ref else ""
        params_tag = format_params_tag(self.params)
        span_tag = f" [FRAMES:{self.frames_span[0]}-{self.frames_span[1]}]" if self.frames_span else ""
        return f"[{self.code}][{self.severity}]{ref_tag} {self.clean_message}{params_tag}{span_tag}".strip()


def decode_3d_binding(position: Sequence[float] | None) -> tuple[int | None, int | None]:
    """Decodes mutually exclusive (track_id, shape_id) from 16-element position vector without raising."""
    if position is None:
        return (None, None)
    try:
        vals = list(position)
    except TypeError:
        return (None, None)
    if len(vals) != 16:
        return (None, None)
    for v in vals:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
            return (None, None)
    if any(vals[i] != 0 for i in range(PADDING_START, 16)):
        return (None, None)

    def _read_slot(v: float) -> int | None:
        if v <= 0 or not float(v).is_integer():
            return None
        iv = int(v)
        return iv - 1 if iv <= MAX_SAFE_INT else None

    tid = _read_slot(vals[TRACK_ID_SLOT])
    sid = _read_slot(vals[SHAPE_ID_SLOT])
    if tid is not None and sid is not None:
        return (None, None)
    return (tid, sid)


def encode_3d_position(
    pose_9dof: Sequence[float] | None,
    *,
    track_id: int | None = None,
    shape_id: int | None = None,
) -> list[float]:
    """Encodes a 16-element float array with bounding cuboid coordinates and safe slot IDs."""
    pos = [0.0] * 16
    if pose_9dof:
        for idx, raw_v in enumerate(pose_9dof[:9]):
            try:
                fv = float(raw_v)
            except (TypeError, ValueError):
                fv = 0.0
            pos[idx] = round(fv, 4) if math.isfinite(fv) else 0.0
    if isinstance(track_id, int) and not isinstance(track_id, bool) and 0 <= track_id < MAX_SAFE_INT:
        pos[TRACK_ID_SLOT] = float(track_id + 1)
    elif isinstance(shape_id, int) and not isinstance(shape_id, bool) and 0 <= shape_id < MAX_SAFE_INT:
        pos[SHAPE_ID_SLOT] = float(shape_id + 1)
    return pos
