# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

import math
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from cvat_ext.issue_category import _extract_issue_id, _is_orm_model, _should_use_db, ensure_issue_category_meta


def normalize_sub_defect_code(raw: str | None) -> str:
    return str(raw or "").strip().upper()


def map_to_primary_category(code: str | None) -> str:
    up = normalize_sub_defect_code(code)
    if up in ("E1", "E2", "E3", "E4", "E5", "E6"):
        return up
    if up.startswith("EXI-"):
        return "E1"
    if up in ("CLS-ATTR",):
        return "E4"
    if up.startswith("CLS-"):
        return "E2"
    if up.startswith(("GEO-", "LOC-", "ROT-")):
        return "E3"
    if up.startswith("ATT-"):
        return "E4"
    if up.startswith("LOG-"):
        return "E5"
    if up.startswith("TRK-"):
        return "E6"
    return ""

_PREC_ID_COUNTER = 1
_MOCK_PRECEDENTS: dict[int, dict[str, Any]] = {}
_MOCK_ISSUE_PREC_LINKS: dict[int, dict[str, Any]] = {}

_TAG_KEYWORD_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("occluded", ("occlud", "blocked", "hidden", "partial")),
    ("sparse_points", ("sparse", "few points", "low points", "weak return")),
    ("trailer", ("trailer", "semi", "articulated", "hitch")),
    ("edge_of_range", ("edge of range", "far", "distant", "long range", "boundary")),
    ("truncated", ("truncat", "cutoff", "cut off", "clipped")),
    ("ground_clip", ("ground", "z-min", "sunk", "floating", "curb")),
    ("flipped_heading", ("flip", "180", "reverse", "backward", "yaw", "heading")),
    ("heavy_noise", ("noise", "clutter", "scatter", "rain", "spray", "ghost")),
    ("multi_object_overlap", ("overlap", "adjacent", "tight", "parked row")),
)

_PREC_TAG_RE = re.compile(r"\[PRECEDENT:([A-Za-z0-9_-]+)\]", re.IGNORECASE)


def clear_precedent_mock_store() -> None:
    global _PREC_ID_COUNTER
    _PREC_ID_COUNTER = 1
    _MOCK_PRECEDENTS.clear()
    _MOCK_ISSUE_PREC_LINKS.clear()


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_tag(raw: Any) -> str:
    txt = str(raw or "").strip().lower()
    txt = re.sub(r"[^a-z0-9]+", "_", txt).strip("_")
    return txt[:48]


