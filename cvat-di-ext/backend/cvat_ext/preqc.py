# SPDX-License-Identifier: MIT
"""
preqc.py - Pre-labelling S0 baseline capture, pre-QC automated defect ingestion,
switch-case external tool dispatching, and FMT-* pipeline-hold verification.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from django.db import transaction

from cvat_ext.core_3d.checker_9dof import Finding9DOF, FindingComponent, FindingRoute
from cvat_ext.core_3d.error_taxonomy import (
    FINDING_TO_MATRIX_SYMBOL,
    FINDING_TO_TAXONOMY_CODE,
    ErrorTaxonomy,
    TaxonomyError,
    map_finding_to_taxonomy,
)
from cvat_ext.defect_matrix import (
    DEFAULT_THRESHOLDS,
    canonical_ref_key,
    evaluate_job_qc_rules,
    extract_message_defect_type,
    extract_violation_defect_type,
    plan_auto_issue_sync,
)
from cvat_ext.issue_category import ensure_issue_category_meta
from cvat_ext.issue_domain import (
    IssueEnvelope,
    decode_3d_binding,
    encode_3d_position,
    format_frames_tag,
    format_params_tag,
    parse_frames_tag,
)
from cvat_ext.issue_gate import (
    ISSUE_PREFIX,
    TaxonomyCode,
    get_configured_taxonomy,
    get_issue_resolution_status,
)
from cvat_ext.qc_event_log import append_qc_event
from cvat_ext.snapshots import capture, read_snapshot

logger = logging.getLogger(__name__)

VALID_PREQC_RUNNERS = frozenset({"demo", "builtin_script", "custom_tool", "external_findings"})

_SEVERITY_CANON = {
    "CRITICAL": "critical",
    "BLOCKER": "critical",
    "HIGH": "major",
    "MAJOR": "major",
    "WARNING": "major",
    "MEDIUM": "major",
    "LOW": "minor",
    "MINOR": "minor",
    "INFO": "minor",
}

_LEGACY_TO_CATEGORY = {
    "FMT": "FMT",
    "EXI": "E1",
    "CLS": "E2",
    "GEO": "E3",
    "TRK": "E4",
    "ATT": "E5",
    "SCH": "E5",
}


def _load_core_error_taxonomy() -> ErrorTaxonomy | None:
    try:
        return ErrorTaxonomy.load()
    except TaxonomyError as exc:
        logger.warning("Unable to load 3D error_taxonomy.json: %s", exc)
        return None


def normalize_finding_via_error_taxonomy(
    raw: Mapping[str, Any],
    error_taxonomy: ErrorTaxonomy | None,
) -> dict[str, Any]:
    """Normalizes a raw external/tool/script finding using ``core_3d.error_taxonomy``."""
    raw_type = str(raw.get("finding_type") or raw.get("sub_key") or "").strip().upper()
    raw_code = str(raw.get("code") or "").strip().upper()
    f0 = int(raw.get("frame", 0) or 0)
    raw_frames = [int(f) for f in (raw.get("frames") or [f0])] or [f0]
    f_lo, f_hi = min(raw_frames), max(raw_frames)
    tid = raw.get("track_id")
    sev_raw = str(raw.get("severity") or "").strip().upper()
    norm_sev = _SEVERITY_CANON.get(sev_raw, "major")

    mapped_code = raw_code
    mapped_sev = norm_sev
    matrix_symbol = FINDING_TO_MATRIX_SYMBOL.get(raw_type)

    if error_taxonomy is not None and raw_type and raw_type in FINDING_TO_TAXONOMY_CODE:
        try:
            comp_raw = str(raw.get("component") or "position").strip().lower()
            comp = FindingComponent(comp_raw) if comp_raw in {c.value for c in FindingComponent} else FindingComponent.POSITION
            synth = Finding9DOF(
                finding_id=str(raw.get("finding_id") or f"preqc_{raw_type.lower()}_{f0}"),
                track_id=tid if isinstance(tid, int) and not isinstance(tid, bool) else None,
                component=comp,
                rule_id=str(raw.get("rule_id") or "EXT"),
                finding_type=raw_type,
                severity=sev_raw or norm_sev.upper(),
                frames=(f_lo, f_hi),
                message=str(raw.get("message") or f"Pre-QC finding: {raw_type}"),
                measurements=dict(raw["measurements"]) if isinstance(raw.get("measurements"), Mapping) else {},
                thresholds=dict(raw["thresholds"]) if isinstance(raw.get("thresholds"), Mapping) else {},
                route=FindingRoute.REVIEWER,
                proposal=dict(raw["proposal"]) if isinstance(raw.get("proposal"), Mapping) else None,
            )
            mapped = map_finding_to_taxonomy(synth, error_taxonomy)
            mapped_code = str(raw_code or mapped.get("code") or "E5").strip().upper()
            mapped_sev = _SEVERITY_CANON.get(str(raw.get("severity") or mapped.get("severity") or "major").upper(), norm_sev)
        except TaxonomyError:
            pass

    if not mapped_code:
        mapped_code = FINDING_TO_TAXONOMY_CODE.get(raw_type, "E5")

    cat_prefix = mapped_code.split("-")[0]
    category = str(raw.get("category") or _LEGACY_TO_CATEGORY.get(cat_prefix, "E5")).strip().upper()
    sub_key = str(raw.get("sub_key") or (raw_type.lower() if raw_type else "external_check")).strip()
    target = str(raw.get("target") or (f"t{tid}" if tid is not None else f"f{f0}")).strip()
    ref_key = str(raw.get("ref_key") or f"preqc:{mapped_code}:{target}:{sub_key}")
    params = dict(raw["params"]) if isinstance(raw.get("params"), Mapping) else {}
    if raw_type and "finding_type" not in params:
        params["finding_type"] = raw_type
    if matrix_symbol and "matrix_symbol" not in params:
        params["matrix_symbol"] = matrix_symbol

    pos = list(raw.get("position") or [0.0] * 16)
    if len(pos) < 16:
        pos = pos + [0.0] * (16 - len(pos))

    return {
        "code": mapped_code,
        "legacy_code": str(raw.get("legacy_code") or mapped_code),
        "category": category,
        "severity": mapped_sev,
        "track_id": tid,
        "shape_id": raw.get("shape_id"),
        "frame": f0,
        "frames": raw_frames,
        "message": str(raw.get("message") or f"Pre-QC finding: {mapped_code}"),
        "ref_key": ref_key,
        "position": pos[:16],
        "params": params,
        "finding_type": raw_type or None,
        "matrix_symbol": matrix_symbol,
        "source": str(raw.get("source") or "preqc_external"),
        "proposal": raw.get("proposal"),
    }


def _enrich_violation_matrix_symbol(v: dict[str, Any], error_taxonomy: ErrorTaxonomy | None) -> dict[str, Any]:
    ft = str(v.get("finding_type") or "").strip().upper()
    if not ft and isinstance(v.get("params"), Mapping):
        ft = str(v["params"].get("finding_type") or "").strip().upper()
    if ft and "matrix_symbol" not in v and ft in FINDING_TO_MATRIX_SYMBOL:
        v["matrix_symbol"] = FINDING_TO_MATRIX_SYMBOL[ft]
    if error_taxonomy is not None and ft and ft in FINDING_TO_TAXONOMY_CODE and not v.get("code"):
        v["code"] = FINDING_TO_TAXONOMY_CODE[ft]
    return v


def build_preliminary_evaluation(
    violations: Sequence[Mapping[str, Any]],
    *,
    runner: str,
    gate_status: str,
    error_taxonomy: ErrorTaxonomy | None,
) -> dict[str, Any]:
    by_code: Counter[str] = Counter()
    by_category: Counter[str] = Counter()
    by_severity: Counter[str] = Counter({"critical": 0, "major": 0, "minor": 0})
    by_symbol: Counter[str] = Counter()

    for v in violations:
        code = str(v.get("code") or v.get("legacy_code") or "E5").strip().upper()
        sev = str(v.get("severity") or "major").strip().lower()
        cat = str(v.get("category") or code.split("-")[0]).strip().upper()
        sym = v.get("matrix_symbol") or FINDING_TO_MATRIX_SYMBOL.get(str(v.get("finding_type") or "").upper())
        by_code[code] += 1
        by_category[cat] += 1
        by_severity[sev if sev in by_severity else "major"] += 1
        if sym:
            by_symbol[str(sym)] += 1

    total = len(violations)
    if gate_status == "PIPELINE_HOLD":
        summary_vi = f"Tạm giữ Pipeline: phát hiện {by_category.get('FMT', 0) or total} lỗi định dạng/dữ liệu FMT nghiêm trọng"
    elif total > 0:
        summary_vi = f"Đánh giá sơ bộ Tiền QC: {total} cảnh báo prelabel ({by_severity['critical']} nghiêm trọng, {by_severity['major']} nặng, {by_severity['minor']} nhẹ)"
    else:
        summary_vi = "Đánh giá sơ bộ Tiền QC: Dữ liệu prelabel đạt chuẩn ban đầu"

    return {
        "runner": runner,
        "taxonomy_version": getattr(error_taxonomy, "version", "v1"),
        "gate_status": gate_status,
        "ready_for_human_annotation": gate_status != "PIPELINE_HOLD",
        "total_findings": total,
        "by_code": dict(sorted(by_code.items())),
        "by_category": dict(sorted(by_category.items())),
        "by_severity": dict(by_severity),
        "matrix_symbols": dict(sorted(by_symbol.items())),
        "summary_vi": summary_vi,
    }


def _dispatch_preqc_runner(
    job_id: int,
    job: Any,
    user: Any,
    *,
    runner: str,
    tool_slug: str | None = None,
    runtime_params: Mapping[str, Any] | None = None,
    external_findings: Sequence[Mapping[str, Any]] | None = None,
    error_taxonomy: ErrorTaxonomy | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Switch-case dispatcher connecting Tiền QC to demo, built-in script, external tool Worker, or pushed findings."""
    norm_runner = str(runner or "builtin_script").strip().lower()
    if norm_runner not in VALID_PREQC_RUNNERS:
        raise ValueError(f"Unsupported pre-QC runner {runner!r}; expected one of {sorted(VALID_PREQC_RUNNERS)}")

    eval_meta: dict[str, Any] = {"runner": norm_runner, "tool_slug": tool_slug}
    all_violations: list[dict[str, Any]] = []
    thresholds_map: dict[str, Any] = {}

    if norm_runner == "demo":
        # Demo mode auto-runs fast preliminary validation (geometry/9-DOF/size/overlap)
        # without full multi-GB PCD scanning so transitions & demo UI respond sub-second,
        # while mapping findings cleanly via ErrorTaxonomy.
        eval_result = evaluate_job_qc_rules(
            job_id,
            thresholds_override={
                "enable_min_points_check": False,
                "tier1_use_point_clouds": False,
            },
        )
        thresholds_map = dict(eval_result.get("thresholds") or {})
        all_violations = [_enrich_violation_matrix_symbol(dict(v), error_taxonomy) for v in eval_result.get("violations", [])]
        eval_meta["mode"] = "auto_demo_preliminary"
    elif norm_runner == "builtin_script":
        eval_result = evaluate_job_qc_rules(job_id)
        thresholds_map = dict(eval_result.get("thresholds") or {})
        all_violations = [_enrich_violation_matrix_symbol(dict(v), error_taxonomy) for v in eval_result.get("violations", [])]
        eval_meta["mode"] = "tier1_9dof_plus_rules"
    elif norm_runner == "custom_tool":
        if not tool_slug:
            raise ValueError("tool_slug is required when runner='custom_tool'")
        from cvat_ext.integrations import execute_custom_tool_for_job, resolve_custom_tool

        resolved = resolve_custom_tool(str(tool_slug))
        if resolved is None:
            raise ValueError(f"Registered pre-QC tool {tool_slug!r} not found")
        tool_id, _ = resolved
        exec_res = execute_custom_tool_for_job(
            job,
            tool_id,
            actor_user=user,
            actor_role="l1_qc",
            runtime_params=dict(runtime_params or {}),
        )
        eval_meta["tool_execution"] = exec_res
        raw_findings = exec_res.get("findings") or []
        all_violations = [
            normalize_finding_via_error_taxonomy(rf, error_taxonomy)
            for rf in raw_findings
            if isinstance(rf, Mapping)
        ]
    elif norm_runner == "external_findings":
        eval_meta["mode"] = "external_payload"

    if external_findings:
        for ef in external_findings:
            if isinstance(ef, Mapping):
                all_violations.append(normalize_finding_via_error_taxonomy(ef, error_taxonomy))

    return all_violations, thresholds_map, eval_meta


