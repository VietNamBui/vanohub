# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

import importlib.util
import math
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

if importlib.util.find_spec("cvat_ext") is None:
    _BACKEND_DIR = str(Path(__file__).resolve().parents[2])
    if _BACKEND_DIR not in sys.path:
        sys.path.insert(0, _BACKEND_DIR)

from django.conf import settings as dj_settings

if not dj_settings.configured:
    dj_settings.configure(
        SECRET_KEY="test-secret-key-for-precedents-and-3way",
        ISSUE_GATE_ENABLED=True,
        ISSUE_GATE_TAXONOMY_PATH=None,
        ISSUE_GATE_JOB_TAXONOMY_FILE=None,
        ISSUE_GATE_UNTYPED_POLICY="allow",
        QC_DEFAULT_CONFIG_PATH=None,
        REST_FRAMEWORK={},
        INSTALLED_APPS=["django.contrib.auth", "django.contrib.contenttypes"],
        CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
    )

from rest_framework.test import APIRequestFactory, force_authenticate

from cvat_ext import precedents, synthetic_eval, views
from cvat_ext.issue_outcomes import _index_rows_by_track_frame, compute_three_way_diff_matrix


def _row(tid: int, frame: int, *, cx=10.0, cy=2.0, cz=0.8, l=4.5, w=1.8, h=1.5, yaw=0.0, label="Car"):
    return {
        "id": tid,
        "label": label,
        "attributes": {},
        "shapes": [
            {
                "frame": frame,
                "outside": False,
                "occluded": False,
                "attributes": {},
                "points": [cx, cy, cz, 0.0, 0.0, yaw, l, w, h],
            }
        ],
    }


