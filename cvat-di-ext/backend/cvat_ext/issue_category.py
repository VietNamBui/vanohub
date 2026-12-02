# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Persistent issue categorization (`prelabel` vs `human_qc`) and false-positive dismissal
audit storage backed by `IssueCategoryMeta` in Postgres, with in-memory fallback for DB-less tests.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django.db import models as django_models
from django.utils import timezone

from cvat_ext.issue_domain import ISSUE_PREFIX_RE, PRELABEL_FP_MARKER, parse_params_tag

VALID_CATEGORIES = ("prelabel", "human_qc")
VALID_SOURCES = ("preqc", "preqc_external", "auto", "manual", "clarification")

_MOCK_ISSUE_META: dict[int, dict[str, Any]] = {}


def _is_orm_model(obj: Any) -> bool:
    return isinstance(obj, django_models.Model)


def _should_use_db(issue_or_id: Any, issue_id: int | None) -> bool:
    if issue_id is None:
        return False
    if not isinstance(issue_or_id, int) and not _is_orm_model(issue_or_id):
        return False
    return _db_issue_exists(issue_id)


def clear_issue_category_cache() -> None:
    _MOCK_ISSUE_META.clear()


def _extract_issue_id(issue_or_id: Any) -> int | None:
    if isinstance(issue_or_id, int) and not isinstance(issue_or_id, bool) and issue_or_id > 0:
        return int(issue_or_id)
    raw = getattr(issue_or_id, "id", None)
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return int(raw)
    return None


def _read_issue_comments_and_first_msg(issue: Any, explicit_first_msg: str | None = None) -> tuple[list[Any], str]:
    comments: list[Any] = []
    comments_rel = getattr(issue, "comments", None)
    if comments_rel is not None:
        if hasattr(comments_rel, "all"):
            try:
                comments = sorted(list(comments_rel.all()), key=lambda c: getattr(c, "id", 0) or 0)
            except Exception:
                comments = []
        elif isinstance(comments_rel, Iterable):
            comments = sorted(list(comments_rel), key=lambda c: getattr(c, "id", 0) or 0)
    if explicit_first_msg is not None:
        return comments, explicit_first_msg
    if comments:
        return comments, str(getattr(comments[0], "message", "") or "")
    if hasattr(issue, "comments") and hasattr(issue.comments, "order_by"):
        try:
            first_c = issue.comments.order_by("id").first()
            if first_c is not None:
                return [], str(getattr(first_c, "message", "") or "")
        except Exception:
            pass
    return comments, ""


def infer_category_and_source(
    first_message: str | None,
    *,
    explicit_category: str | None = None,
    explicit_source: str | None = None,
) -> tuple[str, str, str, str]:
    """Returns `(category, source, defect_code, ref_key)` from an issue's first comment."""
    stripped = (first_message or "").strip()
    m = ISSUE_PREFIX_RE.match(stripped)
    code = (m.group("code") if m else "").upper()
    ref = (m.group("ref") if m and m.group("ref") else "").strip()
    params = parse_params_tag(stripped)
    sub_code = (params.get("sub_code") or "").strip().upper()
    eff_code = sub_code or code

    if explicit_category in VALID_CATEGORIES and explicit_source in VALID_SOURCES:
        return (explicit_category, explicit_source, eff_code, ref)

    if ref.startswith("preqc_external:") or explicit_source == "preqc_external":
        return ("prelabel", "preqc_external", eff_code, ref)
    if ref.startswith("preqc:") or explicit_source == "preqc":
        return ("prelabel", "preqc", eff_code, ref)
    if ref.startswith("auto:") or explicit_source == "auto":
        return ("prelabel", "auto", eff_code, ref)
    if ref and params.get("tool"):
        return ("prelabel", "preqc_external", eff_code, ref)
    if explicit_category == "prelabel":
        return ("prelabel", explicit_source if explicit_source in VALID_SOURCES else "preqc", eff_code, ref)

    if eff_code == "CLS-UNK" or "CLS-UNK" in stripped.upper():
        return ("human_qc", "clarification", eff_code or "CLS-UNK", ref)
    return ("human_qc", explicit_source if explicit_source in VALID_SOURCES else "manual", eff_code, ref)


def _db_issue_exists(issue_id: int | None) -> bool:
    if issue_id is None:
        return False
    try:
        from cvat.apps.engine import models as engine_models

        return bool(engine_models.Issue.objects.filter(id=int(issue_id)).exists())
    except Exception:
        return False


