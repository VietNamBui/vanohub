# SPDX-License-Identifier: MIT
"""Host-only tests for the auto-issue sync planner (no database, never touches a live stack).

    python3 -I -m unittest cvat_ext.tests.test_issue_sync
"""

import importlib.util
import sys
import unittest
from pathlib import Path

if importlib.util.find_spec("cvat_ext") is None:
    _BACKEND_DIR = str(Path(__file__).resolve().parents[2])
    if _BACKEND_DIR not in sys.path:
        sys.path.insert(0, _BACKEND_DIR)

_HAS_CVAT = importlib.util.find_spec("cvat") is not None
if not _HAS_CVAT:
    from django.conf import settings as dj_settings

    if not dj_settings.configured:
        dj_settings.configure(
            ISSUE_GATE_ENABLED=False,
            ISSUE_GATE_TAXONOMY_PATH=None,
            ISSUE_GATE_JOB_TAXONOMY_FILE=None,
            ISSUE_GATE_UNTYPED_POLICY="block",
            QC_DEFAULT_CONFIG_PATH=None,
            CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
        )

from cvat_ext.defect_matrix import canonical_ref_key, plan_auto_issue_sync  # noqa: E402


def viol(ref, severity="major", frame=0):
    return {"ref_key": ref, "severity": severity, "frame": frame}


class Iss:
    def __init__(self, name, frame=0):
        self.name = name
        self.frame = frame

    def __repr__(self):
        return self.name


class CanonicalRefTests(unittest.TestCase):
    def test_legacy_and_tier1_names_collapse(self):
        self.assertEqual(
            canonical_ref_key("auto:E6:t5:scale_jitter"),
            canonical_ref_key("auto:E6:t5:dimension_jitter"),
        )

    def test_code_change_does_not_make_a_new_defect(self):
        self.assertEqual(
            canonical_ref_key("auto:GEO-HDG:t5:x_forward"),
            canonical_ref_key("auto:GEO-SIZE:t5:qd010_axis_swap"),
        )

    def test_different_objects_stay_different(self):
        self.assertNotEqual(
            canonical_ref_key("auto:E6:t5:dimension_jitter"),
            canonical_ref_key("auto:E6:t6:dimension_jitter"),
        )

    def test_non_auto_ref_untouched(self):
        self.assertEqual(canonical_ref_key("manual-1"), "manual-1")


class PlanTests(unittest.TestCase):
    def test_renamed_key_neither_duplicates_nor_resolves(self):
        old = Iss("legacy")
        plan = plan_auto_issue_sync(
            [viol("auto:E6:t5:dimension_jitter")],
            [(old, "auto:E6:t5:scale_jitter", "open")],
            {"dimension_jitter"},
            is_qc=True,
        )
        self.assertEqual(plan["create"], [])
        self.assertEqual(plan["fixed"], [])

    def test_check_that_did_not_run_never_verifies_a_fix(self):
        """Engine crashed / no ego / clouds off: the finding is absent but nothing was fixed."""
        iss = Iss("tier1")
        plan = plan_auto_issue_sync(
            [],
            [(iss, "auto:E6:t5:yaw_inversion_180", "open")],
            {"dup", "scale_jitter"},  # yaw inversion did not run
            is_qc=False,
        )
        self.assertEqual(plan["fixed"], [])
        self.assertEqual(plan["not_reevaluated"], [iss])

    def test_check_ran_and_finding_gone_is_fixed(self):
        iss = Iss("tier1")
        plan = plan_auto_issue_sync(
            [], [(iss, "auto:E6:t5:dimension_jitter", "open")], {"dimension_jitter"}, is_qc=True
        )
        self.assertEqual(plan["fixed"], [iss])

    def test_renamed_check_silence_is_not_a_fix(self):
        """No ego -> Tier-1 jump check skipped; the legacy step_jump that ran instead is a
        different check, so its silence cannot verify the Tier-1 issue."""
        iss = Iss("tier1")
        plan = plan_auto_issue_sync(
            [], [(iss, "auto:E6:t5:id_shift_teleportation", "open")], {"step_jump"}, is_qc=True
        )
        self.assertEqual(plan["fixed"], [])
        self.assertEqual(plan["not_reevaluated"], [iss])

    def test_replacement_check_does_not_resolve_legacy_issue(self):
        """Regression from live Job 15: legacy `dup` issues were auto-resolved because the
        engine's duplicate check (less sensitive) ran and stayed silent."""
        iss = Iss("legacy-dup")
        plan = plan_auto_issue_sync(
            [], [(iss, "auto:E1:t276:dup", "open")], {"duplicate_cuboid"}, is_qc=True
        )
        self.assertEqual(plan["fixed"], [])
        self.assertEqual(plan["not_reevaluated"], [iss])

    def test_same_check_ran_and_silent_is_fixed(self):
        iss = Iss("legacy-dup")
        plan = plan_auto_issue_sync(
            [], [(iss, "auto:E1:t276:dup", "open")], {"dup", "duplicate_cuboid"}, is_qc=True
        )
        self.assertEqual(plan["fixed"], [iss])

    def test_dismissed_defect_is_never_refiled(self):
        iss = Iss("dismissed")
        plan = plan_auto_issue_sync(
            [viol("auto:E1:t2:duplicate_cuboid")],
            [(iss, "auto:E1:t2:dup", "not-an-issue")],
            {"duplicate_cuboid"},
            is_qc=True,
        )
        self.assertEqual(plan["create"], [])
        self.assertEqual(plan["reopen"], [])

    def test_resolved_defect_that_returns_is_refiled(self):
        iss = Iss("resolved")
        v = viol("auto:E6:t2:dimension_jitter")
        plan = plan_auto_issue_sync(
            [v], [(iss, "auto:E6:t2:dimension_jitter", "resolved")], {"dimension_jitter"}, is_qc=True
        )
        self.assertEqual(plan["create"], [v])

    def test_addressed_but_persisting_is_reopened(self):
        iss = Iss("addressed")
        v = viol("auto:E6:t2:dimension_jitter")
        plan = plan_auto_issue_sync(
            [v], [(iss, "auto:E6:t2:dimension_jitter", "addressed")], {"dimension_jitter"}, is_qc=False
        )
        self.assertEqual(plan["reopen"], [(iss, v)])
        self.assertEqual(plan["create"], [])

    def test_open_issue_is_not_duplicated(self):
        iss = Iss("open")
        plan = plan_auto_issue_sync(
            [viol("auto:E6:t2:dimension_jitter")],
            [(iss, "auto:E6:t2:dimension_jitter", "open")],
            {"dimension_jitter"},
            is_qc=True,
        )
        self.assertEqual(plan["create"], [])

    def test_cap_keeps_most_severe(self):
        vs = [viol(f"auto:E3:t{i}:x", "minor", i) for i in range(250)]
        vs.append(viol("auto:E1:t999:duplicate_cuboid", "critical", 5))
        plan = plan_auto_issue_sync(vs, [], set(), is_qc=True, max_new=200)
        self.assertEqual(len(plan["create"]), 200)
        self.assertEqual(plan["create"][0]["ref_key"], "auto:E1:t999:duplicate_cuboid")
        self.assertEqual(plan["skipped_over_cap"], 51)

    def test_duplicate_violations_for_one_defect_create_one_issue(self):
        plan = plan_auto_issue_sync(
            [viol("auto:E6:t5:scale_jitter"), viol("auto:E6:t5:dimension_jitter")],
            [], set(), is_qc=True,
        )
        self.assertEqual(len(plan["create"]), 1)