def ingest_pre_labels_and_qc(
    job_id: int,
    user: Any,
    *,
    external_findings: Sequence[Mapping[str, Any]] | None = None,
    capture_s0: bool = True,
    auto_file_issues: bool = True,
    runner: str | None = None,
    tool_slug: str | None = None,
    runtime_params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Ingests model pre-labels into the S0 baseline, dispatches Pre-QC validation scripts/tools,
    normalizes findings against ``error_taxonomy.py``, and flags FMT-* pipeline holds.
    """
    from cvat.apps.engine.models import Comment, Issue, Job

    job = Job.objects.select_related("segment", "segment__task").get(id=job_id)
    task_owner = job.segment.task.owner or job.segment.task.assignee or user

    s0_captured = False
    if capture_s0:
        if read_snapshot(job.id, "S0") is None:
            capture(job, "S0", trigger="preqc_ingest", user=user, overwrite=False)
            s0_captured = True

    eff_runner = (
        str(runner).strip().lower()
        if runner
        else ("external_findings" if external_findings and tool_slug is None else "builtin_script")
    )
    error_taxonomy = _load_core_error_taxonomy()
    all_violations, eff_thresholds, dispatch_meta = _dispatch_preqc_runner(
        job_id,
        job,
        user,
        runner=eff_runner,
        tool_slug=tool_slug,
        runtime_params=runtime_params,
        external_findings=external_findings,
        error_taxonomy=error_taxonomy,
    )

    taxonomy = get_configured_taxonomy(job_id=job_id) or {}
    pipeline_hold_reasons: list[str] = []

    for v in all_violations:
        code_str = str(v.get("code") or v.get("legacy_code") or "")
        tax_entry = taxonomy.get(code_str)
        if (tax_entry and tax_entry.owner == "pipeline") or code_str.startswith("FMT-"):
            pipeline_hold_reasons.append(f"[{code_str}] {v.get('message', '')}")

    gate_status = "PIPELINE_HOLD" if pipeline_hold_reasons else ("REWORK" if all_violations else "PASS")
    preliminary_eval = build_preliminary_evaluation(
        all_violations,
        runner=eff_runner,
        gate_status=gate_status,
        error_taxonomy=error_taxonomy,
    )
    created_count = 0

    if auto_file_issues and all_violations:
        raw_cap = (
            eff_thresholds.get("max_auto_issues_per_type")
            if isinstance(eff_thresholds, Mapping) and "max_auto_issues_per_type" in eff_thresholds
            else DEFAULT_THRESHOLDS.get("max_auto_issues_per_type", 3)
        )
        max_per_type = int(raw_cap) if raw_cap is not None else 3

        existing_refs: set[str] = set()
        active_type_counts: dict[str, int] = defaultdict(int)
        for iss in job.issues.prefetch_related("comments").all():
            comments = list(iss.comments.all())
            c0 = min(comments, key=lambda c: getattr(c, "id", 0) or 0, default=None)
            c0_msg = (c0.message if c0 else "").strip()
            m = ISSUE_PREFIX.match(c0_msg)
            if m and m.group("ref"):
                existing_refs.add(canonical_ref_key(m.group("ref")))
            st = get_issue_resolution_status(resolved=bool(iss.resolved), comments=comments)
            if st in ("open", "addressed", "unclear"):
                dt_key = extract_message_defect_type(
                    c0_msg, fallback_code=m.group("code") if m else None
                )
                active_type_counts[dt_key] += 1

        sev_order = {"critical": 0, "major": 1, "minor": 2}
        ordered_violations = sorted(
            all_violations,
            key=lambda v: (
                0
                if (
                    str(v.get("code") or "").upper().startswith("FMT-")
                    or (taxonomy.get(str(v.get("code") or "")) and taxonomy[str(v.get("code") or "")].owner == "pipeline")
                )
                else 1,
                sev_order.get(str(v.get("severity") or "major").lower(), 2),
                int(v.get("frame") or 0),
            ),
        )

        with transaction.atomic():
            for viol in ordered_violations:
                canon = canonical_ref_key(viol["ref_key"])
                if canon in existing_refs:
                    continue
                v_code = str(viol.get("code") or viol.get("legacy_code") or "").strip().upper()
                v_type = extract_violation_defect_type(viol)
                tax_entry = taxonomy.get(v_code) or taxonomy.get(v_type)
                is_pipeline_hold = (
                    v_code.startswith("FMT-")
                    or v_type.startswith("FMT-")
                    or (tax_entry is not None and tax_entry.owner == "pipeline")
                )
                if max_per_type > 0 and not is_pipeline_hold and active_type_counts[v_type] >= max_per_type:
                    continue
                active_type_counts[v_type] += 1
                new_iss = Issue.objects.create(
                    job=job,
                    frame=viol["frame"],
                    position=viol.get("position") or [0.0] * 16,
                    owner=task_owner,
                    resolved=False,
                )
                note = " (suggested fix available)" if viol.get("proposal") else ""
                params_part = format_params_tag(viol.get("params"))
                has_track = viol.get("track_id") is not None or decode_3d_binding(viol.get("position"))[0] is not None
                frames_part = "" if has_track else format_frames_tag(viol.get("frames"))
                ref_key = viol["ref_key"]
                if not ref_key.startswith("preqc:"):
                    parts = ref_key.split(":")
                    if len(parts) >= 4 and parts[0] == "auto":
                        ref_key = f"preqc:{':'.join(parts[1:])}"
                first_msg = (
                    f"[{viol['code']}][{viol['severity']}][REF:{ref_key}] "
                    f"{viol['message']}{note}{params_part}{frames_part}"
                )
                Comment.objects.create(
                    issue=new_iss,
                    owner=task_owner,
                    message=first_msg,
                )
                ensure_issue_category_meta(
                    new_iss,
                    first_message=first_msg,
                    category="prelabel",
                    source="preqc_external" if str(viol.get("source") or "").startswith("preqc_external") else "preqc",
                    defect_code=str(viol["code"]),
                    ref_key=ref_key,
                )
                existing_refs.add(canon)
                created_count += 1
                append_qc_event(
                    job_id,
                    event_type="preqc_ingest",
                    actor=getattr(user, "username", str(user)),
                    issue_id=new_iss.id,
                    track_id=viol.get("track_id"),
                    frame=viol.get("frame"),
                    frames=viol.get("frames"),
                    code=viol.get("code"),
                    severity=viol.get("severity"),
                    params=viol.get("params") if isinstance(viol.get("params"), dict) else None,
                    status="open",
                )

    append_qc_event(
        job_id,
        event_type="preqc_preliminary_eval",
        actor=getattr(user, "username", str(user)),
        status=gate_status,
        params={
            "runner": eff_runner,
            "tool_slug": tool_slug,
            "total_findings": preliminary_eval["total_findings"],
            "by_category": preliminary_eval["by_category"],
            "by_code": preliminary_eval["by_code"],
        },
    )

    return {
        "job_id": job_id,
        "runner": eff_runner,
        "gate_status": gate_status,
        "s0_captured": s0_captured,
        "pipeline_hold_reasons": pipeline_hold_reasons,
        "violations_count": len(all_violations),
        "created_issues_count": created_count,
        "preliminary_eval": preliminary_eval,
        "dispatch": dispatch_meta,
    }