def _serialize_meta_model(meta_obj: Any) -> dict[str, Any]:
    dismissed_by_user = None
    try:
        fields_cache = getattr(getattr(meta_obj, "_state", None), "fields_cache", {}) or {}
        if "dismissed_by" in fields_cache:
            u = fields_cache["dismissed_by"]
            dismissed_by_user = str(getattr(u, "username", "")) if u is not None else None
        elif getattr(meta_obj, "dismissed_by_id", None):
            u = getattr(meta_obj, "dismissed_by", None)
            dismissed_by_user = str(getattr(u, "username", "")) if u is not None else None
    except Exception:
        dismissed_by_user = None

    prec_obj = None
    try:
        fields_cache = getattr(getattr(meta_obj, "_state", None), "fields_cache", {}) or {}
        if "cited_precedent" in fields_cache:
            prec_obj = fields_cache["cited_precedent"]
        elif getattr(meta_obj, "cited_precedent_id", None):
            prec_obj = getattr(meta_obj, "cited_precedent", None)
    except Exception:
        prec_obj = None

    dt_val = getattr(meta_obj, "dismissed_at", None)
    return {
        "category": str(meta_obj.category),
        "source": str(meta_obj.source),
        "defect_code": str(meta_obj.defect_code or ""),
        "ref_key": str(meta_obj.ref_key or ""),
        "cited_precedent_id": getattr(meta_obj, "cited_precedent_id", None),
        "cited_precedent_code": str(getattr(prec_obj, "code", "") or "") if prec_obj is not None else "",
        "cited_precedent_decision": str(getattr(prec_obj, "decision", "") or "") if prec_obj is not None else "",
        "cited_precedent_rule": str(getattr(prec_obj, "guideline_rule", "") or "") if prec_obj is not None else "",
        "precedent_match_status": str(getattr(meta_obj, "precedent_match_status", "") or ""),
        "is_dismissed_fp": bool(meta_obj.is_dismissed_fp),
        "dismissed_by_id": getattr(meta_obj, "dismissed_by_id", None),
        "dismissed_by": dismissed_by_user or None,
        "dismiss_reason": str(meta_obj.dismiss_reason or ""),
        "dismissed_at": dt_val.isoformat() if hasattr(dt_val, "isoformat") else (str(dt_val) if dt_val else None),
    }


def ensure_issue_category_meta(
    issue_or_id: Any,
    *,
    first_message: str | None = None,
    category: str | None = None,
    source: str | None = None,
    defect_code: str | None = None,
    ref_key: str | None = None,
) -> dict[str, Any]:
    """Creates or returns `IssueCategoryMeta` for `issue_or_id` without overwriting an existing promotion/dismissal."""
    issue_id = _extract_issue_id(issue_or_id)
    if first_message is None and not isinstance(issue_or_id, int):
        _, first_message = _read_issue_comments_and_first_msg(issue_or_id)
    cat, src, inf_code, inf_ref = infer_category_and_source(
        first_message,
        explicit_category=category,
        explicit_source=source,
    )
    eff_code = defect_code if defect_code is not None else inf_code
    eff_ref = ref_key if ref_key is not None else inf_ref

    if _should_use_db(issue_or_id, issue_id):
        from cvat_ext.models import IssueCategoryMeta

        meta_obj, created = IssueCategoryMeta.objects.select_related("dismissed_by").get_or_create(
            issue_id=issue_id,
            defaults={
                "category": cat,
                "source": src,
                "defect_code": eff_code[:32],
                "ref_key": eff_ref[:255],
            },
        )
        if not created and (category is not None or source is not None) and not meta_obj.is_dismissed_fp:
            # Explicit caller (`preqc.py` / `sync_job_auto_defects`) refines initial metadata if not yet promoted by QC reopen
            if meta_obj.dismissed_at is None:
                updates: list[str] = []
                if category in VALID_CATEGORIES and meta_obj.category != category:
                    meta_obj.category = category
                    updates.append("category")
                if source in VALID_SOURCES and meta_obj.source != source:
                    meta_obj.source = source
                    updates.append("source")
                if eff_code and not meta_obj.defect_code:
                    meta_obj.defect_code = eff_code[:32]
                    updates.append("defect_code")
                if eff_ref and not meta_obj.ref_key:
                    meta_obj.ref_key = eff_ref[:255]
                    updates.append("ref_key")
                if updates:
                    meta_obj.save(update_fields=[*updates, "updated_at"])
        return _serialize_meta_model(meta_obj)

    if issue_id is not None:
        cur = _MOCK_ISSUE_META.get(issue_id)
        if cur is None:
            cur = {
                "category": cat,
                "source": src,
                "defect_code": eff_code[:32],
                "ref_key": eff_ref[:255],
                "is_dismissed_fp": False,
                "dismissed_by_id": None,
                "dismissed_by": None,
                "dismiss_reason": "",
                "dismissed_at": None,
            }
            _MOCK_ISSUE_META[issue_id] = cur
        return dict(cur)

    return {
        "category": cat,
        "source": src,
        "defect_code": eff_code[:32],
        "ref_key": eff_ref[:255],
        "is_dismissed_fp": False,
        "dismissed_by_id": None,
        "dismissed_by": None,
        "dismiss_reason": "",
        "dismissed_at": None,
    }