class PrecedentsEngineTests(unittest.TestCase):
    def setUp(self):
        precedents.clear_precedent_mock_store()
        self.db_patch = mock.patch.object(precedents, "_db_available", return_value=False)
        self.db_patch.start()

    def tearDown(self):
        self.db_patch.stop()
        precedents.clear_precedent_mock_store()

    def test_extract_situation_tags_from_telemetry_and_text(self):
        tags = precedents.extract_situation_tags(
            label="Truck",
            occluded=True,
            points_count=8,
            range_m=62.5,
            text="Trailer hitch cropped near guardrail",
            extra_tags=["Edge of Range"],
        )
        self.assertIn("occluded", tags)
        self.assertIn("sparse_points", tags)
        self.assertIn("edge_of_range", tags)
        self.assertIn("truck", tags)
        self.assertIn("trailer", tags)

    def test_match_precedents_ranks_top3_with_reasons(self):
        p1 = precedents.create_or_update_precedent(
            code="PREC-0001",
            defect_code="LOC-EXT",
            object_label="Truck",
            situation_tags=["occluded", "trailer"],
            decision="Do not extend box past visible cab + trailer seam",
            guideline_rule="Keep tight extent when trailer occluded",
            use_db=False,
        )
        p2 = precedents.create_or_update_precedent(
            code="PREC-0002",
            defect_code="LOC-EXT",
            object_label="Car",
            situation_tags=["sparse_points", "edge_of_range"],
            decision="Use prior-frame extent when <15 LiDAR returns at range",
            guideline_rule="Propagate Car extent above 50m",
            use_db=False,
        )
        p3 = precedents.create_or_update_precedent(
            code="PREC-0003",
            defect_code="ROT-FLIP",
            object_label="Car",
            situation_tags=["flipped_heading"],
            decision="Verify travel velocity before flipping 180",
            guideline_rule="Check trajectory before yaw inversion",
            use_db=False,
        )
        hits = precedents.match_precedents(
            defect_code="LOC-EXT",
            label="Truck",
            situation_tags=["occluded", "trailer"],
            query="trailer occluded cab",
            limit=3,
            candidates=[p3, p2, p1],
        )
        self.assertGreaterEqual(len(hits), 1)
        self.assertEqual(hits[0]["code"], "PREC-0001")
        self.assertIn("occluded", hits[0]["matched_tags"])
        self.assertTrue(any(r.startswith("defect=") for r in hits[0]["match_reasons"]))

    def test_attach_swap_and_promote_ruling_counts_citations(self):
        p1 = precedents.create_or_update_precedent(
            code="PREC-A",
            defect_code="CLS-SUB",
            object_label="Truck",
            situation_tags=["trailer"],
            decision="Semi tractor+trailer labeled Truck",
            use_db=False,
        )
        p2 = precedents.create_or_update_precedent(
            code="PREC-B",
            defect_code="CLS-SUB",
            object_label="Van",
            situation_tags=["occluded"],
            decision="Sprinter classified as Van",
            use_db=False,
        )
        res1 = precedents.attach_precedent_to_issue(101, p1["id"])
        self.assertEqual(res1["citation_count"], 1)
        # Re-attaching a different precedent decrements p1 and increments p2
        res2 = precedents.attach_precedent_to_issue(101, p2["id"])
        self.assertEqual(res2["citation_count"], 1)
        self.assertEqual(precedents._find_precedent(p1["id"])["citation_count"], 0)

        status = precedents.mark_issue_unmatched_precedent(202)
        self.assertEqual(status, "unmatched_escalated")

        promoted = precedents.promote_issue_ruling_to_precedent(
            202,
            task_id=14,
            defect_code="LOC-EXT",
            object_label="Cyclist",
            situation_tags=["occluded", "edge_of_range"],
            ruling_label="Keep Tight Extent",
            ruling_note="Do not extrapolate cyclist past 55m clutter",
            guideline_rule="Keep tight extent when cyclist occluded beyond 55m",
        )
        self.assertIsNotNone(promoted)
        self.assertIn("Keep Tight Extent", promoted["decision"])
        info = precedents.get_issue_precedent_info(202)
        self.assertEqual(info["precedent_match_status"], "created_new")
        self.assertEqual(info["cited_precedent"]["citation_count"], 1)

    def test_detect_conflicts_and_reopen_metrics(self):
        p1 = precedents.create_or_update_precedent(
            code="PREC-X1",
            defect_code="LOC-EXT",
            object_label="Truck",
            situation_tags=["occluded", "trailer"],
            decision="Extend box to include inferred trailer rear",
            use_db=False,
        )
        p2 = precedents.create_or_update_precedent(
            code="PREC-X2",
            defect_code="LOC-EXT",
            object_label="Truck",
            situation_tags=["occluded"],
            decision="Crop box tightly at last visible return",
            use_db=False,
        )
        conflicts = precedents.detect_precedent_conflicts([p1, p2])
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["reason"], "overlapping_tags_divergent_decision")

        metrics = precedents.compute_precedent_metrics(
            precedents=[p1, p2],
            issue_rows=[
                {"issue_id": 1, "defect_code": "LOC-EXT", "is_reopened": False, "cited_precedent_code": "PREC-X1", "precedent_match_status": "matched"},
                {"issue_id": 2, "defect_code": "LOC-EXT", "is_reopened": False, "cited_precedent_code": "PREC-X1", "precedent_match_status": "matched"},
                {"issue_id": 3, "defect_code": "LOC-EXT", "is_reopened": True, "cited_precedent_code": "", "precedent_match_status": ""},
                {"issue_id": 4, "defect_code": "LOC-EXT", "is_reopened": True, "cited_precedent_code": "", "precedent_match_status": "unmatched_escalated"},
            ],
        )
        self.assertEqual(metrics["cited_issues_count"], 2)
        self.assertEqual(metrics["uncited_issues_count"], 2)
        self.assertEqual(metrics["cited_reopen_rate"], 0.0)
        self.assertEqual(metrics["uncited_reopen_rate"], 1.0)
        self.assertEqual(metrics["unmatched_escalated_count"], 1)
        self.assertEqual(metrics["conflicts_count"], 1)