class EscalationTests(unittest.TestCase):
    def test_higher_severity_supersedes_open_issue(self):
        old = Iss("old")
        v = viol("auto:E6:t5:dimension_jitter", "major")
        plan = plan_auto_issue_sync(
            [v], [(old, "auto:E6:t5:scale_jitter", "open", "minor", "E6")], set(), is_qc=True
        )
        self.assertEqual(len(plan["escalated"]), 1)
        esc = plan["escalated"][0]
        self.assertEqual((esc["old_issues"], esc["from"], esc["to"]), ([old], "minor", "major"))
        self.assertEqual(plan["create"], [])

    def test_never_downgrades(self):
        old = Iss("old")
        plan = plan_auto_issue_sync(
            [viol("auto:E6:t5:dimension_jitter", "minor")],
            [(old, "auto:E6:t5:dimension_jitter", "open", "major", "E6")], set(), is_qc=True,
        )
        self.assertEqual(plan["escalated"], [])
        self.assertEqual(plan["create"], [])

    def test_unknown_old_severity_does_not_escalate(self):
        old = Iss("old")
        plan = plan_auto_issue_sync(
            [viol("auto:E6:t5:dimension_jitter", "critical")],
            [(old, "auto:E6:t5:dimension_jitter", "open")], set(), is_qc=True,
        )
        self.assertEqual(plan["escalated"], [])

    def test_addressed_escalates_instead_of_reopen(self):
        old = Iss("old")
        plan = plan_auto_issue_sync(
            [viol("auto:E1:t2:duplicate_cuboid", "critical")],
            [(old, "auto:E1:t2:dup", "addressed", "major", "E1")], set(), is_qc=False,
        )
        self.assertEqual(len(plan["escalated"]), 1)
        self.assertEqual(plan["reopen"], [])

    def test_dismissed_is_not_escalated(self):
        old = Iss("old")
        plan = plan_auto_issue_sync(
            [viol("auto:E1:t2:duplicate_cuboid", "critical")],
            [(old, "auto:E1:t2:dup", "not-an-issue", "minor", "E1")], set(), is_qc=True,
        )
        self.assertEqual(plan["escalated"], [])
        self.assertEqual(plan["create"], [])

    def test_escalation_not_capped(self):
        olds = [(Iss(f"o{i}"), f"auto:E3:t{i}:x", "open", "minor", "E3") for i in range(3)]
        vs = [viol(f"auto:E3:t{i}:x", "major", i) for i in range(3)]
        vs += [viol(f"auto:E3:t{100 + i}:y", "major", i) for i in range(5)]
        plan = plan_auto_issue_sync(vs, olds, set(), is_qc=True, max_new=2)
        self.assertEqual(len(plan["escalated"]), 3)
        self.assertEqual(len(plan["create"]), 2)

    def test_colliding_violations_keep_highest_severity(self):
        plan = plan_auto_issue_sync(
            [viol("auto:E6:t5:scale_jitter", "minor"), viol("auto:E6:t5:dimension_jitter", "critical")],
            [], set(), is_qc=True,
        )
        self.assertEqual([v["severity"] for v in plan["create"]], ["critical"])


class CloudCoverageTests(unittest.TestCase):
    def _plan(self, cloud_frames, sub="loose_cuboid", frame=5):
        iss = Iss("cloud", frame=frame)
        plan = plan_auto_issue_sync(
            [], [(iss, f"auto:E3:t1:{sub}", "open", "minor", "E3")], {sub},
            is_qc=True, cloud_frames=cloud_frames,
        )
        return iss, plan

    def test_loaded_frame_counts(self):
        iss, plan = self._plan([4, 5, 6])
        self.assertEqual(plan["fixed"], [iss])

    def test_unloaded_frame_is_not_reevaluated(self):
        iss, plan = self._plan([1, 2])
        self.assertEqual(plan["fixed"], [])
        self.assertEqual(plan["not_reevaluated"], [iss])

    def test_clouds_off_is_not_reevaluated(self):
        for cf in (None, []):
            iss, plan = self._plan(cf)
            self.assertEqual(plan["not_reevaluated"], [iss])

    def test_non_cloud_check_ignores_cloud_frames(self):
        iss, plan = self._plan(None, sub="dimension_jitter")
        self.assertEqual(plan["fixed"], [iss])


class AnnotatorRunTests(unittest.TestCase):
    def test_non_assignee_annotator_cannot_address(self):
        iss = Iss("a")
        plan = plan_auto_issue_sync(
            [], [(iss, "auto:E6:t1:dimension_jitter", "open", "major", "E6")], {"dimension_jitter"},
            is_qc=False, can_address=False,
        )
        self.assertEqual(plan["fixed"], [])
        self.assertEqual(plan["not_addressable"], [iss])

    def test_pipeline_owned_code_not_addressed_by_annotator(self):
        iss = Iss("p")
        args = ([], [(iss, "auto:FMT-SCHEMA:t1:invalid_cuboid", "open", "critical", "FMT-SCHEMA")],
                {"invalid_cuboid"})
        plan = plan_auto_issue_sync(*args, is_qc=False, pipeline_codes={"FMT-SCHEMA"})
        self.assertEqual(plan["not_addressable"], [iss])
        plan = plan_auto_issue_sync(*args, is_qc=True, pipeline_codes={"FMT-SCHEMA"})
        self.assertEqual(plan["fixed"], [iss])

    def test_qc_unaffected_by_can_address(self):
        iss = Iss("q")
        plan = plan_auto_issue_sync(
            [], [(iss, "auto:E6:t1:dimension_jitter", "open", "major", "E6")], {"dimension_jitter"},
            is_qc=True, can_address=False,
        )
        self.assertEqual(plan["fixed"], [iss])