def mark_issue_dismissed_fp(
    issue_or_id: Any,
    *,
    user: Any,
    reason: str = "",
    first_message: str | None = None,
) -> dict[str, Any]:
    """Marks a `prelabel` issue as dismissed false-positive with full audit attribution."""
    issue_id = _extract_issue_id(issue_or_id)
    now_dt = timezone.now()
    uid = getattr(user, "id", None)
    uid_int = int(uid) if isinstance(uid, int) and not isinstance(uid, bool) and uid > 0 else None
    uname = str(getattr(user, "username", "") or "") or (f"user_{uid_int}" if uid_int else "annotator")
    clean_reason = (reason or "").strip()

    if _should_use_db(issue_or_id, issue_id):
        from django.contrib.auth import get_user_model
        from cvat_ext.models import IssueCategoryMeta

        ensure_issue_category_meta(issue_or_id, first_message=first_message, category="prelabel")
        valid_uid = (
            uid_int
            if uid_int is not None and get_user_model().objects.filter(id=uid_int).exists()
            else None
        )
        meta_obj = IssueCategoryMeta.objects.select_related("dismissed_by").get(issue_id=issue_id)
        meta_obj.is_dismissed_fp = True
        meta_obj.dismissed_by_id = valid_uid
        meta_obj.dismiss_reason = clean_reason
        meta_obj.dismissed_at = now_dt
        meta_obj.save(
            update_fields=["is_dismissed_fp", "dismissed_by", "dismiss_reason", "dismissed_at", "updated_at"]
        )
        res = _serialize_meta_model(meta_obj)
        if not res["dismissed_by"] and uname:
            res["dismissed_by"] = uname
        return res

    base = ensure_issue_category_meta(issue_or_id, first_message=first_message, category="prelabel")
    base.update(
        {
            "is_dismissed_fp": True,
            "dismissed_by_id": uid_int,
            "dismissed_by": uname,
            "dismiss_reason": clean_reason,
            "dismissed_at": now_dt.isoformat(),
        }
    )
    if issue_id is not None:
        _MOCK_ISSUE_META[issue_id] = dict(base)
    return base


def revoke_issue_dismissed_fp_and_promote(issue_or_id: Any) -> dict[str, Any] | None:
    """When QC reopens a dismissed prelabel FP issue, clears `is_dismissed_fp` and promotes
    `category` to `human_qc` while preserving historical `dismissed_by` / `dismiss_reason` / `dismissed_at`."""
    issue_id = _extract_issue_id(issue_or_id)
    if issue_id is None:
        return None

    if _should_use_db(issue_or_id, issue_id):
        from cvat_ext.models import IssueCategoryMeta

        meta_obj = IssueCategoryMeta.objects.select_related("dismissed_by").filter(issue_id=issue_id).first()
        if meta_obj is not None and meta_obj.is_dismissed_fp:
            meta_obj.is_dismissed_fp = False
            meta_obj.category = "human_qc"
            meta_obj.source = "manual"
            meta_obj.save(update_fields=["is_dismissed_fp", "category", "source", "updated_at"])
            return _serialize_meta_model(meta_obj)
        return _serialize_meta_model(meta_obj) if meta_obj is not None else None

    cur = _MOCK_ISSUE_META.get(issue_id)
    if cur is not None and cur.get("is_dismissed_fp"):
        cur["is_dismissed_fp"] = False
        cur["category"] = "human_qc"
        cur["source"] = "manual"
        return dict(cur)
    return dict(cur) if cur is not None else None