class ThreeWayDiffMatrixTests(unittest.TestCase):
    def test_classifies_all_five_buckets_and_detects_systematic_bias(self):
        # 1: unchanged (S0 == S1 == S2)
        # 2: good_work (S0 wrong -> S1 fixed -> S2 kept)
        # 3: missed_error (S0 == S1 wrong yaw -> S2 fixed)
        # 4: made_worse_reverted (S0 good -> S1 bad -> S2 reverted to S0)
        # 5: disagreement (S0 != S1 != S2 != S0; also +length vs S1)
        # 6: missed_error with +length (+0.8m) so size_dl shows systematic_misunderstanding
        s0 = [
            _row(1, 0, l=4.5),
            _row(2, 0, cx=15.0, l=3.5),
            _row(3, 0, cx=20.0, yaw=math.pi),
            _row(4, 0, cx=25.0, l=4.5),
            _row(5, 0, cx=30.0, l=3.5, label="Truck"),
            _row(6, 0, cx=35.0, l=3.8, label="Truck"),
        ]
        s1 = [
            _row(1, 0, l=4.5),
            _row(2, 0, cx=15.0, l=4.5),
            _row(3, 0, cx=20.0, yaw=math.pi),
            _row(4, 0, cx=25.0, l=3.9),
            _row(5, 0, cx=30.0, l=4.0, label="Truck"),
            _row(6, 0, cx=35.0, l=3.8, label="Truck"),
        ]
        s2 = [
            _row(1, 0, l=4.5),
            _row(2, 0, cx=15.0, l=4.5),
            _row(3, 0, cx=20.0, yaw=0.0),
            _row(4, 0, cx=25.0, l=4.5),
            _row(5, 0, cx=30.0, l=5.1, label="Truck"),
            _row(6, 0, cx=35.0, l=4.6, label="Truck"),
        ]
        s0_idx = _index_rows_by_track_frame(s0)
        s1_idx = _index_rows_by_track_frame(s1, reference_idx=s0_idx)
        s2_idx = _index_rows_by_track_frame(s2, reference_idx=s1_idx)

        matrix = compute_three_way_diff_matrix(s0_idx, s1_idx, s2_idx)
        self.assertTrue(matrix["evaluable"])
        self.assertEqual(matrix["counts"]["unchanged"], 1)
        self.assertEqual(matrix["counts"]["good_work"], 1)
        self.assertEqual(matrix["counts"]["missed_error"], 2)
        self.assertEqual(matrix["counts"]["made_worse_reverted"], 1)
        self.assertEqual(matrix["counts"]["disagreement"], 1)
        self.assertEqual(matrix["qc_diff_total"], 4)
        self.assertEqual(matrix["disagreement_candidates"][0]["track_id"], "5")
        self.assertEqual(
            matrix["directional_patterns"]["size_dl"]["classification"],
            "systematic_misunderstanding",
        )
        self.assertGreaterEqual(matrix["directional_patterns"]["size_dl"]["directional_consistency"], 0.99)

    def test_scattered_slip_when_errors_cancel_in_opposite_directions(self):
        s0 = [_row(1, 0, l=4.0), _row(2, 0, cx=15.0, l=4.0)]
        s1 = [_row(1, 0, l=4.0), _row(2, 0, cx=15.0, l=4.0)]
        s2 = [_row(1, 0, l=4.8), _row(2, 0, cx=15.0, l=3.2)]
        matrix = compute_three_way_diff_matrix(
            _index_rows_by_track_frame(s0),
            _index_rows_by_track_frame(s1),
            _index_rows_by_track_frame(s2),
        )
        self.assertEqual(matrix["directional_patterns"]["size_dl"]["classification"], "scattered_slip")