@unittest.skipIf(_HAS_CVAT, "stubbed sync test must never run inside CVAT")
class SyncExecutionTests(unittest.TestCase):
    """Runs the real sync_job_auto_defects against in-memory fakes (no DB)."""

    def _run(self, *, user_id, assignee_id, stage, existing_sev, found_sev, is_qc, finding=True):
        import contextlib
        import sys
        import types
        from types import SimpleNamespace
        from unittest import mock

        from cvat_ext import defect_matrix as dm

        log = []
        counter = iter(range(1000, 2000))

        class FakeIssue:
            def __init__(self, **kw):
                self.__dict__.update(kw)
                self.id = kw.get("id") or next(counter)
                self.comments = SimpleNamespace(all=lambda: list(self._comments))
                self._comments = kw.get("_comments", [])

            def save(self, update_fields=None):
                log.append(("save", self.id, tuple(update_fields or ())))

        class IssueMgr:
            def create(self, **kw):
                iss = FakeIssue(**kw)
                log.append(("issue", iss.id, kw["frame"]))
                return iss

        class CommentMgr:
            def create(self, issue, owner, message):
                log.append(("comment", issue.id, getattr(owner, "name", owner), message))

        first = SimpleNamespace(id=1, message=f"[E6][{existing_sev}][REF:auto:E6:t5:dimension_jitter] x")
        old = FakeIssue(id=7, frame=3, resolved=False, _comments=[first])
        task = SimpleNamespace(owner=SimpleNamespace(name="owner", id=1), assignee=None)
        job = SimpleNamespace(
            id=9, stage=stage, assignee_id=assignee_id,
            segment=SimpleNamespace(task=task),
            issues=SimpleNamespace(prefetch_related=lambda *a: SimpleNamespace(all=lambda: [old])),
        )
        models = types.ModuleType("cvat.apps.engine.models")
        models.Job = SimpleNamespace(objects=SimpleNamespace(
            select_related=lambda *a: SimpleNamespace(get=lambda id: job)))
        models.Issue = SimpleNamespace(objects=IssueMgr())
        models.Comment = SimpleNamespace(objects=CommentMgr())
        mods = {"cvat": types.ModuleType("cvat"), "cvat.apps": types.ModuleType("cvat.apps"),
                "cvat.apps.engine": types.ModuleType("cvat.apps.engine"),
                "cvat.apps.engine.models": models}
        violations = [{
            "ref_key": "auto:E6:t5:dimension_jitter", "code": "E6", "severity": found_sev,
            "frame": 3, "position": [0.0] * 16, "message": "jitter", "proposal": None,
        }] if finding else []
        eval_result = {"violations": violations, "evaluated_sub_keys": ["dimension_jitter"],
                       "qc_status": "REWORK", "issues_by_category": {}, "engine": {"tier1_ok": True}}
        user = SimpleNamespace(name="caller", id=user_id)
        with mock.patch.dict(sys.modules, mods), \
                mock.patch.object(dm, "evaluate_job_qc_rules", return_value=eval_result), \
                mock.patch.object(dm, "get_configured_taxonomy", return_value={}), \
                mock.patch.object(dm.transaction, "atomic", contextlib.nullcontext), \
                mock.patch.object(dm, "get_issue_resolution_status",
                                  side_effect=lambda resolved, comments: "resolved" if resolved else "open"):
            res = dm.sync_job_auto_defects(9, user, is_qc=is_qc)
        return res, log, old

    def test_escalation_files_new_issue_and_resolves_old_with_cross_reference(self):
        res, log, old = self._run(user_id=5, assignee_id=5, stage="annotation",
                                  existing_sev="minor", found_sev="major", is_qc=True)
        self.assertEqual(res["escalated_count"], 1)
        self.assertTrue(old.resolved)
        new_ids = [e[1] for e in log if e[0] == "issue"]
        self.assertEqual(len(new_ids), 1)
        msgs = [e[3] for e in log if e[0] == "comment"]
        self.assertTrue(any(m.startswith("[E6][major][REF:auto:E6:t5:dimension_jitter]") and "supersedes #7" in m
                            for m in msgs), msgs)
        self.assertTrue(any(m.startswith("[RESOLVED] Superseded by issue #%d" % new_ids[0]) for m in msgs), msgs)

    def test_annotator_run_issue_owner_is_never_the_annotator(self):
        res, log, old = self._run(user_id=5, assignee_id=5, stage="annotation",
                                  existing_sev="minor", found_sev="critical", is_qc=False)
        owners = {e[2] for e in log if e[0] == "comment" and e[1] != 7}
        self.assertEqual(owners, {"owner"})

    def test_unassigned_annotator_run_does_not_address(self):
        res, log, old = self._run(user_id=6, assignee_id=5, stage="annotation",
                                  existing_sev="major", found_sev="major", is_qc=False, finding=False)
        self.assertEqual(res["addressed_count"], 0)
        self.assertEqual(res["not_addressable_count"], 1)
        self.assertFalse(any(e[0] == "comment" for e in log))

    def test_assigned_annotator_run_addresses(self):
        res, log, old = self._run(user_id=5, assignee_id=5, stage="annotation",
                                  existing_sev="major", found_sev="major", is_qc=False, finding=False)
        self.assertEqual(res["addressed_count"], 1)

    def test_assignee_outside_annotation_stage_does_not_address(self):
        res, log, old = self._run(user_id=5, assignee_id=5, stage="validation",
                                  existing_sev="major", found_sev="major", is_qc=False, finding=False)
        self.assertEqual(res["addressed_count"], 0)


class HoneypotVisibilityTests(unittest.TestCase):
    """GT (honeypot) positions must stay QC-only even when the issue gate is off."""

    def test_gate_off_flag_check_is_open_but_qc_check_is_not(self):
        from unittest import mock

        from django.test import override_settings

        from cvat_ext import issue_gate

        with override_settings(ISSUE_GATE_ENABLED=False), mock.patch.object(
            issue_gate, "_is_qc", return_value=False
        ):
            self.assertTrue(issue_gate.user_can_flag_issues(object(), object()))  # why it leaked
            self.assertFalse(issue_gate.user_is_job_qc(object(), object()))

    def test_quality_3d_view_uses_gate_independent_check(self):
        import pathlib
        import re

        src = (pathlib.Path(__file__).resolve().parents[1] / "views.py").read_text()
        body = src[src.index("class JobQuality3DView"):]
        body = body[: body.index("\nclass ", 1)] if "\nclass " in body[1:] else body
        self.assertIn("user_is_job_qc(request, job)", body)
        self.assertIsNone(re.search(r"user_can_flag_issues\(request, job\)", body))