def update_issue_category_on_qc_edit(
    issue_or_id: Any,
    *,
    first_message: str,
) -> dict[str, Any]:
    """Updates `IssueCategoryMeta` after a QC reviewer edits a defect's code/metadata,
    promoting prelabel/auto findings to `human_qc`."""
    issue_id = _extract_issue_id(issue_or_id)
    _, _, eff_code, ref = infer_category_and_source(first_message)
    src = "clarification" if eff_code in ("CLS-UNK", "CLS-UNCL") else "manual"
    params = parse_params_tag(first_message)
    vis = str(params.get("visibility") or "")[:24]
    unclear = str(params.get("unclear_aspect") or "")[:24]

    if _should_use_db(issue_or_id, issue_id):
        from cvat_ext.models import IssueCategoryMeta

        meta_obj, _ = IssueCategoryMeta.objects.select_related("dismissed_by").update_or_create(
            issue_id=int(issue_id),
            defaults={
                "category": "human_qc",
                "source": src,
                "defect_code": eff_code[:32],
                "ref_key": ref[:255],
                "is_dismissed_fp": False,
                "sensor_visibility": vis,
                "unclear_aspect": unclear,
            },
        )
        return _serialize_meta_model(meta_obj)

    if issue_id is not None:
        cur = _MOCK_ISSUE_META.setdefault(int(issue_id), {})
        cur.update(
            {
                "category": "human_qc",
                "source": src,
                "defect_code": eff_code[:32],
                "ref_key": ref[:255],
                "is_dismissed_fp": False,
                "dismissed_by_id": cur.get("dismissed_by_id"),
                "dismissed_by": cur.get("dismissed_by"),
                "dismiss_reason": cur.get("dismiss_reason", ""),
                "dismissed_at": cur.get("dismissed_at"),
                "sensor_visibility": vis,
                "unclear_aspect": unclear,
            }
        )
        return dict(cur)

    return {
        "category": "human_qc",
        "source": src,
        "defect_code": eff_code[:32],
        "ref_key": ref[:255],
        "is_dismissed_fp": False,
        "dismissed_by_id": None,
        "dismissed_by": None,
        "dismiss_reason": "",
        "dismissed_at": None,
    }


def get_issue_category_info(issue: Any, *, first_message: str | None = None) -> dict[str, Any]:
    """Reads category & FP dismissal metadata for `issue` (ORM or mock)."""
    issue_id = _extract_issue_id(issue)

    if _is_orm_model(issue) and issue_id is not None:
        try:
            fields_cache = getattr(getattr(issue, "_state", None), "fields_cache", {}) or {}
            if "qc_category_meta" in fields_cache and fields_cache["qc_category_meta"] is not None:
                return _serialize_meta_model(fields_cache["qc_category_meta"])
            from cvat_ext.models import IssueCategoryMeta

            meta_obj = IssueCategoryMeta.objects.select_related("dismissed_by").filter(issue_id=issue_id).first()
            if meta_obj is not None:
                return _serialize_meta_model(meta_obj)
        except Exception:
            pass

    if issue_id is not None and issue_id in _MOCK_ISSUE_META:
        return dict(_MOCK_ISSUE_META[issue_id])

    comments, inferred_first = _read_issue_comments_and_first_msg(issue, first_message)
    cat, src, code, ref = infer_category_and_source(inferred_first)
    is_fp = False
    fp_reason = ""
    fp_by = None
    if bool(getattr(issue, "resolved", False)) and comments:
        for c in reversed(comments):
            msg = str(getattr(c, "message", "") or "").lstrip()
            if msg.startswith(PRELABEL_FP_MARKER):
                is_fp = True
                fp_reason = msg[len(PRELABEL_FP_MARKER) :].strip()
                owner = getattr(c, "owner", None)
                fp_by = str(getattr(owner, "username", "") or "") or None
                break
            if msg.startswith("[REOPENED]"):
                break
    return {
        "category": cat,
        "source": src,
        "defect_code": code,
        "ref_key": ref,
        "is_dismissed_fp": is_fp,
        "dismissed_by_id": None,
        "dismissed_by": fp_by,
        "dismiss_reason": fp_reason,
        "dismissed_at": None,
    }


def get_job_issue_categories_map(job_id: int) -> dict[str, dict[str, Any]]:
    """Returns `{str(issue_id): IssueCategoryInfo}` for all issues on `job_id`, auto-backfilling
    `IssueCategoryMeta` rows for any pre-existing issues in Postgres."""
    out: dict[str, dict[str, Any]] = {}
    try:
        from django.db.models import Prefetch
        from cvat.apps.engine import models as engine_models
        from cvat_ext.models import IssueCategoryMeta

        comments_pf = Prefetch(
            "comments",
            queryset=engine_models.Comment.objects.select_related("owner").order_by("id"),
        )
        issues = list(
            engine_models.Issue.objects.filter(job_id=int(job_id))
            .select_related("qc_category_meta__dismissed_by", "qc_category_meta__cited_precedent")
            .prefetch_related(comments_pf)
        )
        for iss in issues:
            fields_cache = getattr(getattr(iss, "_state", None), "fields_cache", {}) or {}
            meta_obj = fields_cache.get("qc_category_meta")
            if meta_obj is None:
                comments = list(iss.comments.all())
                first_msg = str(comments[0].message if comments else "")
                cat, src, code, ref = infer_category_and_source(first_msg)
                meta_obj, _ = IssueCategoryMeta.objects.get_or_create(
                    issue_id=int(iss.id),
                    defaults={
                        "category": cat,
                        "source": src,
                        "defect_code": code[:32],
                        "ref_key": ref[:255],
                    },
                )
            out[str(int(iss.id))] = _serialize_meta_model(meta_obj)
        return out
    except Exception:
        return out