class PrecedentsViewsAndInsightsTests(unittest.TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        precedents.clear_precedent_mock_store()

    def tearDown(self):
        precedents.clear_precedent_mock_store()

    def test_precedents_view_get_and_post(self):
        user = SimpleNamespace(id=7, username="lead", is_authenticated=True, is_superuser=True, is_staff=True)
        seeded = precedents.create_or_update_precedent(
            code="PREC-0099",
            defect_code="LOC-EXT",
            object_label="Truck",
            situation_tags=["occluded"],
            decision="Do not extend trailer past last visible return",
            guideline_rule="Keep tight extent",
            use_db=False,
        )
        with (
            mock.patch.object(precedents, "_db_available", return_value=False),
            mock.patch("cvat_ext.job_roster.get_user_qc_supervisor_job_and_task_ids", return_value=({12}, {4})),
        ):
            req_post = self.factory.post(
                "/api/server/precedents/",
                {
                    "defect_code": "ROT-FLIP",
                    "object_label": "Car",
                    "situation_tags": ["flipped_heading"],
                    "decision": "Verify motion before flipping 180",
                    "guideline_rule": "Use trajectory check",
                },
                format="json",
            )
            force_authenticate(req_post, user=user)
            resp_post = views.PrecedentsView.as_view()(req_post)
            self.assertEqual(resp_post.status_code, 201)
            self.assertEqual(resp_post.data["defect_code"], "ROT-FLIP")

            req_get = self.factory.get(
                "/api/server/precedents/?defect_code=LOC-EXT&label=Truck&tags=occluded&limit=3"
            )
            force_authenticate(req_get, user=user)
            resp_get = views.PrecedentsView.as_view()(req_get)
            self.assertEqual(resp_get.status_code, 200)
            self.assertEqual(resp_get.data["matches"][0]["code"], seeded["code"])

    def test_issue_cite_precedent_view_attaches_and_escalates(self):
        user = SimpleNamespace(id=5, username="l1qc", is_authenticated=True, is_superuser=False, is_staff=False)
        fake_job = SimpleNamespace(id=12, segment=SimpleNamespace(task_id=4, task=SimpleNamespace(project_id=2)))
        fake_issue = SimpleNamespace(
            id=88,
            job_id=12,
            owner_id=5,
            frame=0,
            job=fake_job,
            comments=SimpleNamespace(all=lambda: []),
        )
        with (
            mock.patch.object(views.models.Issue.objects, "select_related") as sel_rel,
            mock.patch.object(views, "_get_authorized_job", return_value=fake_job),
            mock.patch.object(views, "user_can_flag_issues", return_value=True),
            mock.patch.object(views, "_safe_actor_role", return_value="l1_qc"),
            mock.patch.object(views, "append_qc_event"),
            mock.patch.object(precedents, "_db_available", return_value=False),
        ):
            sel_rel.return_value.filter.return_value.first.return_value = fake_issue
            req = self.factory.post(
                "/api/issues/88/cite-precedent/",
                {"unmatched_escalated": True},
                format="json",
            )
            force_authenticate(req, user=user)
            resp = views.IssueCitePrecedentView.as_view()(req, issue_id=88)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.data["precedent_match_status"], "unmatched_escalated")

    def test_compute_team_quality_insights_aggregates_consistency_and_escape(self):
        snaps = {
            "S0": {"rows": [_row(1, 0, l=4.0)]},
            "S1": {"rows": [_row(1, 0, l=4.0)]},
            "S2": {"rows": [_row(1, 0, l=4.5)]},
            "S3": {"rows": [_row(1, 0, l=4.8)]},
        }
        fake_job = SimpleNamespace(id=30, segment=SimpleNamespace(task_id=4))
        fake_issues = [
            SimpleNamespace(
                id=1,
                owner=SimpleNamespace(username="l1_a"),
                comments=SimpleNamespace(all=lambda: []),
                qc_category_meta=SimpleNamespace(
                    defect_code="LOC-EXT",
                    unclear_aspect="occlusion",
                    ruling_label="Keep Tight",
                    lifecycle_status="resolved",
                    precedent_match_status="matched",
                    cited_precedent=SimpleNamespace(code="PREC-0001"),
                ),
            ),
            SimpleNamespace(
                id=2,
                owner=SimpleNamespace(username="l1_b"),
                comments=SimpleNamespace(all=lambda: []),
                qc_category_meta=SimpleNamespace(
                    defect_code="LOC-EXT",
                    unclear_aspect="occlusion",
                    ruling_label="Extend Past",
                    lifecycle_status="reopened",
                    precedent_match_status="",
                    cited_precedent=None,
                ),
            ),
        ]

        class _FakeIssueQS(list):
            def select_related(self, *_a, **_kw):
                return self

            def prefetch_related(self, *_a, **_kw):
                return self

        with (
            mock.patch.object(views.models.Job.objects, "filter") as j_filter,
            mock.patch.object(views.models.Issue.objects, "filter", return_value=_FakeIssueQS(fake_issues)),
            mock.patch("cvat_ext.snapshots.list_snapshots", return_value=snaps),
            mock.patch.object(precedents, "_db_available", return_value=False),
        ):
            j_filter.return_value.select_related.return_value.order_by.return_value = [fake_job]
            res = views.compute_team_quality_insights({4}, {30}, task_id=4)

        self.assertEqual(res["three_way_diff"]["jobs_evaluated"], 1)
        self.assertEqual(res["three_way_diff"]["counts"]["missed_error"], 1)
        self.assertEqual(res["reviewer_consistency"]["l1_vs_l2_jobs"], 1)
        self.assertEqual(res["reviewer_consistency"]["shared_ruling_groups"], 1)
        self.assertEqual(res["reviewer_consistency"]["ruling_agreement_rate"], 0.0)
        self.assertEqual(res["reviewer_consistency"]["disagreeing_groups"][0]["group"], "LOC-EXT::occlusion")
        self.assertEqual(res["precedent_metrics"]["cited_reopen_rate"], 0.0)
        self.assertEqual(res["precedent_metrics"]["uncited_reopen_rate"], 1.0)
        self.assertNotIn("provisional_live", res["three_way_diff"])

    def test_compute_team_quality_insights_falls_back_to_live_rows_without_s2(self):
        from cvat_ext.issue_outcomes import compute_four_pillars

        snaps = {
            "S0": {"rows": [_row(1, 0, l=4.0), _row(2, 0, cx=15.0, l=3.6)]},
            "S1": {"rows": [_row(1, 0, l=4.0), _row(2, 0, cx=15.0, l=4.5)]},
        }
        live_rows = [_row(1, 0, l=4.6), _row(2, 0, cx=15.0, l=4.5)]
        fake_job = SimpleNamespace(id=15, _meta=object(), segment=SimpleNamespace(task_id=14))

        class _FakeIssueQS(list):
            def select_related(self, *_a, **_kw):
                return self

            def prefetch_related(self, *_a, **_kw):
                return self

        with (
            mock.patch.object(views.models.Job.objects, "filter") as j_filter,
            mock.patch.object(views.models.Issue.objects, "filter", return_value=_FakeIssueQS([])),
            mock.patch("cvat_ext.snapshots.list_snapshots", return_value=snaps),
            mock.patch("cvat_ext.snapshots.job_rows", return_value=live_rows) as mock_job_rows,
            mock.patch.object(precedents, "_db_available", return_value=False),
        ):
            j_filter.return_value.select_related.return_value.order_by.return_value = [fake_job]
            res = views.compute_team_quality_insights({14}, {15}, task_id=14)

        mock_job_rows.assert_called_once_with(fake_job)
        self.assertEqual(res["three_way_diff"]["jobs_evaluated"], 1)
        self.assertTrue(res["three_way_diff"].get("provisional_live"))
        self.assertEqual(res["three_way_diff"]["counts"]["missed_error"], 1)
        self.assertEqual(res["three_way_diff"]["counts"]["good_work"], 1)
        self.assertEqual(res["reviewer_consistency"]["l1_vs_l2_jobs"], 0)

        pillars = compute_four_pillars(snaps, live_rows, [])
        self.assertTrue(pillars["three_way_diff"]["evaluable"])
        self.assertTrue(pillars["three_way_diff"].get("provisional_live"))


class SyntheticBenchmarkTests(unittest.TestCase):
    def test_synthetic_benchmarks_run_cleanly(self):
        with mock.patch.object(precedents, "_db_available", return_value=False):
            results = synthetic_eval.run_all_synthetic_benchmarks()
        self.assertGreater(results["detection"]["detection_recall_pct"], 50.0)
        self.assertEqual(results["detection"]["clean_tracks_false_flagged"], 0)
        self.assertEqual(results["precedent_matching"]["top3_hit_rate_pct"], 100.0)
        self.assertTrue(results["three_way_diff"]["evaluable"])
        self.assertEqual(
            results["three_way_diff"]["directional_patterns"]["size_dl"]["classification"],
            "systematic_misunderstanding",
        )


if __name__ == "__main__":
    unittest.main()