def extract_situation_tags(
    *,
    label: str | None = None,
    occluded: bool | None = None,
    points_count: int | float | None = None,
    range_m: float | None = None,
    text: str | None = None,
    extra_tags: list[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """Derives normalized situation tags from object telemetry, labels, text, and explicit tags."""
    seen: list[str] = []

    def _add(val: str) -> None:
        norm = _normalize_tag(val)
        if norm and norm not in seen:
            seen.append(norm)

    if extra_tags:
        for t in extra_tags:
            _add(str(t))
    if occluded is True:
        _add("occluded")
    if isinstance(points_count, (int, float)) and not isinstance(points_count, bool) and points_count < 15:
        _add("sparse_points")
    if isinstance(range_m, (int, float)) and not isinstance(range_m, bool) and range_m >= 50.0:
        _add("edge_of_range")
    if label:
        _add(label)

    hay = str(text or "").lower()
    if hay:
        for tag, needles in _TAG_KEYWORD_MAP:
            if any(n in hay for n in needles):
                _add(tag)

    return seen


def extract_precedent_code_from_text(text: str | None) -> str | None:
    if not text:
        return None
    m = _PREC_TAG_RE.search(str(text))
    return m.group(1).upper() if m else None


def serialize_precedent(obj: Any) -> dict[str, Any]:
    if isinstance(obj, dict):
        return {
            "id": int(obj["id"]),
            "code": str(obj.get("code") or f"PREC-{int(obj['id']):04d}"),
            "task_id": obj.get("task_id"),
            "source_issue_id": obj.get("source_issue_id"),
            "defect_code": str(obj.get("defect_code") or ""),
            "object_label": str(obj.get("object_label") or ""),
            "situation_tags": [str(t) for t in (obj.get("situation_tags") or []) if str(t).strip()],
            "decision": str(obj.get("decision") or ""),
            "guideline_rule": str(obj.get("guideline_rule") or ""),
            "before_after_example": dict(obj.get("before_after_example") or {}),
            "decided_by": obj.get("decided_by") or None,
            "decided_at": obj.get("decided_at") or None,
            "citation_count": int(obj.get("citation_count") or 0),
            "conflict_group": str(obj.get("conflict_group") or ""),
            "is_active": bool(obj.get("is_active", True)),
        }

    decided_by = None
    try:
        u = getattr(obj, "decided_by", None)
        if u is not None:
            decided_by = str(getattr(u, "username", "") or "") or None
    except Exception:
        decided_by = None

    dt = getattr(obj, "decided_at", None) or getattr(obj, "created_at", None)
    return {
        "id": int(obj.id),
        "code": str(obj.code),
        "task_id": getattr(obj, "task_id", None),
        "source_issue_id": getattr(obj, "source_issue_id", None),
        "defect_code": str(getattr(obj, "defect_code", "") or ""),
        "object_label": str(getattr(obj, "object_label", "") or ""),
        "situation_tags": [str(t) for t in (getattr(obj, "situation_tags", None) or []) if str(t).strip()],
        "decision": str(getattr(obj, "decision", "") or ""),
        "guideline_rule": str(getattr(obj, "guideline_rule", "") or ""),
        "before_after_example": dict(getattr(obj, "before_after_example", None) or {}),
        "decided_by": decided_by,
        "decided_at": dt.isoformat() if hasattr(dt, "isoformat") else (str(dt) if dt else None),
        "citation_count": int(getattr(obj, "citation_count", 0) or 0),
        "conflict_group": str(getattr(obj, "conflict_group", "") or ""),
        "is_active": bool(getattr(obj, "is_active", True)),
    }


def _db_available() -> bool:
    try:
        from django.db import connection
        from cvat_ext.models import RulingPrecedent

        return RulingPrecedent._meta.db_table in connection.introspection.table_names()
    except Exception:
        return False


def create_or_update_precedent(
    *,
    code: str | None = None,
    task_id: int | None = None,
    source_issue: Any = None,
    defect_code: str = "",
    object_label: str = "",
    situation_tags: list[str] | tuple[str, ...] | None = None,
    decision: str = "",
    guideline_rule: str = "",
    before_after_example: dict[str, Any] | None = None,
    decided_by: Any = None,
    decided_at: datetime | None = None,
    conflict_group: str = "",
    is_active: bool = True,
    use_db: bool | None = None,
) -> dict[str, Any]:
    global _PREC_ID_COUNTER

    norm_code = (normalize_sub_defect_code(defect_code) or str(defect_code or "").strip().upper())[:24]
    norm_label = str(object_label or "").strip()[:64]
    clean_conflict = str(conflict_group or "").strip()[:64]
    norm_tags = extract_situation_tags(
        label=None,
        text=f"{decision} {guideline_rule}",
        extra_tags=list(situation_tags or []),
    )
    clean_example = dict(before_after_example or {})
    decided_dt = decided_at or _now_utc()
    src_issue_id = _extract_issue_id(source_issue)
    should_db = _db_available() if use_db is None else bool(use_db)

    if should_db and (source_issue is None or _is_orm_model(source_issue) or isinstance(source_issue, int)):
        from django.db import IntegrityError, transaction
        from cvat_ext.models import RulingPrecedent

        req_code = str(code or "").strip().upper()[:32]
        user_obj = decided_by if (_is_orm_model(decided_by) and getattr(decided_by, "id", None)) else None

        for attempt in range(5):
            with transaction.atomic():
                existing = None
                if req_code:
                    existing = RulingPrecedent.objects.select_for_update().filter(code=req_code).first()
                if existing is None and src_issue_id is not None:
                    existing = RulingPrecedent.objects.select_for_update().filter(source_issue_id=int(src_issue_id)).first()

                if existing is not None:
                    existing.task_id = int(task_id) if task_id is not None else existing.task_id
                    existing.defect_code = (norm_code or existing.defect_code)[:24]
                    existing.object_label = (norm_label or existing.object_label)[:64]
                    existing.situation_tags = norm_tags or existing.situation_tags
                    existing.decision = str(decision or "").strip() or existing.decision
                    existing.guideline_rule = str(guideline_rule or "").strip() or existing.guideline_rule
                    if clean_example:
                        existing.before_after_example = clean_example
                    if user_obj is not None:
                        existing.decided_by = user_obj
                    existing.decided_at = decided_dt
                    if conflict_group is not None:
                        existing.conflict_group = clean_conflict
                    existing.is_active = bool(is_active)
                    existing.save()
                    return serialize_precedent(existing)

                tmp_code = req_code
                if not tmp_code:
                    max_id = RulingPrecedent.objects.order_by("-id").values_list("id", flat=True).first() or 0
                    cand_id = int(max_id) + 1 + attempt
                    tmp_code = f"PREC-{cand_id:04d}"
                    while RulingPrecedent.objects.filter(code=tmp_code).exists():
                        cand_id += 1
                        tmp_code = f"PREC-{cand_id:04d}"
                try:
                    created = RulingPrecedent.objects.create(
                        code=tmp_code[:32],
                        task_id=int(task_id) if task_id is not None else None,
                        source_issue_id=int(src_issue_id) if src_issue_id is not None else None,
                        defect_code=norm_code,
                        object_label=norm_label,
                        situation_tags=norm_tags,
                        decision=str(decision or "").strip(),
                        guideline_rule=str(guideline_rule or "").strip(),
                        before_after_example=clean_example,
                        decided_by=user_obj,
                        decided_at=decided_dt,
                        conflict_group=clean_conflict,
                        is_active=bool(is_active),
                    )
                    return serialize_precedent(created)
                except IntegrityError:
                    if attempt >= 4:
                        raise

    # In-memory fallback for non-DB unit tests
    if code:
        up_code = str(code).strip().upper()
        for pid, row in _MOCK_PRECEDENTS.items():
            if row["code"] == up_code:
                row.update({
                    "defect_code": norm_code or row["defect_code"],
                    "object_label": norm_label or row["object_label"],
                    "situation_tags": norm_tags or row["situation_tags"],
                    "decision": str(decision or "").strip() or row["decision"],
                    "guideline_rule": str(guideline_rule or "").strip() or row["guideline_rule"],
                    "before_after_example": clean_example or row["before_after_example"],
                    "conflict_group": str(conflict_group or "").strip(),
                    "is_active": bool(is_active),
                })
                return serialize_precedent(row)

    pid = _PREC_ID_COUNTER
    _PREC_ID_COUNTER += 1
    assigned_code = str(code or "").strip().upper() or f"PREC-{pid:04d}"
    decided_by_name = (
        str(getattr(decided_by, "username", None) or decided_by or "").strip() or None
    )
    row = {
        "id": pid,
        "code": assigned_code,
        "task_id": int(task_id) if task_id is not None else None,
        "source_issue_id": int(src_issue_id) if src_issue_id is not None else None,
        "defect_code": norm_code,
        "object_label": norm_label,
        "situation_tags": norm_tags,
        "decision": str(decision or "").strip(),
        "guideline_rule": str(guideline_rule or "").strip(),
        "before_after_example": clean_example,
        "decided_by": decided_by_name,
        "decided_at": decided_dt.isoformat(),
        "citation_count": 0,
        "conflict_group": str(conflict_group or "").strip(),
        "is_active": bool(is_active),
    }
    _MOCK_PRECEDENTS[pid] = row
    return serialize_precedent(row)


def list_precedents(*, task_id: int | None = None, include_inactive: bool = False) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if _db_available():
        from cvat_ext.models import RulingPrecedent

        qs = RulingPrecedent.objects.select_related("decided_by")
        if not include_inactive:
            qs = qs.filter(is_active=True)
        if task_id is not None:
            from django.db.models import Q

            qs = qs.filter(Q(task_id=int(task_id)) | Q(task_id__isnull=True))
        for obj in qs.order_by("-citation_count", "-updated_at", "-id"):
            rows.append(serialize_precedent(obj))
    else:
        for row in _MOCK_PRECEDENTS.values():
            if not include_inactive and not row.get("is_active", True):
                continue
            if task_id is not None and row.get("task_id") not in (None, int(task_id)):
                continue
            rows.append(serialize_precedent(row))
    return rows


def match_precedents(
    *,
    defect_code: str | None = None,
    label: str | None = None,
    situation_tags: list[str] | tuple[str, ...] | None = None,
    query: str | None = None,
    task_id: int | None = None,
    limit: int = 3,
    min_score: float = 20.0,
    candidates: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Scores active precedents against issue context and returns the top-K matches."""
    pool = candidates if candidates is not None else list_precedents(task_id=task_id)
    req_sub = normalize_sub_defect_code(defect_code) or str(defect_code or "").strip().upper()
    req_cat = map_to_primary_category(req_sub) if req_sub else ""
    req_label = str(label or "").strip().lower()
    req_tags = set(
        extract_situation_tags(
            label=None,
            text=query,
            extra_tags=list(situation_tags or []),
        )
    )
    query_tokens = {
        tok
        for tok in re.split(r"[^a-z0-9]+", str(query or "").lower())
        if len(tok) >= 3
    }

    scored: list[dict[str, Any]] = []
    for raw in pool:
        prec = serialize_precedent(raw) if not isinstance(raw, dict) else dict(raw)
        if not prec.get("is_active", True):
            continue

        score = 0.0
        reasons: list[str] = []
        p_sub = normalize_sub_defect_code(prec.get("defect_code")) or str(prec.get("defect_code") or "").strip().upper()
        p_cat = map_to_primary_category(p_sub) if p_sub else ""

        if req_sub and p_sub:
            if req_sub == p_sub:
                score += 50.0
                reasons.append(f"defect={p_sub}")
            elif req_cat and p_cat and req_cat == p_cat:
                score += 24.0
                reasons.append(f"category={p_cat}")
            else:
                # Explicitly different defect code shouldn't rank high on tag overlap alone
                score -= 10.0

        p_label = str(prec.get("object_label") or "").strip().lower()
        if req_label:
            if p_label == req_label:
                score += 22.0
                reasons.append(f"label={prec.get('object_label')}")
            elif not p_label:
                score += 5.0
            else:
                score -= 5.0

        p_tags = {_normalize_tag(t) for t in (prec.get("situation_tags") or []) if _normalize_tag(t)}
        matched_tags = sorted(req_tags & p_tags)
        if req_tags and p_tags and matched_tags:
            jaccard = len(matched_tags) / max(1, len(req_tags | p_tags))
            score += round(20.0 * jaccard + min(18.0, 6.0 * len(matched_tags)), 2)
            reasons.extend(f"tag:{t}" for t in matched_tags[:3])

        if query_tokens:
            hay_tokens = {
                tok
                for tok in re.split(
                    r"[^a-z0-9]+",
                    " ".join(
                        [
                            str(prec.get("decision") or ""),
                            str(prec.get("guideline_rule") or ""),
                            " ".join(sorted(p_tags)),
                            str(prec.get("object_label") or ""),
                        ]
                    ).lower(),
                )
                if len(tok) >= 3
            }
            text_overlap = query_tokens & hay_tokens
            if text_overlap:
                score += min(18.0, round(18.0 * (len(text_overlap) / max(1, len(query_tokens))), 2))

        if task_id is not None and prec.get("task_id") == int(task_id):
            score += 8.0
        elif prec.get("task_id") is None:
            score += 3.0

        citations = int(prec.get("citation_count") or 0)
        score += min(4.0, math.log1p(citations) * 1.2)

        if score >= float(min_score):
            item = dict(prec)
            item["match_score"] = round(score, 2)
            item["matched_tags"] = matched_tags
            item["match_reasons"] = reasons
            scored.append(item)

    scored.sort(key=lambda r: (-float(r["match_score"]), -int(r.get("citation_count") or 0), -int(r["id"])))
    return scored[: max(1, int(limit))]


def get_issue_precedent_info(issue_or_id: Any) -> dict[str, Any]:
    issue_id = _extract_issue_id(issue_or_id)
    if issue_id is None:
        return {"cited_precedent": None, "precedent_match_status": ""}

    if _should_use_db(issue_or_id, issue_id) and _db_available():
        from cvat_ext.models import IssueCategoryMeta

        meta = (
            IssueCategoryMeta.objects.select_related("cited_precedent", "cited_precedent__decided_by")
            .filter(issue_id=int(issue_id))
            .first()
        )
        if meta is None:
            return {"cited_precedent": None, "precedent_match_status": ""}
        prec = serialize_precedent(meta.cited_precedent) if meta.cited_precedent_id and meta.cited_precedent else None
        return {
            "cited_precedent": prec,
            "precedent_match_status": str(meta.precedent_match_status or ""),
        }

    link = _MOCK_ISSUE_PREC_LINKS.get(int(issue_id))
    if not link:
        return {"cited_precedent": None, "precedent_match_status": ""}
    pid = link.get("cited_precedent_id")
    prec = serialize_precedent(_MOCK_PRECEDENTS[pid]) if pid and pid in _MOCK_PRECEDENTS else None
    return {
        "cited_precedent": prec,
        "precedent_match_status": str(link.get("precedent_match_status") or ""),
    }


def _find_precedent(precedent_id_or_code: int | str) -> Any:
    raw = str(precedent_id_or_code or "").strip()
    if not raw:
        return None
    if _db_available():
        from cvat_ext.models import RulingPrecedent

        if raw.isdigit():
            return RulingPrecedent.objects.select_related("decided_by").filter(id=int(raw)).first()
        return RulingPrecedent.objects.select_related("decided_by").filter(code=raw.upper()).first()
    if raw.isdigit() and int(raw) in _MOCK_PRECEDENTS:
        return _MOCK_PRECEDENTS[int(raw)]
    up = raw.upper()
    for row in _MOCK_PRECEDENTS.values():
        if row["code"] == up:
            return row
    return None


def attach_precedent_to_issue(
    issue_or_id: Any,
    precedent_id_or_code: int | str,
    *,
    match_status: str = "matched",
    actor: Any = None,
) -> dict[str, Any] | None:
    issue_id = _extract_issue_id(issue_or_id)
    if issue_id is None:
        return None

    prec_obj = _find_precedent(precedent_id_or_code)
    if prec_obj is None:
        return None

    if _should_use_db(issue_or_id, issue_id) and _db_available() and not isinstance(prec_obj, dict):
        from django.db.models import F
        from cvat_ext.models import IssueCategoryMeta, RulingPrecedent

        ensure_issue_category_meta(issue_or_id)
        meta = IssueCategoryMeta.objects.filter(issue_id=int(issue_id)).first()
        if meta is None:
            return None
        prev_prec_id = meta.cited_precedent_id
        if prev_prec_id == prec_obj.id:
            if meta.precedent_match_status != match_status:
                meta.precedent_match_status = match_status
                meta.save(update_fields=["precedent_match_status", "updated_at"])
            return serialize_precedent(prec_obj)
        if prev_prec_id is not None:
            RulingPrecedent.objects.filter(id=prev_prec_id, citation_count__gt=0).update(
                citation_count=F("citation_count") - 1
            )
        RulingPrecedent.objects.filter(id=prec_obj.id).update(citation_count=F("citation_count") + 1)
        meta.cited_precedent = prec_obj
        meta.precedent_match_status = match_status
        meta.save(update_fields=["cited_precedent", "precedent_match_status", "updated_at"])
        prec_obj.refresh_from_db()
        return serialize_precedent(prec_obj)

    if isinstance(prec_obj, dict):
        prev_link = _MOCK_ISSUE_PREC_LINKS.get(int(issue_id)) or {}
        prev_pid = prev_link.get("cited_precedent_id")
        if prev_pid != prec_obj["id"]:
            if prev_pid and prev_pid in _MOCK_PRECEDENTS:
                _MOCK_PRECEDENTS[prev_pid]["citation_count"] = max(
                    0, int(_MOCK_PRECEDENTS[prev_pid].get("citation_count", 0)) - 1
                )
            prec_obj["citation_count"] = int(prec_obj.get("citation_count", 0)) + 1
        _MOCK_ISSUE_PREC_LINKS[int(issue_id)] = {
            "cited_precedent_id": prec_obj["id"],
            "precedent_match_status": match_status,
        }
        return serialize_precedent(prec_obj)
    return None


def mark_issue_unmatched_precedent(issue_or_id: Any) -> str:
    issue_id = _extract_issue_id(issue_or_id)
    if issue_id is None:
        return ""
    if _should_use_db(issue_or_id, issue_id) and _db_available():
        from cvat_ext.models import IssueCategoryMeta

        ensure_issue_category_meta(issue_or_id)
        IssueCategoryMeta.objects.filter(issue_id=int(issue_id)).update(precedent_match_status="unmatched_escalated")
        return "unmatched_escalated"
    prev = _MOCK_ISSUE_PREC_LINKS.get(int(issue_id)) or {}
    prev["precedent_match_status"] = "unmatched_escalated"
    _MOCK_ISSUE_PREC_LINKS[int(issue_id)] = prev
    return "unmatched_escalated"


def promote_issue_ruling_to_precedent(
    issue_or_id: Any,
    *,
    task_id: int | None = None,
    defect_code: str = "",
    object_label: str = "",
    situation_tags: list[str] | tuple[str, ...] | None = None,
    ruling_label: str = "",
    ruling_note: str = "",
    guideline_rule: str = "",
    before_after_example: dict[str, Any] | None = None,
    decided_by: Any = None,
) -> dict[str, Any] | None:
    """Turns an adjudicated ruling or unmatched escalation into a structured reusable precedent."""
    decision_text = f'Label="{ruling_label}"' if ruling_label else ""
    if ruling_note:
        decision_text = f"{decision_text}: {ruling_note}".strip(": ")
    if not decision_text:
        return None

    created = create_or_update_precedent(
        task_id=task_id,
        source_issue=issue_or_id,
        defect_code=defect_code,
        object_label=object_label,
        situation_tags=situation_tags,
        decision=decision_text,
        guideline_rule=guideline_rule or ruling_note,
        before_after_example=before_after_example,
        decided_by=decided_by,
        use_db=bool(_should_use_db(issue_or_id, _extract_issue_id(issue_or_id)) and _db_available()),
    )
    attach_precedent_to_issue(issue_or_id, created["id"], match_status="created_new", actor=decided_by)
    return created


def detect_precedent_conflicts(precedents: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Detects precedents that share defect_code + tags/label yet point toward opposing calls."""
    rows = precedents if precedents is not None else list_precedents()
    conflicts: list[dict[str, Any]] = []
    seen_pairs: set[tuple[int, int]] = set()

    # 1. Explicit conflict groups first
    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in rows:
        cg = str(p.get("conflict_group") or "").strip()
        if cg:
            by_group[cg].append(p)
    for cg, members in by_group.items():
        if len(members) >= 2:
            for i in range(len(members)):
                for j in range(i + 1, len(members)):
                    a, b = members[i], members[j]
                    pair = (min(int(a["id"]), int(b["id"])), max(int(a["id"]), int(b["id"])))
                    if pair in seen_pairs:
                        continue
                    seen_pairs.add(pair)
                    conflicts.append({
                        "reason": f"conflict_group:{cg}",
                        "defect_code": a.get("defect_code") or b.get("defect_code") or "",
                        "shared_tags": sorted(set(a.get("situation_tags") or []) & set(b.get("situation_tags") or [])),
                        "precedents": [
                            {"id": a["id"], "code": a["code"], "decision": a["decision"]},
                            {"id": b["id"], "code": b["code"], "decision": b["decision"]},
                        ],
                    })

    # 2. Implicit opposite calls on overlapping tags
    for i in range(len(rows)):
        a = rows[i]
        a_sub = normalize_sub_defect_code(a.get("defect_code")) or str(a.get("defect_code") or "").upper()
        a_tags = set(a.get("situation_tags") or [])
        a_dec = str(a.get("decision") or "").strip().lower()
        for j in range(i + 1, len(rows)):
            b = rows[j]
            pair = (min(int(a["id"]), int(b["id"])), max(int(a["id"]), int(b["id"])))
            if pair in seen_pairs:
                continue
            b_sub = normalize_sub_defect_code(b.get("defect_code")) or str(b.get("defect_code") or "").upper()
            if not a_sub or a_sub != b_sub:
                continue
            a_lbl = str(a.get("object_label") or "").strip().lower()
            b_lbl = str(b.get("object_label") or "").strip().lower()
            if a_lbl and b_lbl and a_lbl != b_lbl:
                continue
            shared_tags = sorted(a_tags & set(b.get("situation_tags") or []))
            if not shared_tags:
                continue
            b_dec = str(b.get("decision") or "").strip().lower()
            if not a_dec or not b_dec or a_dec == b_dec:
                continue
            seen_pairs.add(pair)
            conflicts.append({
                "reason": "overlapping_tags_divergent_decision",
                "defect_code": a_sub,
                "shared_tags": shared_tags,
                "precedents": [
                    {"id": a["id"], "code": a["code"], "decision": a["decision"]},
                    {"id": b["id"], "code": b["code"], "decision": b["decision"]},
                ],
            })
    return conflicts


def compute_precedent_metrics(
    *,
    task_id: int | None = None,
    issue_rows: list[dict[str, Any]] | None = None,
    precedents: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Summarizes citation counts, conflicts, and cited-vs-uncited reopen/repeat rates."""
    prec_list = precedents if precedents is not None else list_precedents(task_id=task_id)
    conflicts = detect_precedent_conflicts(prec_list)

    cited_total = 0
    cited_reopened = 0
    uncited_total = 0
    uncited_reopened = 0
    unmatched_escalated_count = 0
    per_prec_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"issues": 0, "reopened": 0})
    per_code_before_after: dict[str, dict[str, int]] = defaultdict(
        lambda: {"uncited": 0, "uncited_reopened": 0, "cited": 0, "cited_reopened": 0}
    )

    for row in issue_rows or []:
        code = str(row.get("defect_code") or "UNSPECIFIED")
        reopened = bool(row.get("is_reopened", False))
        match_status = str(row.get("precedent_match_status") or "")
        prec_code = str(row.get("cited_precedent_code") or "")
        if match_status == "unmatched_escalated":
            unmatched_escalated_count += 1
        if prec_code:
            cited_total += 1
            if reopened:
                cited_reopened += 1
            per_prec_stats[prec_code]["issues"] += 1
            if reopened:
                per_prec_stats[prec_code]["reopened"] += 1
            per_code_before_after[code]["cited"] += 1
            if reopened:
                per_code_before_after[code]["cited_reopened"] += 1
        else:
            uncited_total += 1
            if reopened:
                uncited_reopened += 1
            per_code_before_after[code]["uncited"] += 1
            if reopened:
                per_code_before_after[code]["uncited_reopened"] += 1

    top_cited = []
    for p in sorted(prec_list, key=lambda r: (-int(r.get("citation_count") or 0), -int(r["id"])))[:10]:
        pcode = str(p["code"])
        st = per_prec_stats.get(pcode, {"issues": 0, "reopened": 0})
        top_cited.append({
            **p,
            "observed_issues": st["issues"],
            "reopen_rate": round(st["reopened"] / st["issues"], 4) if st["issues"] > 0 else None,
        })

    by_defect_code = []
    for code, bucket in sorted(per_code_before_after.items()):
        by_defect_code.append({
            "defect_code": code,
            "uncited_count": bucket["uncited"],
            "cited_count": bucket["cited"],
            "uncited_reopen_rate": round(bucket["uncited_reopened"] / bucket["uncited"], 4)
            if bucket["uncited"] > 0
            else None,
            "cited_reopen_rate": round(bucket["cited_reopened"] / bucket["cited"], 4) if bucket["cited"] > 0 else None,
        })

    return {
        "total_precedents": len(prec_list),
        "cited_issues_count": cited_total,
        "uncited_issues_count": uncited_total,
        "cited_reopen_rate": round(cited_reopened / cited_total, 4) if cited_total > 0 else None,
        "uncited_reopen_rate": round(uncited_reopened / uncited_total, 4) if uncited_total > 0 else None,
        "unmatched_escalated_count": unmatched_escalated_count,
        "conflicts_count": len(conflicts),
        "conflicts": conflicts[:20],
        "top_cited": top_cited,
        "by_defect_code": by_defect_code,
    }
