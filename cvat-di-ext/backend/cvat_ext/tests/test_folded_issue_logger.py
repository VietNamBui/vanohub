# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from django.test import override_settings
from rest_framework.exceptions import PermissionDenied, ValidationError

from cvat.apps.engine.models import DimensionType
from cvat_ext.issue_domain import (
    IssueEnvelope,
    decode_3d_binding,
    validate_ruling_attributes,
)
from cvat_ext.issue_gate import (
    BlockReason,
    OpenIssue,
    SIMPLIFIED_PRIMARY_CODES,
    check_four_eyes_actor_conflict,
    check_job_can_be_accepted,
    check_user_can_change_issue_resolution,
    find_blocking_issues,
    lookup_taxonomy_entry,
    map_code_to_primary_category,
    normalize_new_issue_message,
    validate_2d_issue_position,
    validate_3d_issue_position,
)
from cvat_ext.job_roster import (
    clear_roster_cache,
    save_job_roster,
    set_job_pipeline_step,
    validate_roster_four_eyes,
)


class FoldedIssueLoggerBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_roster_cache()

    def tearDown(self) -> None:
        clear_roster_cache()

    def test_envelope_case_insensitive_and_bdd_dms_codes(self) -> None:
        env = IssueEnvelope.parse("[cls-wrg][MAJOR] Wrong label [FRAMES:2-8]")
        self.assertIsNotNone(env)
        assert env is not None
        self.assertEqual(env.code, "CLS-WRG")
        self.assertEqual(env.severity, "major")
        self.assertEqual(env.frames_span, (2, 8))

        bdd_env = IssueEnvelope.parse("[BDD_MISSED_CAR][critical][REF:auto:1] Missed car")
        self.assertIsNotNone(bdd_env)
        assert bdd_env is not None
        self.assertEqual(bdd_env.code, "BDD_MISSED_CAR")
        self.assertEqual(bdd_env.severity, "critical")

        dms_env = IssueEnvelope.parse("[DMS_001_IDSW][major] Switch")
        self.assertIsNotNone(dms_env)
        assert dms_env is not None
        self.assertEqual(dms_env.code, "DMS_001_IDSW")

    def test_vanohub_aliases_resolve_onto_cvat_di_ext_ssot_and_reject_unknown(self) -> None:
        self.assertEqual(map_code_to_primary_category("EXI-FP"), "E1")
        self.assertEqual(map_code_to_primary_category("CLS-WRG"), "E2")
        self.assertEqual(map_code_to_primary_category("POS-SHIFT"), "E3")
        self.assertEqual(map_code_to_primary_category("DIM-SIZE"), "E3")
        self.assertEqual(map_code_to_primary_category("ROT-YAW"), "E3")
        self.assertEqual(map_code_to_primary_category("BND-DRIFT"), "E3")
        self.assertEqual(map_code_to_primary_category("ATR-WRG"), "E4")
        self.assertEqual(map_code_to_primary_category("OCC-WRG"), "E4")
        self.assertEqual(map_code_to_primary_category("TRK-BRK"), "E6")
        self.assertEqual(map_code_to_primary_category("BDD_MISSED_PED"), "E1")
        self.assertEqual(map_code_to_primary_category("BDD_DUPLICATE_BOX"), "E1")
        self.assertEqual(map_code_to_primary_category("BDD_BOX_DRIFT"), "E3")
        self.assertEqual(map_code_to_primary_category("DMS_OCC_WRONG"), "E4")
        self.assertEqual(map_code_to_primary_category("DMS_002_TRK"), "E6")

        tax = dict(SIMPLIFIED_PRIMARY_CODES)
        self.assertIsNotNone(lookup_taxonomy_entry(tax, "CLS-WRG"))
        self.assertIsNotNone(lookup_taxonomy_entry(tax, "EXI-FP"))
        self.assertIsNotNone(lookup_taxonomy_entry(tax, "ATR-WRG"))
        self.assertIsNotNone(lookup_taxonomy_entry(tax, "BDD_BOX_DRIFT"))
        self.assertIsNone(lookup_taxonomy_entry(tax, "FOO-BAR"))

        self.assertEqual(
            normalize_new_issue_message("[cls-wrg] Wrong label", tax),
            "[CLS-WRG][major] Wrong label",
        )
        self.assertEqual(
            normalize_new_issue_message("[EXI-FP][minor] Extra box", tax),
            "[EXI-FP][major] Extra box",
        )
        self.assertEqual(
            normalize_new_issue_message("[BDD_MISSED_CAR] Missed", tax),
            "[BDD_MISSED_CAR][major] Missed",
        )
        with self.assertRaisesRegex(ValidationError, "Unknown error code"):
            normalize_new_issue_message("[FOO-BAR] Not real", tax)

        blocking = find_blocking_issues(
            [
                OpenIssue(id=1, frame=0, message="[CLS-WRG][major] Wrong class"),
                OpenIssue(id=2, frame=1, message="[FOO-BAR][major] Unknown"),
            ],
            tax,
        )
        self.assertEqual(blocking[0].reason, BlockReason.FIX)
        self.assertEqual(blocking[1].reason, BlockReason.UNKNOWN_CODE)

    def test_position_3d_mutual_exclusivity_bool_rejection_and_2d_validation(self) -> None:
        # Both slot 10 and slot 11 set -> decode_3d_binding returns (None, None)
        pos_both = [0.0] * 16
        pos_both[10] = 11.0
        pos_both[11] = 21.0
        self.assertEqual(decode_3d_binding(pos_both), (None, None))

        # Booleans in 3D position rejected
        pos_bool = [0.0] * 16
        pos_bool[10] = True  # type: ignore[assignment]
        self.assertEqual(decode_3d_binding(pos_bool), (None, None))

        job_3d = SimpleNamespace(
            id=1,
            segment=SimpleNamespace(task=SimpleNamespace(dimension=DimensionType.DIM_3D)),
        )
        with self.assertRaises(ValidationError):
            validate_3d_issue_position([True, 2.0, 3.0], job_3d, check_object_exists=False)  # type: ignore[list-item]

        # 2D position validation
        self.assertEqual(validate_2d_issue_position([10, 20, 30, 40]), [10.0, 20.0, 30.0, 40.0])
        for bad_2d in ([], [10.0], [10.0, 20.0, 30.0], [True, 20.0], [float("nan"), 1.0]):
            with self.subTest(bad_2d=bad_2d), self.assertRaises(ValidationError):
                validate_2d_issue_position(bad_2d)

    def test_validate_ruling_attributes_bounds(self) -> None:
        clean = validate_ruling_attributes(
            {"occluded": True, "count": 2, "ratio": 0.5, "empty": None, "cls": "car"}
        )
        self.assertEqual(clean["occluded"], True)
        self.assertEqual(clean["count"], 2)

        with self.assertRaises(ValueError):
            validate_ruling_attributes({f"k{i}": i for i in range(33)})
        with self.assertRaises(ValueError):
            validate_ruling_attributes({"nested": {"a": 1}})
        with self.assertRaises(ValueError):
            validate_ruling_attributes({"x": float("inf")})
        with self.assertRaises(ValueError):
            validate_ruling_attributes({"long": "a" * 256})

    def test_roster_four_eyes_blocks_annotator_overlap_and_l1_equals_l2(self) -> None:
        with self.assertRaises(ValueError):
            validate_roster_four_eyes({"annotator_id": 10, "l1_qc_id": 10, "l2_qc_id": 20, "dept_head_id": 30})
        with self.assertRaises(ValueError):
            validate_roster_four_eyes({"annotator_id": 10, "l1_qc_id": 20, "l2_qc_id": 20, "dept_head_id": 30})
        with self.assertRaises(ValueError):
            save_job_roster(501, {"annotator_id": 10, "l1_qc_id": 20, "l2_qc_id": 20})

        saved = save_job_roster(502, {"annotator_id": 10, "l1_qc_id": 20, "l2_qc_id": 30, "dept_head_id": 40})
        self.assertEqual(saved["l1_qc_id"], 20)
        self.assertEqual(saved["l2_qc_id"], 30)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_runtime_four_eyes_blocks_dual_admin_annotator_self_void_and_l1_at_l2(self) -> None:
        job = SimpleNamespace(
            id=601,
            stage="validation",
            state="in progress",
            assignee_id=20,
            segment=SimpleNamespace(
                task=SimpleNamespace(
                    id=60,
                    dimension=DimensionType.DIM_2D,
                    owner_id=40,
                    assignee_id=None,
                    project=SimpleNamespace(owner_id=10, assignee_id=None),
                )
            ),
            issues=SimpleNamespace(filter=lambda **_kw: SimpleNamespace(prefetch_related=lambda *_a: [])),
        )
        # User 10 is rostered annotator AND also project_owner / superuser (dual admin+annotator)
        save_job_roster(601, {"annotator_id": 10, "l1_qc_id": 20, "l2_qc_id": 30, "dept_head_id": 40})
        set_job_pipeline_step(601, "l1_qc", work_state="in progress")

        dual_admin_ann_req = SimpleNamespace(user=SimpleNamespace(id=10, is_superuser=True))
        with self.assertRaisesRegex(PermissionDenied, "Four-eyes violation"):
            check_four_eyes_actor_conflict(dual_admin_ann_req, job, action="not_an_issue")

        issue = SimpleNamespace(
            id=9001,
            job=job,
            owner_id=20,
            resolved=False,
            comments=[SimpleNamespace(id=1, message="[CLS-LABEL][major] Wrong class")],
        )
        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value={"group_name": "admin", "org_role": "owner"}):
            with self.assertRaisesRegex(PermissionDenied, "Four-eyes violation"):
                check_user_can_change_issue_resolution(dual_admin_ann_req, issue)
            with self.assertRaisesRegex(PermissionDenied, "Four-eyes violation"):
                check_job_can_be_accepted(job, request=dual_admin_ann_req)

        # User 20 (l1_qc) cannot accept or adjudicate once job reaches l2_qc
        job.stage = "l2_qc"
        set_job_pipeline_step(601, "l2_qc", work_state="in progress")
        l1_req = SimpleNamespace(user=SimpleNamespace(id=20, is_superuser=False))
        with self.assertRaisesRegex(PermissionDenied, "L1 QC reviewer cannot"):
            check_four_eyes_actor_conflict(l1_req, job, action="accept_job")

        # User 30 (l2_qc) CAN accept this 2D job cleanly without 3D sampling block
        l2_req = SimpleNamespace(user=SimpleNamespace(id=30, is_superuser=False))
        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value={"group_name": "user", "org_role": "maintainer"}):
            check_job_can_be_accepted(job, request=l2_req)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_closed_state_guard_and_2d_task_taxonomy(self) -> None:
        import contextlib
        from cvat_ext import views as ext_views

        job_2d = SimpleNamespace(
            id=701,
            stage="validation",
            state="in progress",
            assignee_id=20,
            segment=SimpleNamespace(
                task_id=70,
                task=SimpleNamespace(
                    id=70,
                    dimension=DimensionType.DIM_2D,
                    owner_id=40,
                    assignee_id=None,
                    project_id=7,
                    project=SimpleNamespace(id=7, owner_id=40, assignee_id=None),
                ),
            ),
        )
        save_job_roster(701, {"annotator_id": 10, "l1_qc_id": 20, "l2_qc_id": 30, "dept_head_id": 40})
        set_job_pipeline_step(701, "l1_qc", work_state="in progress")

        class _FakeComments:
            def __init__(self, items):
                self._items = items

            def all(self):
                return list(self._items)

            def order_by(self, *_args):
                return self

        class _FakeIssueQs:
            def __init__(self, obj):
                self._obj = obj

            def select_related(self, *_args):
                return self

            def filter(self, **_kwargs):
                return self

            def first(self):
                return self._obj

        resolved_issue = SimpleNamespace(
            id=8001,
            job=job_2d,
            job_id=701,
            owner_id=20,
            resolved=True,
            comments=_FakeComments(
                [
                    SimpleNamespace(id=1, message="[CLS-LABEL][major] Wrong class"),
                    SimpleNamespace(id=2, message="[RESOLVED] Verified"),
                ]
            ),
        )
        nia_issue = SimpleNamespace(
            id=8002,
            job=job_2d,
            job_id=701,
            owner_id=20,
            resolved=True,
            comments=_FakeComments(
                [
                    SimpleNamespace(id=1, message="[CLS-LABEL][major] Wrong class"),
                    SimpleNamespace(id=2, message="[NOT-AN-ISSUE] False alarm"),
                ]
            ),
        )

        view = ext_views.IssueQcTransitionView()
        l1_user = SimpleNamespace(id=20, username="l1_user", is_superuser=False, is_staff=False)

        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value={"group_name": "user", "org_role": "supervisor"}), \
                mock.patch.object(ext_views.transaction, "atomic", contextlib.nullcontext), \
                mock.patch.object(ext_views, "_check_issue_update_access"):
            # Already resolved -> not_an_issue must be blocked until reopened
            with mock.patch.object(ext_views.models.Issue.objects, "select_for_update", return_value=_FakeIssueQs(resolved_issue)):
                with self.assertRaisesRegex(ValidationError, "already resolved"):
                    view.post(SimpleNamespace(user=l1_user, data={"transition": "not_an_issue"}), 8001)

            # Already not-an-issue -> resolve must be blocked until reopened
            with mock.patch.object(ext_views.models.Issue.objects, "select_for_update", return_value=_FakeIssueQs(nia_issue)):
                with self.assertRaisesRegex(ValidationError, "already marked as not an issue"):
                    view.post(SimpleNamespace(user=l1_user, data={"transition": "resolve"}), 8002)

            # Invalid ruling_attributes (nested dict) rejected on adjudicate_ruling
            open_esc = SimpleNamespace(
                id=8003,
                job=job_2d,
                job_id=701,
                owner_id=10,
                resolved=False,
                comments=_FakeComments([SimpleNamespace(id=1, message="[CLS-UNK][major] Unknown")]),
            )
            with mock.patch.object(ext_views.models.Issue.objects, "select_for_update", return_value=_FakeIssueQs(open_esc)):
                with self.assertRaises(ValidationError):
                    view.post(
                        SimpleNamespace(
                            user=l1_user,
                            data={
                                "transition": "adjudicate_ruling",
                                "ruling_label": "car",
                                "ruling_attributes": {"bad": {"nested": True}},
                            },
                        ),
                        8003,
                    )

        # 2D-only task resolves capabilities on IssueTaxonomyView.get(task_id=70)
        class _FakeJobQs:
            def select_related(self, *_args):
                return self

            def filter(self, **_kwargs):
                return self

            def order_by(self, *_args):
                return [job_2d]

        tax_view = ext_views.IssueTaxonomyView()
        fake_req = SimpleNamespace(user=l1_user, query_params={"task_id": "70"})
        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value={"group_name": "user", "org_role": "supervisor"}), \
                mock.patch.object(ext_views.models.Job, "objects", _FakeJobQs()), \
                mock.patch.object(ext_views.JobPermission, "create_scope_view", return_value=SimpleNamespace(check_access=lambda: SimpleNamespace(allow=True, reasons=[]))):
            resp = tax_view.get(fake_req)
            self.assertEqual(resp.data["user_role"], "l1_qc")
            self.assertTrue(resp.data["can_flag"])
            self.assertEqual(resp.data["job_id"], 701)