class FrameSpanCoverageTests(unittest.TestCase):
    """Point-cloud defects are verified gone only if every frame of their span was loaded."""

    def _plan(self, span, loaded):
        from cvat_ext.defect_matrix import plan_auto_issue_sync

        iss = Iss("cloud")
        iss.frame = span[0] if span else 5
        plan = plan_auto_issue_sync(
            [],
            [(iss, "auto:E3:t1:loose_cuboid", "open", "minor", "E3", span)],
            {"loose_cuboid"},
            is_qc=True,
            cloud_frames=loaded,
        )
        return iss, plan

    def test_partly_loaded_span_is_not_reevaluated(self):
        iss, plan = self._plan((5, 15), list(range(0, 10)))
        self.assertEqual(plan["fixed"], [])
        self.assertEqual(plan["not_reevaluated"], [iss])

    def test_fully_loaded_span_is_fixed(self):
        iss, plan = self._plan((5, 9), list(range(0, 10)))
        self.assertEqual(plan["fixed"], [iss])

    def test_legacy_issue_without_span_falls_back_to_start_frame(self):
        iss, plan = self._plan(None, [5])
        self.assertEqual(plan["fixed"], [iss])

    def test_tag_roundtrip(self):
        from cvat_ext.defect_matrix import frames_tag, parse_frames_tag

        msg = "[E3][minor][REF:auto:E3:t1:loose_cuboid] loose" + frames_tag([9, 5, 7])
        self.assertEqual(parse_frames_tag(msg), (5, 9))
        self.assertIsNone(parse_frames_tag("[E3][minor] no tag"))
        self.assertEqual(frames_tag([]), "")

    def test_sync_writes_span_tag_into_first_comment(self):
        import pathlib

        src = (pathlib.Path(__file__).resolve().parents[1] / "defect_matrix.py").read_text()
        body = src[src.index("    def _file(viol"):]
        body = body[: body.index("return new_issue")]
        self.assertIn("frames_tag(viol.get('frames'))", body)


class BridgeCloudSubKeysTests(unittest.TestCase):
    """Sub-keys produced only from loaded clouds by the bridge itself must get the frame rule."""

    def test_missed_object_on_unloaded_frames_is_not_fixed(self):
        from cvat_ext import tier1_bridge
        from cvat_ext.defect_matrix import CLOUD_SUB_KEYS, plan_auto_issue_sync

        for k in (tier1_bridge.MISSED_OBJECT_SUB_KEY, "ground_ring_floating", "ground_ring_penetration"):
            self.assertIn(k, CLOUD_SUB_KEYS)
        iss = Iss("miss")
        iss.frame = 40
        plan = plan_auto_issue_sync(
            [],
            [(iss, f"auto:E1:w3_4:{tier1_bridge.MISSED_OBJECT_SUB_KEY}", "open", "minor", "E1", (40, 45))],
            {tier1_bridge.MISSED_OBJECT_SUB_KEY},
            is_qc=True,
            cloud_frames=list(range(0, 10)) + list(range(70, 80)),
        )
        self.assertEqual(plan["fixed"], [])
        self.assertEqual(plan["not_reevaluated"], [iss])


class DisputedAutoIssueSyncTests(unittest.TestCase):
    """Auto-check reopens fake 'Fixed Full Track' claims when defect persists, but preserves Disputes."""

    def test_disputed_auto_issue_survives_recheck_while_unfixed_addressed_reopens(self):
        from types import SimpleNamespace
        from cvat_ext.defect_matrix import is_issue_disputed, plan_auto_issue_sync

        disputed_iss = SimpleNamespace(
            id=101,
            frame=0,
            resolved=False,
            comments=[
                SimpleNamespace(id=1, message="[GEO-SIZE][major][REF:auto:E3:t10:size_bounds] Too tall"),
                SimpleNamespace(id=2, message="[ADDRESSED] Dispute: roof rack"),
            ],
        )
        fake_fixed_iss = SimpleNamespace(
            id=102,
            frame=0,
            resolved=False,
            comments=[
                SimpleNamespace(id=3, message="[GEO-SIZE][major][REF:auto:E3:t11:size_bounds] Too tall"),
                SimpleNamespace(id=4, message="[ADDRESSED] Checked & fixed full track"),
            ],
        )
        self.assertTrue(is_issue_disputed(disputed_iss))
        self.assertFalse(is_issue_disputed(fake_fixed_iss))

        violations = [
            {"ref_key": "auto:E3:t10:size_bounds", "severity": "major", "frame": 0},
            {"ref_key": "auto:E3:t11:size_bounds", "severity": "major", "frame": 0},
        ]
        existing = [
            (disputed_iss, "auto:E3:t10:size_bounds", "addressed", "major", "GEO-SIZE", None),
            (fake_fixed_iss, "auto:E3:t11:size_bounds", "addressed", "major", "GEO-SIZE", None),
        ]
        plan = plan_auto_issue_sync(violations, existing, {"size_bounds"}, is_qc=False)
        reopened_ids = [iss.id for iss, _v in plan["reopen"]]
        self.assertEqual(reopened_ids, [102])