def sync_issue_qc_meta(
    issue_or_id: Any,
    *,
    lifecycle_status: str | None = None,
    is_disputed: bool | None = None,
    dispute_reason: str | None = None,
    resolution_basis: str | None = None,
    unclear_aspect: str | None = None,
    sensor_visibility: str | None = None,
    ruling_label: str | None = None,
    ruling_attributes: dict[str, Any] | None = None,
    ruling_note: str | None = None,
) -> None:
    """Persists structured QC lifecycle/dispute/ruling columns onto `IssueCategoryMeta` safely."""
    issue_id = _extract_issue_id(issue_or_id)
    if issue_id is None:
        return
    try:
        ensure_issue_category_meta(issue_or_id)
        if _should_use_db(issue_or_id, issue_id):
            from cvat_ext.models import IssueCategoryMeta

            meta_obj = IssueCategoryMeta.objects.filter(issue_id=int(issue_id)).first()
            if meta_obj is None:
                return
            updates: list[str] = []
            if lifecycle_status is not None and meta_obj.lifecycle_status != lifecycle_status[:24]:
                meta_obj.lifecycle_status = lifecycle_status[:24]
                updates.append("lifecycle_status")
            if is_disputed is not None and meta_obj.is_disputed != bool(is_disputed):
                meta_obj.is_disputed = bool(is_disputed)
                updates.append("is_disputed")
            if dispute_reason is not None and meta_obj.dispute_reason != str(dispute_reason):
                meta_obj.dispute_reason = str(dispute_reason)
                updates.append("dispute_reason")
            if resolution_basis is not None and meta_obj.resolution_basis != str(resolution_basis)[:24]:
                meta_obj.resolution_basis = str(resolution_basis)[:24]
                updates.append("resolution_basis")
            if unclear_aspect is not None and meta_obj.unclear_aspect != str(unclear_aspect)[:24]:
                meta_obj.unclear_aspect = str(unclear_aspect)[:24]
                updates.append("unclear_aspect")
            if sensor_visibility is not None and meta_obj.sensor_visibility != str(sensor_visibility)[:24]:
                meta_obj.sensor_visibility = str(sensor_visibility)[:24]
                updates.append("sensor_visibility")
            if ruling_label is not None and meta_obj.ruling_label != str(ruling_label)[:128]:
                meta_obj.ruling_label = str(ruling_label)[:128]
                updates.append("ruling_label")
            if ruling_attributes is not None and isinstance(ruling_attributes, dict):
                meta_obj.ruling_attributes = dict(ruling_attributes)
                updates.append("ruling_attributes")
            if ruling_note is not None and meta_obj.ruling_note != str(ruling_note):
                meta_obj.ruling_note = str(ruling_note)
                updates.append("ruling_note")
            if updates:
                meta_obj.save(update_fields=[*updates, "updated_at"])
            return

        cur = _MOCK_ISSUE_META.setdefault(int(issue_id), {})
        if lifecycle_status is not None:
            cur["lifecycle_status"] = str(lifecycle_status)[:24]
        if is_disputed is not None:
            cur["is_disputed"] = bool(is_disputed)
        if dispute_reason is not None:
            cur["dispute_reason"] = str(dispute_reason)
        if resolution_basis is not None:
            cur["resolution_basis"] = str(resolution_basis)[:24]
        if unclear_aspect is not None:
            cur["unclear_aspect"] = str(unclear_aspect)[:24]
        if sensor_visibility is not None:
            cur["sensor_visibility"] = str(sensor_visibility)[:24]
        if ruling_label is not None:
            cur["ruling_label"] = str(ruling_label)[:128]
        if ruling_attributes is not None and isinstance(ruling_attributes, dict):
            cur["ruling_attributes"] = dict(ruling_attributes)
        if ruling_note is not None:
            cur["ruling_note"] = str(ruling_note)
    except Exception:
        return