class S0DeletionAntiGamingTests(unittest.TestCase):
    """Pre-label S0 -> S1 'Delete-to-Pass' detection and auto-issue lifecycle."""

    def test_canonical_and_raw_sub_key_for_s0_deleted(self):
        from cvat_ext.defect_matrix import _raw_sub_key, canonical_ref_key, issue_canonical_ref
        from types import SimpleNamespace

        self.assertEqual(canonical_ref_key("auto:s0_deleted:track_5"), "track_5:s0_deleted")
        self.assertEqual(canonical_ref_key("preqc:s0_deleted:track_5"), "track_5:s0_deleted")
        self.assertEqual(canonical_ref_key("auto:s0_deleted:shape_12"), "shape_12:s0_deleted")
        self.assertNotEqual(
            canonical_ref_key("auto:s0_deleted:track_5"),
            canonical_ref_key("auto:s0_deleted:track_6"),
        )
        self.assertEqual(_raw_sub_key("auto:s0_deleted:track_5"), "s0_deleted")
        unbound = SimpleNamespace(position=[10.0, 2.0, 0.8] + [0.0] * 13)
        self.assertEqual(issue_canonical_ref(unbound, "auto:s0_deleted:track_5"), "track_5:s0_deleted")

    def test_evaluate_s0_deleted_prelabels_helper(self):
        from cvat_ext.defect_matrix import evaluate_s0_deleted_prelabels
        from cvat_ext.issue_domain import decode_3d_binding

        s0_rows = [
            {
                "kind": "track",
                "id": 10,
                "label": "car",
                "shapes": [
                    {"frame": 0, "points": [15.0, 1.0, 0.8, 0.0, 0.0, 0.0, 4.4, 1.9, 1.5], "outside": False},
                    {"frame": 4, "points": [19.0, 1.0, 0.8, 0.0, 0.0, 0.0, 4.4, 1.9, 1.5], "outside": False},
                ],
            },
            {
                "kind": "track",
                "id": 11,
                "label": "pedestrian",
                "shapes": [
                    {"frame": 2, "points": [8.5, -3.0, 0.9, 0.0, 0.0, 1.2, 0.7, 0.6, 1.7], "outside": False},
                    {"frame": 5, "points": [9.0, -3.0, 0.9, 0.0, 0.0, 1.2, 0.7, 0.6, 1.7], "outside": True},
                ],
            },
            {
                "kind": "shape",
                "id": "s20",
                "label": "cyclist",
                "shapes": [
                    {"frame": 3, "points": [12.0, 6.0, 0.8, 0.0, 0.0, 0.5, 1.8, 0.7, 1.6], "outside": False},
                ],
            },
        ]
        # Track 10 kept (moved 1.8m <= 3.0m on frame 2); Track 11 & Shape 20 wiped out; far cuboid on frame 3 (>3m)
        frame_cuboids = {
            2: [(99, [17.0, 2.8, 0.8, 0.0, 0.0, 0.0, 4.4, 1.9, 1.5])],
            3: [(100, [12.0, 9.5, 0.8, 0.0, 0.0, 0.5, 1.8, 0.7, 1.6])],  # 3.5m away > 3.0m
        }
        viols_simp = evaluate_s0_deleted_prelabels(
            s0_rows, frame_cuboids, start_frame=0, stop_frame=6, use_simplified=True
        )
        by_ref = {v["ref_key"]: v for v in viols_simp}
        self.assertEqual(set(by_ref), {"auto:s0_deleted:track_11", "auto:s0_deleted:shape_20"})

        v_trk = by_ref["auto:s0_deleted:track_11"]
        self.assertEqual(v_trk["code"], "E1")
        self.assertEqual(v_trk["severity"], "major")
        self.assertEqual(v_trk["frame"], 2)
        self.assertEqual(v_trk["frames"], [2, 3, 4])  # frame 5 is outside=True
        self.assertIsNone(v_trk["track_id"])
        self.assertIsNone(v_trk["shape_id"])
        self.assertEqual(decode_3d_binding(v_trk["position"]), (None, None))
        self.assertEqual(v_trk["position"][:9], [8.5, -3.0, 0.9, 0.0, 0.0, 1.2, 0.7, 0.6, 1.7])
        self.assertEqual(v_trk["params"]["sub_code"], "EXI-MISS")
        self.assertEqual(
            v_trk["message"],
            "Pre-label pedestrian (S0 #11) was deleted — restore & track across visible frames or Dispute if ghost",
        )

        # Detailed taxonomy maps code to EXI-MISS
        viols_det = evaluate_s0_deleted_prelabels(
            s0_rows, frame_cuboids, start_frame=0, stop_frame=6, use_simplified=False
        )
        self.assertTrue(all(v["code"] == "EXI-MISS" for v in viols_det))

        # Restoring a cuboid within 3.0m XY on ANY visible frame clears the S0 deletion finding
        frame_cuboids_restored = {
            2: [(99, [17.0, 2.8, 0.8, 0.0, 0.0, 0.0, 4.4, 1.9, 1.5])],
            3: [(101, [12.0, 8.9, 0.8, 0.0, 0.0, 0.5, 1.8, 0.7, 1.6])],  # 2.9m away <= 3.0m
            4: [(102, [10.0, -1.5, 0.9, 0.0, 0.0, 1.2, 0.7, 0.6, 1.7])],  # hypot(1.5, 1.5)=2.12m <= 3.0m
        }
        self.assertEqual(
            evaluate_s0_deleted_prelabels(
                s0_rows, frame_cuboids_restored, start_frame=0, stop_frame=6, use_simplified=True
            ),
            [],
        )

    @unittest.skipIf(_HAS_CVAT, "stubbed Job/Issue sync test runs on host only")
    def test_evaluate_and_sync_s0_deleted_full_lifecycle(self):
        import contextlib
        import tempfile
        import types
        from types import SimpleNamespace
        from unittest import mock

        from cvat_ext import defect_matrix as dm
        from cvat_ext.issue_gate import get_issue_resolution_status

        class _QS(list):
            def select_related(self, *a, **k):
                return self

            def prefetch_related(self, *a, **k):
                return self

            def order_by(self, *a, **k):
                return self

            def all(self):
                return self

        s0_snap = {
            "rows": [
                {
                    "kind": "track",
                    "id": 77,
                    "label": "bus",
                    "shapes": [
                        {"frame": 1, "points": [20.0, -4.0, 1.5, 0.0, 0.0, 0.0, 11.0, 2.6, 3.1], "outside": False},
                        {"frame": 4, "points": [23.0, -4.0, 1.5, 0.0, 0.0, 0.0, 11.0, 2.6, 3.1], "outside": False},
                    ],
                }
            ]
        }

        live_tracks = []
        issues_db = []
        next_ids = iter(range(500, 900))

        class FakeIssue:
            def __init__(self, **kw):
                self.id = next(next_ids)
                self.job = kw["job"]
                self.frame = kw["frame"]
                self.position = list(kw["position"])
                self.owner = kw["owner"]
                self.resolved = bool(kw.get("resolved", False))
                self._comments = []
                self.comments = SimpleNamespace(all=lambda: list(self._comments))

            def save(self, update_fields=None):
                pass

        class IssueMgr:
            def create(self, **kw):
                iss = FakeIssue(**kw)
                issues_db.append(iss)
                return iss

        class CommentMgr:
            def create(self, issue, owner, message):
                c = SimpleNamespace(id=next(next_ids), owner=owner, message=message)
                issue._comments.append(c)
                return c

        with tempfile.TemporaryDirectory() as tmp:
            task_data = SimpleNamespace(get_data_dirname=lambda: tmp, images=_QS())
            task = SimpleNamespace(
                id=1,
                owner=SimpleNamespace(id=1, name="lead"),
                assignee=None,
                data=task_data,
                get_labels=lambda: [SimpleNamespace(name="bus")],
            )
            segment = SimpleNamespace(start_frame=0, stop_frame=5, task=task, task_id=1)
            job = SimpleNamespace(
                id=42,
                stage="annotation",
                assignee_id=9,
                segment=segment,
                issues=SimpleNamespace(prefetch_related=lambda *a: SimpleNamespace(all=lambda: list(issues_db))),
            )

            models = types.ModuleType("cvat.apps.engine.models")
            models.Job = SimpleNamespace(
                objects=SimpleNamespace(select_related=lambda *a: SimpleNamespace(get=lambda id: job))
            )
            models.LabeledTrack = SimpleNamespace(objects=SimpleNamespace(filter=lambda **k: _QS(live_tracks)))
            models.LabeledShape = SimpleNamespace(objects=SimpleNamespace(filter=lambda **k: _QS()))
            models.ShapeType = SimpleNamespace(CUBOID="cuboid")
            models.Issue = SimpleNamespace(objects=IssueMgr())
            models.Comment = SimpleNamespace(objects=CommentMgr())
            mods = {
                "cvat": types.ModuleType("cvat"),
                "cvat.apps": types.ModuleType("cvat.apps"),
                "cvat.apps.engine": types.ModuleType("cvat.apps.engine"),
                "cvat.apps.engine.models": models,
            }

            annotator = SimpleNamespace(id=9, name="ann")
            qc_user = SimpleNamespace(id=1, name="lead")

            with mock.patch.dict(sys.modules, mods), \
                    mock.patch.object(dm, "get_job_defect_thresholds", return_value=dm.normalize_thresholds(None)), \
                    mock.patch.object(dm, "get_configured_taxonomy", return_value={}), \
                    mock.patch.object(dm.transaction, "atomic", contextlib.nullcontext):

                # 0. Jobs without S0 snapshot are unaffected
                with mock.patch("cvat_ext.snapshots.read_snapshot", return_value=None):
                    r0 = dm.evaluate_job_qc_rules(42)
                    self.assertEqual(r0["violations"], [])
                    self.assertNotIn("s0_deleted", r0["evaluated_sub_keys"])

                # 1. Annotator wiped ALL tracks (0 cuboids left) -> S0 deletion caught & filed!
                with mock.patch("cvat_ext.snapshots.read_snapshot", return_value=s0_snap):
                    s1 = dm.sync_job_auto_defects(42, annotator, is_qc=False)
                    self.assertEqual(s1["created_count"], 1)
                    self.assertEqual(s1["qc_status"], "REWORK")
                    self.assertEqual(len(issues_db), 1)
                    filed = issues_db[0]
                    self.assertEqual(filed.frame, 1)
                    self.assertIn("[E1][major][REF:auto:s0_deleted:track_77]", filed._comments[0].message)
                    self.assertIn("sub_code=EXI-MISS", filed._comments[0].message)

                    # 2. Fake "Fixed" without restoring cuboid -> reopened by auto-check
                    models.Comment.objects.create(filed, annotator, "[ADDRESSED] Checked & fixed")
                    s2 = dm.sync_job_auto_defects(42, annotator, is_qc=False)
                    self.assertEqual(s2["reopened_count"], 1)
                    self.assertEqual(
                        get_issue_resolution_status(resolved=filed.resolved, comments=filed._comments),
                        "open",
                    )

                    # 3. Annotator Disputes ghost pre-label -> preserved across auto-check!
                    models.Comment.objects.create(filed, annotator, "[ADDRESSED] [DISPUTE] Sensor ghost reflection")
                    self.assertTrue(dm.is_issue_disputed(filed))
                    s3 = dm.sync_job_auto_defects(42, annotator, is_qc=False)
                    self.assertEqual(s3["reopened_count"], 0)
                    self.assertEqual(
                        get_issue_resolution_status(resolved=filed.resolved, comments=filed._comments),
                        "addressed",
                    )

                    # 4. If QC reopens (rejecting dispute) and annotator restores cuboid within 3m -> auto-addressed & QC auto-resolved
                    models.Comment.objects.create(filed, qc_user, "[REOPENED] Real bus in camera")
                    restored_shape = SimpleNamespace(
                        frame=2,
                        points=[21.5, -3.0, 1.5, 0.0, 0.0, 0.0, 11.0, 2.6, 3.1] + [0.0] * 7,
                        outside=False,
                        occluded=False,
                        type="cuboid",
                        attributes=_QS(),
                    )
                    live_tracks.append(
                        SimpleNamespace(
                            id=301,
                            label=SimpleNamespace(name="bus", color="#00ff00"),
                            shapes=_QS([restored_shape]),
                            attributes=_QS(),
                        )
                    )
                    s4 = dm.sync_job_auto_defects(42, annotator, is_qc=False)
                    self.assertEqual(s4["addressed_count"], 1)
                    self.assertEqual(
                        get_issue_resolution_status(resolved=filed.resolved, comments=filed._comments),
                        "addressed",
                    )

                    # Reset to open to verify QC run resolves directly when restored
                    models.Comment.objects.create(filed, qc_user, "[REOPENED] Recheck")
                    s5 = dm.sync_job_auto_defects(42, qc_user, is_qc=True)
                    self.assertEqual(s5["resolved_count"], 1)
                    self.assertTrue(filed.resolved)

                    # 5. QC [NOT-AN-ISSUE] dismissal when deleted again is never re-filed
                    live_tracks.clear()
                    filed.resolved = True
                    models.Comment.objects.create(filed, qc_user, "[NOT-AN-ISSUE] Confirmed LiDAR ghost")
                    s6 = dm.sync_job_auto_defects(42, qc_user, is_qc=True)
                    self.assertEqual(s6["created_count"], 0)
                    self.assertEqual(s6["reopened_count"], 0)


class MultiClassDropGateTests(unittest.TestCase):
    """Multi-class missed-object drop gate covering VRUs, light vehicles, and grounded heavy machinery."""

    def _cand(self, dims, cs=(18.0, 2.0, 0.8), n_frames=4):
        return {
            "centroid_sensor_m": list(cs),
            "median_dims_m": list(dims),
            "frames": list(range(n_frames)),
        }

    def test_vru_pedestrian_cyclist_and_motorcycle_pass(self):
        from cvat_ext.tier1_calibration import drop_candidate_passes

        self.assertTrue(drop_candidate_passes(self._cand([0.65, 0.55, 1.72], cs=(12.0, -3.0, 0.85))))  # pedestrian
        self.assertTrue(drop_candidate_passes(self._cand([1.80, 0.65, 1.65], cs=(15.0, 1.5, 0.80))))   # cyclist
        self.assertTrue(drop_candidate_passes(self._cand([2.25, 0.85, 1.45], cs=(20.0, 0.0, 0.70))))   # motorcycle
        # Floating VRU-sized cluster on roof/sign (z > 2.0m) rejected
        self.assertFalse(drop_candidate_passes(self._cand([0.70, 0.60, 1.70], cs=(12.0, 0.0, 2.35))))

    def test_light_and_standard_vehicles_pass(self):
        from cvat_ext.tier1_calibration import drop_candidate_passes

        self.assertTrue(drop_candidate_passes(self._cand([4.5, 1.9, 1.5], cs=(22.0, 3.0, 0.8))))       # car
        self.assertTrue(drop_candidate_passes(self._cand([6.2, 2.3, 2.4], cs=(28.0, -2.0, 1.2))))      # van / pickup
        self.assertFalse(drop_candidate_passes(self._cand([4.5, 1.9, 1.5], cs=(22.0, 3.0, 2.9))))      # floating car

    def test_heavy_vehicles_and_oversized_machinery_require_ground_contact(self):
        from cvat_ext.tier1_calibration import drop_candidate_passes

        # Grounded bus (cz=1.6, H=3.2 -> bottom=0.0 <= 1.2)
        self.assertTrue(drop_candidate_passes(self._cand([12.5, 2.6, 3.2], cs=(25.0, 0.0, 1.6))))
        # Grounded semi-truck (cz=2.1, H=3.8 -> bottom=0.2 <= 1.2)
        self.assertTrue(drop_candidate_passes(self._cand([16.5, 2.6, 3.8], cs=(30.0, -4.0, 2.1))))
        # Grounded oversized unknown construction machinery (cz=2.4, H=4.2 -> bottom=0.3 <= 1.2)
        self.assertTrue(drop_candidate_passes(self._cand([9.2, 3.8, 4.2], cs=(18.0, 5.0, 2.4))))
        # Floating tree canopy / overpass cluster (cz=3.0, H=2.6 -> bottom=1.7 > 1.2) MUST fail!
        self.assertFalse(drop_candidate_passes(self._cand([6.0, 3.2, 2.6], cs=(15.0, 4.0, 3.0))))
        # Wall / barrier (thin W=0.5m) MUST fail!
        self.assertFalse(drop_candidate_passes(self._cand([10.0, 0.5, 3.2], cs=(15.0, 2.0, 1.5))))
        # Tiny cone / thin pole MUST fail!
        self.assertFalse(drop_candidate_passes(self._cand([0.4, 0.4, 0.6], cs=(8.0, 1.0, 0.3))))
        self.assertFalse(drop_candidate_passes(self._cand([0.2, 0.2, 2.2], cs=(8.0, 1.0, 1.1))))

    def test_explicit_caller_gate_overrides_preserved(self):
        from cvat_ext.tier1_calibration import drop_candidate_passes

        ped = self._cand([0.65, 0.55, 1.72], cs=(12.0, -3.0, 0.85), n_frames=3)
        car = self._cand([4.5, 1.9, 1.5], cs=(22.0, 3.0, 0.8), n_frames=4)
        self.assertFalse(drop_candidate_passes(car, gate={"max_range_m": 15.0}))
        self.assertFalse(drop_candidate_passes(ped, gate={"min_frames": 5}))
        self.assertFalse(drop_candidate_passes(ped, gate={"min_width_m": 1.0}))
        self.assertTrue(drop_candidate_passes(car, gate={"min_width_m": 1.0}))
        # Explicit legacy car-only 3D box gate override
        car_only = {"height_m": [1.0, 2.0], "length_m": [1.5, 6.5], "min_width_m": 1.0}
        self.assertTrue(drop_candidate_passes(car, gate=car_only))
        self.assertFalse(drop_candidate_passes(ped, gate=car_only))
        # Explicit custom cone-sized box gate override
        cone = self._cand([0.45, 0.45, 0.65], cs=(8.0, 1.0, 0.3), n_frames=3)
        self.assertTrue(
            drop_candidate_passes(
                cone, gate={"height_m": [0.4, 0.8], "length_m": [0.3, 0.8], "min_width_m": 0.3}
            )
        )

    def test_bundled_calibration_upgrades_legacy_drop_gate(self):
        from cvat_ext.tier1_calibration import drop_candidate_passes, load_calibration

        calib = load_calibration()
        self.assertIsNotNone(calib)
        gate = calib["missed_objects"]["gate"]
        self.assertIn("profiles", gate)
        self.assertTrue(drop_candidate_passes(self._cand([0.65, 0.55, 1.72], cs=(12.0, 0.0, 0.85)), gate))
        self.assertTrue(drop_candidate_passes(self._cand([12.0, 2.6, 3.2], cs=(20.0, 0.0, 1.6)), gate))
        self.assertFalse(drop_candidate_passes(self._cand([6.0, 3.2, 2.6], cs=(15.0, 4.0, 3.0)), gate))


class RebindAndTier1PatchEndpointTests(unittest.TestCase):
    """Covers 2.5m 1-to-1 detached 3D issue rebinding and Tier-1 issue patch mapping."""

    def test_rebind_detached_3d_issues_supports_2_5m_shift_and_1_to_1_assignment(self):
        import contextlib
        import sys
        import types
        from types import SimpleNamespace
        from unittest import mock

        from cvat_ext import defect_matrix as dm

        class FakeQS(list):
            def filter(self, **kw):
                out = list(self)
                if "id__in" in kw:
                    allowed = set(kw["id__in"])
                    out = [x for x in out if getattr(x, "id", None) in allowed]
                return FakeQS(out)

            def values_list(self, field, flat=False):
                return [getattr(x, field) for x in self] if flat else [(getattr(x, field),) for x in self]

            def prefetch_related(self, *_a):
                return self

            def select_related(self, *_a):
                return self

            def first(self):
                return self[0] if self else None

        def make_pos(x, y, z, tid=None):
            p = [x, y, z, 0.0, 0.0, 0.0, 4.5, 1.9, 1.5] + [0.0] * 7
            if tid is not None:
                p[dm.TRACK_ID_SLOT] = float(tid + 1)
            return p

        # Issue 1 & Issue 2 shared old_tid=10 and Annotator moved that cuboid by 2.1m (> old 1.0m limit!)
        iss1 = SimpleNamespace(id=1, frame=0, position=make_pos(10.0, 0.0, 0.0, tid=10), save=mock.MagicMock())
        iss2 = SimpleNamespace(id=2, frame=0, position=make_pos(10.0, 0.0, 0.0, tid=10), save=mock.MagicMock())
        # Issue 3 was on adjacent old_tid=11 at x=12.6m (only 0.5m from recreated track 20, 0.1m from track 21!)
        iss3 = SimpleNamespace(id=3, frame=0, position=make_pos(12.6, 0.0, 0.0, tid=11), save=mock.MagicMock())

        trk20 = SimpleNamespace(
            id=20,
            shapes=SimpleNamespace(all=lambda: [SimpleNamespace(frame=0, outside=False, points=[12.1, 0.0, 0.0, 0, 0, 0, 4.5, 1.9, 1.5])]),
        )
        trk21 = SimpleNamespace(
            id=21,
            shapes=SimpleNamespace(all=lambda: [SimpleNamespace(frame=0, outside=False, points=[12.7, 0.0, 0.0, 0, 0, 0, 4.5, 1.9, 1.5])]),
        )
        job = SimpleNamespace(
            id=99,
            segment=SimpleNamespace(stop_frame=5, task=SimpleNamespace(dimension="3d")),
        )

        models_mod = types.ModuleType("cvat.apps.engine.models")
        models_mod.Job = SimpleNamespace(objects=FakeQS([job]))
        models_mod.Issue = SimpleNamespace(objects=SimpleNamespace(filter=lambda **_kw: [iss1, iss2, iss3]))
        models_mod.LabeledTrack = SimpleNamespace(objects=FakeQS([trk20, trk21]))
        models_mod.LabeledShape = SimpleNamespace(objects=FakeQS([]))
        mods = {
            "cvat": types.ModuleType("cvat"),
            "cvat.apps": types.ModuleType("cvat.apps"),
            "cvat.apps.engine": types.ModuleType("cvat.apps.engine"),
            "cvat.apps.engine.models": models_mod,
        }
        with mock.patch.dict(sys.modules, mods), \
                mock.patch.object(dm.transaction, "atomic", contextlib.nullcontext):
            rebound = dm.rebind_detached_3d_issues_for_job(99)

        self.assertEqual(rebound, 3)
        # old_tid=11 (dist 0.1m -> trk21) claims trk21; old_tid=10 (dist 2.1m -> trk20) claims trk20 for BOTH iss1 & iss2!
        self.assertEqual(dm.decode_3d_binding(iss3.position), (21, None))
        self.assertEqual(dm.decode_3d_binding(iss1.position), (20, None))
        self.assertEqual(dm.decode_3d_binding(iss2.position), (20, None))
        # Original xyz pin coordinates stay preserved for S0/S1 baseline lookup
        self.assertEqual(iss1.position[:3], [10.0, 0.0, 0.0])

    def test_get_job_tier1_issue_patches_matches_rebound_and_manual_issues(self):
        import sys
        import types
        from types import SimpleNamespace
        from unittest import mock

        from cvat_ext import defect_matrix as dm

        pos_t20 = [10.0, 0.0, 0.0, 0.3, 0.0, 0.0, 4.5, 1.9, 1.5] + [0.0] * 7
        pos_t20[dm.TRACK_ID_SLOT] = float(20 + 1)

        # Issue 101 had old ref t10, now rebound to t20; Issue 102 is a manual QC issue on t20
        iss_auto = SimpleNamespace(
            id=101,
            frame=0,
            resolved=False,
            position=list(pos_t20),
            comments=SimpleNamespace(all=lambda: [SimpleNamespace(id=1, message="[E3][minor][REF:auto:E3:t10:excessive_tilt] tilted")]),
        )
        iss_manual = SimpleNamespace(
            id=102,
            frame=0,
            resolved=False,
            position=list(pos_t20),
            comments=SimpleNamespace(all=lambda: [SimpleNamespace(id=2, message="[GEO-TILT][minor] manual tilt note")]),
        )
        job = SimpleNamespace(
            id=99,
            segment=SimpleNamespace(task=SimpleNamespace(dimension="3d")),
            issues=SimpleNamespace(
                prefetch_related=lambda *_a: SimpleNamespace(
                    filter=lambda **_kw: SimpleNamespace(order_by=lambda *_o: [iss_auto, iss_manual])
                )
            ),
        )
        models_mod = types.ModuleType("cvat.apps.engine.models")
        models_mod.Job = SimpleNamespace(
            objects=SimpleNamespace(select_related=lambda *_a: SimpleNamespace(get=lambda id: job))
        )
        mods = {
            "cvat": types.ModuleType("cvat"),
            "cvat.apps": types.ModuleType("cvat.apps"),
            "cvat.apps.engine": types.ModuleType("cvat.apps.engine"),
            "cvat.apps.engine.models": models_mod,
        }
        fake_patch = {
            "action": "LEVEL_PITCH_ROLL",
            "applicable": True,
            "ops": [{"op": "set_points", "frame": 0, "before": [10.0, 0.0, 0.0, 0.3, 0.0, 0.0, 4.5, 1.9, 1.5], "after": [10.0, 0.0, 0.0, 0.0, 0.0, 0.0, 4.5, 1.9, 1.5]}],
            "notes": [],
        }
        fake_eval = {
            "violations": [
                {
                    "ref_key": "auto:E3:t20:excessive_tilt",
                    "code": "E3",
                    "legacy_code": "GEO-TILT",
                    "track_id": 20,
                    "shape_id": None,
                    "frame": 0,
                    "rule_id": "G03",
                    "finding_type": "EXCESSIVE_TILT",
                    "patch": fake_patch,
                }
            ]
        }
        with mock.patch.dict(sys.modules, mods), \
                mock.patch.object(dm, "evaluate_job_qc_rules", return_value=fake_eval):
            res = dm.get_job_tier1_issue_patches(99)

        self.assertEqual(res["applicable_count"], 2)
        self.assertEqual(res["patches"]["101"]["patch"]["action"], "LEVEL_PITCH_ROLL")
        self.assertEqual(res["patches"]["101"]["track_id"], 20)
        self.assertEqual(res["patches"]["102"]["patch"]["action"], "LEVEL_PITCH_ROLL")
        self.assertEqual(res["patches"]["102"]["track_id"], 20)


if __name__ == "__main__":
    unittest.main()
