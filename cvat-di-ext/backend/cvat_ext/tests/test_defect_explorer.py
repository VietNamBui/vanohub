# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

import datetime
import importlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from django.conf import settings as dj_settings

if not dj_settings.configured:
    dj_settings.configure(
        SECRET_KEY="test-secret-key-for-defect-explorer",
        ISSUE_GATE_ENABLED=True,
        ISSUE_GATE_TAXONOMY_PATH=None,
        ISSUE_GATE_JOB_TAXONOMY_FILE=None,
        ISSUE_GATE_UNTYPED_POLICY="block",
        QC_DEFAULT_CONFIG_PATH=None,
        REST_FRAMEWORK={},
        INSTALLED_APPS=[
            "django.contrib.auth",
            "django.contrib.contenttypes",
        ],
        CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
    )

from rest_framework.test import APIRequestFactory

from cvat_ext import issue_category
from cvat_ext.issue_domain import encode_3d_position


def _make_fake_cvat_modules(fake_models):
    fake_perms = SimpleNamespace(
        IssuePermission=SimpleNamespace(
            Scopes=SimpleNamespace(UPDATE="update"),
            create=lambda *a, **kw: SimpleNamespace(check_access=lambda: SimpleNamespace(allow=True, reasons=[])),
        ),
        JobPermission=SimpleNamespace(
            create_scope_list=lambda req: SimpleNamespace(filter=lambda qs: qs),
            create_scope_view=lambda req, job: SimpleNamespace(
                check_access=lambda: SimpleNamespace(allow=True, reasons=[])
            ),
        ),
    )
    fake_iam = SimpleNamespace(get_iam_context=lambda *a, **kw: {})
    fake_serializers = SimpleNamespace(
        CommentReadSerializer=lambda obj, context=None: SimpleNamespace(
            data={"id": getattr(obj, "id", 1), "message": getattr(obj, "message", "")}
        ),
    )
    return {
        "cvat": SimpleNamespace(),
        "cvat.urls": SimpleNamespace(urlpatterns=[]),
        "cvat.apps": SimpleNamespace(),
        "cvat.apps.engine": SimpleNamespace(
            models=fake_models,
            permissions=fake_perms,
            serializers=fake_serializers,
        ),
        "cvat.apps.engine.models": fake_models,
        "cvat.apps.engine.permissions": fake_perms,
        "cvat.apps.engine.serializers": fake_serializers,
        "cvat.apps.iam": SimpleNamespace(permissions=fake_iam),
        "cvat.apps.iam.permissions": fake_iam,
    }


def _ensure_ext_views(fake_models):
    import cvat_ext

    existing = sys.modules.get("cvat_ext.views") or getattr(cvat_ext, "views", None)
    if existing is not None:
        sys.modules.setdefault("cvat_ext.views", existing)
        return existing
    with mock.patch.dict("sys.modules", _make_fake_cvat_modules(fake_models)):
        mod = importlib.import_module("cvat_ext.views")
    sys.modules["cvat_ext.views"] = mod
    return mod


class _FakeQuerySet:
    def __init__(self, items):
        self._items = list(items)

    def select_related(self, *args, **kwargs):
        return self

    def prefetch_related(self, *args, **kwargs):
        return self

    def filter(self, *args, **kwargs):
        items = self._items
        if "id" in kwargs:
            target_id = kwargs["id"]
            items = [x for x in items if getattr(x, "id", None) == target_id]
        if "segment__task_id" in kwargs:
            tid = kwargs["segment__task_id"]
            items = [
                x
                for x in items
                if getattr(getattr(x, "segment", None), "task_id", None) == tid
            ]
        if "segment__task__project_id" in kwargs:
            pid = kwargs["segment__task__project_id"]
            items = [
                x
                for x in items
                if getattr(getattr(getattr(x, "segment", None), "task", None), "project_id", None) == pid
            ]
        if "segment__task__dimension__iexact" in kwargs:
            dim = str(kwargs["segment__task__dimension__iexact"]).lower()
            items = [
                x
                for x in items
                if str(getattr(getattr(getattr(x, "segment", None), "task", None), "dimension", "")).lower() == dim
            ]
        return _FakeQuerySet(items)

    def select_for_update(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def values_list(self, field, flat=False):
        if flat:
            return [getattr(x, field) for x in self._items]
        return [(getattr(x, field),) for x in self._items]

    def first(self):
        return self._items[0] if self._items else None

    def all(self):
        return list(self._items)

    def __iter__(self):
        return iter(self._items)

    def __len__(self):
        return len(self._items)


class _DummyTransactionAtomic:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class DefectExplorerBackendTests(unittest.TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        issue_category.clear_issue_category_cache()

    def tearDown(self):
        issue_category.clear_issue_category_cache()

    def _build_fixture_jobs(self):
        now = datetime.datetime(2026, 11, 13, 5, 0, 0, tzinfo=datetime.timezone.utc)
        proj = SimpleNamespace(id=1, name="AV Perception", owner_id=99, assignee_id=None)
        task1 = SimpleNamespace(
            id=10,
            name="Highway 3D",
            dimension="3d",
            project=proj,
            project_id=1,
            owner_id=99,
            assignee_id=None,
        )
        task2 = SimpleNamespace(
            id=20,
            name="Urban 3D",
            dimension="3d",
            project=proj,
            project_id=1,
            owner_id=99,
            assignee_id=None,
        )

        # Issue 101: E3 reopened, prelabel, annotator_error, bound to track 55 on frame 12
        iss101 = SimpleNamespace(
            id=101,
            job_id=1001,
            frame=12,
            resolved=False,
            position=encode_3d_position([1, 2, 0, 0, 0, 0, 4, 2, 1.5], track_id=55),
            owner=SimpleNamespace(id=2, username="l1_reviewer"),
            owner_id=2,
            created_date=now - datetime.timedelta(hours=10),
            updated_date=now - datetime.timedelta(hours=2),
            comments=SimpleNamespace(
                all=lambda: [
                    SimpleNamespace(
                        id=1,
                        message="[E3][major][REF:auto:E3:t55:hdg] Heading flipped 180 deg [PARAMS:yaw_deg=178;sub_code=GEO-HDG] [FRAMES:10-20]",
                    ),
                    SimpleNamespace(id=2, message="[ADDRESSED] Fixed heading"),
                    SimpleNamespace(id=3, message="[REOPENED] Still reversed at frame 15"),
                ],
                order_by=lambda *_: SimpleNamespace(
                    all=lambda: [
                        SimpleNamespace(
                            id=1,
                            message="[E3][major][REF:auto:E3:t55:hdg] Heading flipped 180 deg [PARAMS:yaw_deg=178;sub_code=GEO-HDG] [FRAMES:10-20]",
                        ),
                        SimpleNamespace(id=2, message="[ADDRESSED] Fixed heading"),
                        SimpleNamespace(id=3, message="[REOPENED] Still reversed at frame 15"),
                    ]
                ),
            ),
        )
        # Issue 102: E2 disputed + adjudicated ruling precedent, human_qc, guideline_gap
        iss102 = SimpleNamespace(
            id=102,
            job_id=1001,
            frame=24,
            resolved=False,
            position=encode_3d_position([5, 1, 0, 0, 0, 0, 1, 1, 1.8], track_id=77),
            owner=SimpleNamespace(id=2, username="l1_reviewer"),
            owner_id=2,
            created_date=now - datetime.timedelta(hours=6),
            updated_date=now - datetime.timedelta(hours=1),
            comments=SimpleNamespace(
                all=lambda: [
                    SimpleNamespace(
                        id=10,
                        message="[CLS-UNK][major][REF:manual:t77:cls] Unclear vulnerable road user [PARAMS:sub_code=CLS-UNK]",
                    ),
                    SimpleNamespace(
                        id=11,
                        message='[REOPENED][RULING:class=Cyclist;attrs={"occluded":"partial"}] Ruling (l1_qc): Set label to "Cyclist" — Pedals visible in LiDAR',
                    ),
                ],
                order_by=lambda *_: SimpleNamespace(all=lambda: []),
            ),
        )
        # Issue 103: E1 disputed by annotator, open dispute
        iss103 = SimpleNamespace(
            id=103,
            job_id=1001,
            frame=30,
            resolved=False,
            position=encode_3d_position([0, 0, 0, 0, 0, 0, 0, 0, 0]),
            owner=SimpleNamespace(id=2, username="l1_reviewer"),
            owner_id=2,
            created_date=now - datetime.timedelta(hours=4),
            updated_date=now - datetime.timedelta(minutes=30),
            comments=SimpleNamespace(
                all=lambda: [
                    SimpleNamespace(
                        id=20,
                        message="[E1][major][REF:preqc:E1:miss] Missing far vehicle [PARAMS:sub_code=EXI-MISS] [FRAMES:30-35]",
                    ),
                    SimpleNamespace(
                        id=21,
                        message="[ADDRESSED] Dispute: Ghost reflection not real car [PARAMS:source=ann]",
                    ),
                ],
                order_by=lambda *_: SimpleNamespace(all=lambda: []),
            ),
        )
        # Issue 104: E6 resolved qc_fixed
        iss104 = SimpleNamespace(
            id=104,
            job_id=1002,
            frame=5,
            resolved=True,
            position=encode_3d_position([2, 3, 0, 0, 0, 0, 4, 2, 1.5], shape_id=88),
            owner=SimpleNamespace(id=3, username="l2_reviewer"),
            owner_id=3,
            created_date=now - datetime.timedelta(hours=12),
            updated_date=now - datetime.timedelta(hours=3),
            comments=SimpleNamespace(
                all=lambda: [
                    SimpleNamespace(id=30, message="[E6][minor] Track jump [PARAMS:sub_code=TRK-JUMP]"),
                    SimpleNamespace(id=31, message="[QC-FIXED] Smoothed keyframe"),
                ],
                order_by=lambda *_: SimpleNamespace(all=lambda: []),
            ),
        )
        # Issue 105: E4 dismissed_fp (prelabel-fp)
        iss105 = SimpleNamespace(
            id=105,
            job_id=1002,
            frame=8,
            resolved=True,
            position=encode_3d_position([0, 0, 0, 0, 0, 0, 2, 2, 1.5], track_id=99),
            owner=SimpleNamespace(id=2, username="l1_reviewer"),
            owner_id=2,
            created_date=now - datetime.timedelta(hours=8),
            updated_date=now - datetime.timedelta(hours=4),
            comments=SimpleNamespace(
                all=lambda: [
                    SimpleNamespace(id=40, message="[E4][minor][REF:auto:E4:t99:attr] Wrong occluded flag"),
                    SimpleNamespace(id=41, message="[PRELABEL-FP] Sensor noise"),
                ],
                order_by=lambda *_: SimpleNamespace(all=lambda: []),
            ),
        )

        # Seed IssueCategoryMeta fallback cache with root_cause & ruling metadata
        issue_category._MOCK_ISSUE_META[101] = {
            "category": "prelabel",
            "source": "auto",
            "defect_code": "GEO-HDG",
            "ref_key": "auto:E3:t55:hdg",
            "is_dismissed_fp": False,
            "dismissed_by_id": None,
            "dismissed_by": None,
            "dismiss_reason": "",
            "dismissed_at": None,
            "ruling_attributes": {"root_cause": "annotator_error"},
        }
        issue_category._MOCK_ISSUE_META[102] = {
            "category": "human_qc",
            "source": "clarification",
            "defect_code": "CLS-UNK",
            "ref_key": "manual:t77:cls",
            "is_dismissed_fp": False,
            "dismissed_by_id": None,
            "dismissed_by": None,
            "dismiss_reason": "",
            "dismissed_at": None,
            "ruling_attributes": {"occluded": "partial", "root_cause": "guideline_gap"},
        }
        issue_category._MOCK_ISSUE_META[103] = {
            "category": "prelabel",
            "source": "preqc",
            "defect_code": "EXI-MISS",
            "ref_key": "preqc:E1:miss",
            "is_dismissed_fp": False,
            "dismissed_by_id": None,
            "dismissed_by": None,
            "dismiss_reason": "",
            "dismissed_at": None,
            "ruling_attributes": {"root_cause": "prelabel_bias"},
        }

        ann1 = SimpleNamespace(id=10, username="alice_ann")
        ann2 = SimpleNamespace(id=11, username="bob_ann")
        job1 = SimpleNamespace(
            id=1001,
            stage="annotation",
            state="rejected",
            assignee=ann1,
            assignee_id=10,
            segment=SimpleNamespace(task=task1, task_id=10, start_frame=0, stop_frame=49),
            issues=SimpleNamespace(all=lambda: [iss101, iss102, iss103]),
        )
        job2 = SimpleNamespace(
            id=1002,
            stage="validation",
            state="in progress",
            assignee=SimpleNamespace(id=2, username="l1_reviewer"),
            assignee_id=2,
            segment=SimpleNamespace(task=task2, task_id=20, start_frame=0, stop_frame=49),
            issues=SimpleNamespace(all=lambda: [iss104, iss105]),
        )
        return task1, task2, job1, job2, [iss101, iss102, iss103, iss104, iss105]

    def test_defect_analytics_unscoped_rbac_and_taxonomy(self):
        _, _, job1, job2, _ = self._build_fixture_jobs()
        fake_models = SimpleNamespace(
            Job=SimpleNamespace(objects=_FakeQuerySet([job1, job2])),
            Task=mock.MagicMock(),
            Issue=mock.MagicMock(),
            Comment=mock.MagicMock(),
            Project=mock.MagicMock(),
            Segment=mock.MagicMock(),
        )
        ext_views = _ensure_ext_views(fake_models)
        with mock.patch.dict("sys.modules", _make_fake_cvat_modules(fake_models)):
            DefectAnalyticsView = ext_views.DefectAnalyticsView

            view = DefectAnalyticsView.as_view()

            def _role_for_l1(req, jb):
                # User is l1_qc on job1, only annotator on job2
                return "l1_qc" if jb.id == 1001 else "annotator"

            with mock.patch.object(ext_views, "models", fake_models), \
                 mock.patch.object(ext_views, "JobPermission", _make_fake_cvat_modules(fake_models)["cvat.apps.engine.permissions"].JobPermission), \
                 mock.patch.object(ext_views, "compute_defect_analytics", return_value={
                     "scope": {"project_id": None, "task_id": None, "job_id": None},
                     "total_jobs": 1,
                     "total_frames": 50,
                     "total_tracks": 2,
                     "total_cuboid_frames": 100,
                     "total_issues": 3,
                     "detached_track_issues": 0,
                     "rates": {
                         "track_defect_rate": 0.5,
                         "defective_tracks": 1,
                         "cuboid_frame_defect_rate": 0.01,
                         "defective_cuboid_frames": 1,
                         "missing_object_density": 0.02,
                         "missing_objects": 1,
                     },
                     "by_code": [],
                 }) as comp_mock:
                # 1) L1 QC gets 200 scoped strictly to job 1001 (not job 1002 where annotator)
                with mock.patch.object(ext_views, "resolve_user_qc_role", side_effect=_role_for_l1):
                    req = self.factory.get("/api/server/defect-analytics")
                    req.user = SimpleNamespace(id=2, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False)
                    resp = view(req)
                    self.assertEqual(resp.status_code, 200)
                    comp_mock.assert_called_once()
                    _, kw = comp_mock.call_args
                    self.assertEqual(kw["job_ids"], [1001])

                # 2) Annotator-only user gets 403 PermissionDenied
                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value="annotator"):
                    req_ann = self.factory.get("/api/server/defect-analytics")
                    req_ann.user = SimpleNamespace(id=10, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False)
                    resp_ann = view(req_ann)
                    self.assertEqual(resp_ann.status_code, 403)

                # 3) Unassigned non-staff user gets 403 PermissionDenied
                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value=None):
                    req_un = self.factory.get("/api/server/defect-analytics")
                    req_un.user = SimpleNamespace(id=77, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False)
                    resp_un = view(req_un)
                    self.assertEqual(resp_un.status_code, 403)

    def test_defect_explorer_rbac_pareto_filters_scorecard_and_sanitization(self):
        _, _, job1, job2, _ = self._build_fixture_jobs()
        fake_models = SimpleNamespace(
            Job=SimpleNamespace(objects=_FakeQuerySet([job1, job2])),
            Task=mock.MagicMock(),
            Issue=mock.MagicMock(),
            Comment=mock.MagicMock(),
            Project=mock.MagicMock(),
            Segment=mock.MagicMock(),
        )

        def _roster_for_job(jb):
            if jb.id == 1001:
                return {"annotator_id": 10, "l1_qc_id": 2, "l2_qc_id": 3, "dept_head_id": 99}
            return {"annotator_id": 11, "l1_qc_id": 2, "l2_qc_id": 3, "dept_head_id": 99}

        ext_views = _ensure_ext_views(fake_models)
        with mock.patch.dict("sys.modules", _make_fake_cvat_modules(fake_models)):
            DefectExplorerView = ext_views.DefectExplorerView

            view = DefectExplorerView.as_view()

            with mock.patch.object(ext_views, "models", fake_models), \
                 mock.patch.object(ext_views, "JobPermission", _make_fake_cvat_modules(fake_models)["cvat.apps.engine.permissions"].JobPermission), \
                 mock.patch.object(ext_views, "get_effective_job_roster", side_effect=_roster_for_job), \
                 mock.patch.object(ext_views, "get_job_pipeline_step", side_effect=lambda jb: "annotator" if jb.id == 1001 else "l1_qc"), \
                 mock.patch.object(ext_views, "get_job_work_state", side_effect=lambda jb: "rejected" if jb.id == 1001 else "in progress"), \
                 mock.patch.object(ext_views, "get_job_review_round", return_value=(1, None)):
                # 1) Annotator-only blocked with 403
                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value="annotator"):
                    req_ann = self.factory.get("/api/server/defect-explorer")
                    req_ann.user = SimpleNamespace(id=10, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False)
                    self.assertEqual(view(req_ann).status_code, 403)

                # 2) L1 QC gets full explorer payload
                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value="l1_qc"), \
                     mock.patch.dict(
                         "sys.modules",
                         {
                             "django.contrib.auth": SimpleNamespace(
                                 get_user_model=lambda: SimpleNamespace(
                                     objects=SimpleNamespace(
                                         filter=lambda **kw: SimpleNamespace(
                                             only=lambda *a: [
                                                 SimpleNamespace(id=10, username="alice_ann"),
                                                 SimpleNamespace(id=11, username="bob_ann"),
                                             ]
                                         )
                                     )
                                 )
                             )
                         },
                     ):
                    req_qc = self.factory.get("/api/server/defect-explorer")
                    req_qc.user = SimpleNamespace(id=2, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False)
                    resp = view(req_qc)
                    self.assertEqual(resp.status_code, 200)
                    data = resp.data
                    self.assertEqual(data["privacy_mode"], "metadata_only_no_screenshots")
                    self.assertEqual(data["total"], 5)
                    self.assertEqual(len(data["items"]), 5)

                    # Zero raw marker leakage across all items
                    for it in data["items"]:
                        for field in ("plain_title", "dispute_reason", "ruling_note"):
                            val = it[field]
                            for bad in ("[PARAMS:", "[REF:", "[FRAMES:", "[ADDRESSED]", "[REOPENED]", "[RULING:", "[RESOLVED]"):
                                self.assertNotIn(bad, val)

                    # Pareto has E1..E6
                    self.assertEqual([p["category"] for p in data["pareto_by_category"]], ["E1", "E2", "E3", "E4", "E5", "E6"])
                    by_cat = {p["category"]: p for p in data["pareto_by_category"]}
                    self.assertEqual(by_cat["E1"]["total"], 1)
                    self.assertEqual(by_cat["E2"]["total"], 1)
                    self.assertEqual(by_cat["E3"]["total"], 1)
                    self.assertEqual(by_cat["E3"]["reopened"], 1)
                    self.assertEqual(by_cat["E4"]["dismissed_fp"], 1)
                    self.assertEqual(by_cat["E6"]["resolved"], 1)

                    # Scorecard
                    ann_map = {a["username"]: a for a in data["by_annotator"]}
                    self.assertEqual(ann_map["alice_ann"]["total_defects"], 3)
                    self.assertEqual(ann_map["alice_ann"]["rework_jobs"], 1)
                    self.assertEqual(ann_map["alice_ann"]["reopened_defects"], 2)
                    self.assertEqual(ann_map["alice_ann"]["disputed_defects"], 1)
                    self.assertEqual(ann_map["bob_ann"]["qc_fixed_defects"], 1)
                    self.assertEqual(ann_map["bob_ann"]["dismissed_fp_count"], 1)

                    # Root cause breakdown
                    self.assertEqual(data["by_root_cause"]["annotator_error"], 1)
                    self.assertEqual(data["by_root_cause"]["guideline_gap"], 1)
                    self.assertEqual(data["by_root_cause"]["prelabel_bias"], 1)
                    self.assertEqual(data["by_root_cause"]["unclassified"], 2)

                    # Ruling precedents
                    self.assertEqual(len(data["ruling_precedents"]), 1)
                    self.assertEqual(data["ruling_precedents"][0]["ruling_label"], "Cyclist")
                    self.assertEqual(data["ruling_precedents"][0]["root_cause"], "guideline_gap")

                    # Narrowing filters preserve Pareto across scoped jobs
                    req_f = self.factory.get("/api/server/defect-explorer?primary_category=E3&status=reopened&root_cause=annotator_error&q=flipped")
                    req_f.user = req_qc.user
                    resp_f = view(req_f)
                    self.assertEqual(resp_f.status_code, 200)
                    self.assertEqual(resp_f.data["total"], 1)
                    self.assertEqual(resp_f.data["items"][0]["issue_id"], 101)
                    self.assertEqual(sum(p["total"] for p in resp_f.data["pareto_by_category"]), 5)

    def test_defect_explorer_precedents_mode_annotator_safe_and_unassigned_blocked(self):
        _, _, job1, job2, _ = self._build_fixture_jobs()
        fake_models = SimpleNamespace(
            Job=SimpleNamespace(objects=_FakeQuerySet([job1, job2])),
            Task=mock.MagicMock(),
            Issue=mock.MagicMock(),
            Comment=mock.MagicMock(),
            Project=mock.MagicMock(),
            Segment=mock.MagicMock(),
        )

        ext_views = _ensure_ext_views(fake_models)
        with mock.patch.dict("sys.modules", _make_fake_cvat_modules(fake_models)):
            DefectExplorerView = ext_views.DefectExplorerView

            view = DefectExplorerView.as_view()

            with mock.patch.object(ext_views, "models", fake_models), \
                 mock.patch.object(ext_views, "get_task_roster", return_value={"annotator_id": 10}):
                # Annotator on task 10 gets sanitized precedents ONLY (zero scorecard, zero root_cause)
                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value="annotator"):
                    req_ann = self.factory.get("/api/server/defect-explorer?mode=precedents&task_id=10")
                    req_ann.user = SimpleNamespace(id=10, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False)
                    resp = view(req_ann)
                    self.assertEqual(resp.status_code, 200)
                    data = resp.data
                    self.assertEqual(data["privacy_mode"], "metadata_only_no_screenshots")
                    self.assertEqual(data["items"], [])
                    self.assertEqual(data["pareto_by_category"], [])
                    self.assertEqual(data["by_annotator"], [])
                    self.assertEqual(data["by_root_cause"]["annotator_error"], 0)
                    self.assertEqual(len(data["ruling_precedents"]), 1)
                    prec = data["ruling_precedents"][0]
                    self.assertEqual(prec["ruling_label"], "Cyclist")
                    self.assertEqual(prec["root_cause"], "")
                    self.assertNotIn("root_cause", prec["ruling_attributes"])
                    self.assertNotIn("owner_username", prec)
                    self.assertNotIn("reviewer_username", prec)

                # Unassigned user on task 10 gets 403
                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value=None):
                    req_un = self.factory.get("/api/server/defect-explorer?mode=precedents&task_id=10")
                    req_un.user = SimpleNamespace(id=999, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False)
                    self.assertEqual(view(req_un).status_code, 403)

    def test_root_cause_persistence_in_transition_and_roster_visibility(self):
        fake_issue = SimpleNamespace(
            id=501,
            job_id=88,
            frame=4,
            resolved=False,
            owner_id=2,
            position=encode_3d_position([1, 1, 0, 0, 0, 0, 2, 2, 1.5], track_id=5),
            job=SimpleNamespace(
                id=88,
                stage="validation",
                state="in progress",
                assignee_id=2,
                segment=SimpleNamespace(
                    task_id=10,
                    task=SimpleNamespace(id=10, dimension="3d", project=None),
                ),
            ),
            comments=SimpleNamespace(
                order_by=lambda *_: SimpleNamespace(
                    all=lambda: [SimpleNamespace(id=1, message="[E3][major] Box shifted")]
                )
            ),
            save=mock.MagicMock(),
        )
        fake_models = SimpleNamespace(
            Issue=SimpleNamespace(objects=_FakeQuerySet([fake_issue])),
            Comment=SimpleNamespace(
                objects=SimpleNamespace(
                    create=lambda **kw: SimpleNamespace(id=99, message=kw["message"])
                )
            ),
            Job=SimpleNamespace(objects=_FakeQuerySet([fake_issue.job])),
            Task=mock.MagicMock(),
            Project=mock.MagicMock(),
            Segment=mock.MagicMock(),
        )

        stored_meta = SimpleNamespace(
            issue_id=501,
            ruling_attributes={},
            save=mock.MagicMock(),
        )

        class _FakeIssueCategoryMeta:
            objects = SimpleNamespace(
                get_or_create=lambda **kw: (stored_meta, False),
                filter=lambda **kw: [stored_meta],
            )

        ext_views = _ensure_ext_views(fake_models)
        with mock.patch.dict(
            "sys.modules",
            {
                **_make_fake_cvat_modules(fake_models),
                "cvat_ext.models": SimpleNamespace(IssueCategoryMeta=_FakeIssueCategoryMeta),
            },
        ):
            IssueQcTransitionView = ext_views.IssueQcTransitionView
            JobQcRosterView = ext_views.JobQcRosterView

            view = IssueQcTransitionView.as_view()

            with mock.patch.object(ext_views, "models", fake_models), \
                 mock.patch.object(ext_views, "transaction", SimpleNamespace(atomic=_DummyTransactionAtomic)), \
                 mock.patch.object(ext_views, "_check_issue_update_access"), \
                 mock.patch.object(ext_views, "check_user_has_job_role"), \
                 mock.patch.object(ext_views, "check_user_can_change_issue_resolution"), \
                 mock.patch.object(ext_views, "check_user_can_post_comment"), \
                 mock.patch.object(ext_views, "check_user_can_mark_addressed"), \
                 mock.patch.object(ext_views, "is_issue_disputed", return_value=False), \
                 mock.patch.object(ext_views, "append_qc_event"):
                # 1) Annotator passing non-empty root_cause on addressed -> 403 PermissionDenied
                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value="annotator"):
                    req_ann = self.factory.post(
                        "/api/issues/501/qc-transition",
                        {"transition": "addressed", "detail": "Fixed", "root_cause": "prelabel_bias"},
                        format="json",
                    )
                    req_ann.user = SimpleNamespace(
                        id=10,
                        username="alice_ann",
                        is_authenticated=True,
                        is_active=True,
                        is_superuser=False,
                        is_staff=False,
                    )
                    self.assertEqual(view(req_ann, issue_id=501).status_code, 403)
                    self.assertEqual(stored_meta.ruling_attributes, {})

                # 2) L1 QC resolves with root_cause="annotator_error" -> saved in IssueCategoryMeta.ruling_attributes
                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value="l1_qc"):
                    req_qc = self.factory.post(
                        "/api/issues/501/qc-transition",
                        {"transition": "resolve", "detail": "Verified", "root_cause": "annotator_error"},
                        format="json",
                    )
                    req_qc.user = SimpleNamespace(
                        id=2,
                        username="l1_reviewer",
                        is_authenticated=True,
                        is_active=True,
                        is_superuser=False,
                        is_staff=False,
                    )
                    resp_qc = view(req_qc, issue_id=501)
                    self.assertEqual(resp_qc.status_code, 200)
                    self.assertEqual(stored_meta.ruling_attributes.get("root_cause"), "annotator_error")

                # 3) JobQcRosterView exposes root_cause to QC and hides ("") from annotator
                base_cat_map = {
                    "501": {
                        "category": "human_qc",
                        "source": "manual",
                        "defect_code": "E3",
                        "ref_key": "",
                        "is_dismissed_fp": False,
                        "dismissed_by_id": None,
                        "dismissed_by": None,
                        "dismiss_reason": "",
                        "dismissed_at": None,
                    }
                }
                with mock.patch.object(ext_views, "get_job_issue_categories_map", return_value=dict(base_cat_map)), \
                     mock.patch.object(ext_views, "get_user_qc_capabilities", return_value={
                         "can_manage_roster": False, "can_manage_senior_roster": False,
                         "can_flag": False, "can_flag_defects": False, "can_resolve": False,
                         "can_adjudicate_escalation": False, "can_review_workspace": False,
                         "can_mutate_annotations": True,
                     }):
                    # Simulate ORM job so get_job_issue_categories_map is invoked
                    with mock.patch.object(ext_views.models, "Job", fake_issue.job.__class__):
                        # QC sees root_cause
                        with mock.patch.object(ext_views, "resolve_user_qc_role", return_value="l1_qc"):
                            req_r_qc = self.factory.get("/api/jobs/88/qc-roster")
                            req_r_qc.user = SimpleNamespace(id=2, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False)
                            payload_qc = JobQcRosterView._build_payload(req_r_qc, fake_issue.job, {})
                            self.assertEqual(payload_qc["issue_categories"]["501"]["root_cause"], "annotator_error")

                        # Annotator receives ""
                        with mock.patch.object(ext_views, "resolve_user_qc_role", return_value="annotator"):
                            req_r_ann = self.factory.get("/api/jobs/88/qc-roster")
                            req_r_ann.user = SimpleNamespace(id=10, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False)
                            payload_ann = JobQcRosterView._build_payload(req_r_ann, fake_issue.job, {})
                            self.assertEqual(payload_ann["issue_categories"]["501"]["root_cause"], "")

    def test_job_snapshots_include_boxes_for_qc_and_403_for_annotator(self):
        fake_job = SimpleNamespace(
            id=88,
            segment=SimpleNamespace(task_id=10, task=SimpleNamespace(id=10, dimension="3d")),
        )
        s0_snap = {
            "job_id": 88,
            "stage": "S0",
            "captured_at": "2026-11-13T00:00:00+00:00",
            "rows": [
                {
                    "kind": "track",
                    "id": 12,
                    "label": "car",
                    "shapes": [
                        {"frame": 5, "points": [1, 2, 3, 0, 0, 0.5, 4.2, 1.8, 1.5], "outside": False},
                        {"frame": 6, "points": [9, 9, 9, 0, 0, 0, 1, 1, 1], "outside": True},
                    ],
                },
                {
                    "kind": "shape",
                    "id": "s42",
                    "label": "pedestrian",
                    "shapes": [
                        {"frame": 7, "points": [10, 11, 0, 0, 0, 0, 0.8, 0.8, 1.7], "outside": False},
                    ],
                },
            ],
        }
        s1_snap = {
            "job_id": 88,
            "stage": "S1",
            "captured_at": "2026-11-13T01:00:00+00:00",
            "rows": [
                {
                    "kind": "track",
                    "id": 12,
                    "label": "car",
                    "shapes": [
                        {"frame": 5, "points": [1.5, 2.0, 3.0, 0, 0, 0.6, 4.2, 1.8, 1.5], "outside": False},
                    ],
                },
            ],
        }
        fake_models = SimpleNamespace(
            Job=SimpleNamespace(objects=_FakeQuerySet([fake_job])),
            Task=mock.MagicMock(),
            Issue=mock.MagicMock(),
            Comment=mock.MagicMock(),
            Project=mock.MagicMock(),
            Segment=mock.MagicMock(),
        )
        ext_views = _ensure_ext_views(fake_models)
        with mock.patch.dict("sys.modules", _make_fake_cvat_modules(fake_models)):
            JobSnapshotsView = ext_views.JobSnapshotsView

            view = JobSnapshotsView.as_view()

            with mock.patch.object(ext_views, "_get_authorized_job", return_value=fake_job), \
                 mock.patch.object(ext_views, "list_snapshots", return_value={"S0": s0_snap, "S1": s1_snap}):
                # QC gets poses_by_stage with 9-float arrays
                with mock.patch.object(ext_views, "user_is_job_qc", return_value=True):
                    req = self.factory.get("/api/jobs/88/snapshots?include_boxes=1")
                    req.user = SimpleNamespace(id=2, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False)
                    resp = view(req, job_id=88)
                    self.assertEqual(resp.status_code, 200)
                    poses = resp.data["poses_by_stage"]
                    self.assertEqual(poses["S0"]["track:12:5"], [1.0, 2.0, 3.0, 0.0, 0.0, 0.5, 4.2, 1.8, 1.5])
                    self.assertEqual(poses["S0"]["track:12"], [1.0, 2.0, 3.0, 0.0, 0.0, 0.5, 4.2, 1.8, 1.5])
                    self.assertNotIn("track:12:6", poses["S0"])
                    self.assertEqual(poses["S0"]["shape:42:7"], [10.0, 11.0, 0.0, 0.0, 0.0, 0.0, 0.8, 0.8, 1.7])
                    self.assertEqual(poses["S1"]["track:12:5"], [1.5, 2.0, 3.0, 0.0, 0.0, 0.6, 4.2, 1.8, 1.5])

                # Annotator gets 403
                with mock.patch.object(ext_views, "user_is_job_qc", return_value=False):
                    req_ann = self.factory.get("/api/jobs/88/snapshots?include_boxes=1")
                    req_ann.user = SimpleNamespace(id=10, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False)
                    self.assertEqual(view(req_ann, job_id=88).status_code, 403)

    def test_defect_analytics_scoped_rbac_blocks_annotator_and_allows_supervisors(self):
        _, _, job1, job2, _ = self._build_fixture_jobs()
        fake_models = SimpleNamespace(
            Job=SimpleNamespace(objects=_FakeQuerySet([job1, job2])),
            Task=mock.MagicMock(),
            Issue=mock.MagicMock(),
            Comment=mock.MagicMock(),
            Project=mock.MagicMock(),
            Segment=mock.MagicMock(),
        )
        ext_views = _ensure_ext_views(fake_models)
        with mock.patch.dict("sys.modules", _make_fake_cvat_modules(fake_models)):
            view = ext_views.DefectAnalyticsView.as_view()

            def _fake_compute(*, job_ids, scope, taxonomy):
                return {
                    "scope": scope,
                    "total_jobs": len(job_ids),
                    "total_frames": 50 * len(job_ids),
                    "total_tracks": 2,
                    "total_cuboid_frames": 100,
                    "total_issues": 3,
                    "detached_track_issues": 0,
                    "rates": {
                        "track_defect_rate": 0.5,
                        "defective_tracks": 1,
                        "cuboid_frame_defect_rate": 0.01,
                        "defective_cuboid_frames": 1,
                        "missing_object_density": 0.02,
                        "missing_objects": 1,
                    },
                    "by_code": [],
                }

            with mock.patch.object(ext_views, "models", fake_models), \
                 mock.patch.object(ext_views, "JobPermission", _make_fake_cvat_modules(fake_models)["cvat.apps.engine.permissions"].JobPermission), \
                 mock.patch.object(ext_views, "compute_defect_analytics", side_effect=_fake_compute) as comp_mock:
                # 1) Annotator gets 403 even when ?task_id=, ?job_id=, or ?project_id= is passed
                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value="annotator"):
                    for query in (
                        "/api/server/defect-analytics?task_id=10",
                        "/api/server/defect-analytics?job_id=1001",
                        "/api/server/defect-analytics?project_id=1",
                    ):
                        req_ann = self.factory.get(query)
                        req_ann.user = SimpleNamespace(
                            id=10, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False
                        )
                        resp_ann = view(req_ann)
                        self.assertEqual(resp_ann.status_code, 403, query)

                # 2) L1 QC, L2 QC, Dept Head each get 200 on scoped ?task_id= and ?job_id=
                for sup_role in ("l1_qc", "l2_qc", "dept_head"):
                    with mock.patch.object(ext_views, "resolve_user_qc_role", return_value=sup_role):
                        for query in (
                            "/api/server/defect-analytics?task_id=10",
                            "/api/server/defect-analytics?job_id=1001",
                        ):
                            req_sup = self.factory.get(query)
                            req_sup.user = SimpleNamespace(
                                id=2, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False
                            )
                            resp_sup = view(req_sup)
                            self.assertEqual(resp_sup.status_code, 200, f"{sup_role}:{query}")
                            self.assertEqual(resp_sup.data["total_jobs"], 1)

                # 3) Mixed role across project: supervisor on job1 (1001), annotator on job2 (1002)
                comp_mock.reset_mock()
                with mock.patch.object(
                    ext_views,
                    "resolve_user_qc_role",
                    side_effect=lambda _r, jb: "l1_qc" if jb.id == 1001 else "annotator",
                ):
                    req_proj = self.factory.get("/api/server/defect-analytics?project_id=1")
                    req_proj.user = SimpleNamespace(
                        id=2, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False
                    )
                    resp_proj = view(req_proj)
                    self.assertEqual(resp_proj.status_code, 200)
                    self.assertEqual(comp_mock.call_args.kwargs["job_ids"], [1001])

                    req_j2 = self.factory.get("/api/server/defect-analytics?job_id=1002")
                    req_j2.user = req_proj.user
                    self.assertEqual(view(req_j2).status_code, 403)

    def test_defect_explorer_by_defect_code_progress_available_jobs_and_defect_code_filter(self):
        _, _, job1, job2, _ = self._build_fixture_jobs()
        fake_models = SimpleNamespace(
            Job=SimpleNamespace(objects=_FakeQuerySet([job1, job2])),
            Task=mock.MagicMock(),
            Issue=mock.MagicMock(),
            Comment=mock.MagicMock(),
            Project=mock.MagicMock(),
            Segment=mock.MagicMock(),
        )
        fake_tax = {
            "GEO-HDG": SimpleNamespace(
                owner="annotator",
                severity="critical",
                name="heading_flipped_180 [PARAMS:raw=1]",
                category="E3",
                enabled=True,
            ),
            "EXI-MISS": SimpleNamespace(
                owner="annotator",
                severity="major",
                name="Missing Far Vehicle",
                category="E1",
                enabled=True,
            ),
        }
        ext_views = _ensure_ext_views(fake_models)
        with mock.patch.dict("sys.modules", _make_fake_cvat_modules(fake_models)):
            view = ext_views.DefectExplorerView.as_view()
            with mock.patch.object(ext_views, "models", fake_models), \
                 mock.patch.object(ext_views, "JobPermission", _make_fake_cvat_modules(fake_models)["cvat.apps.engine.permissions"].JobPermission), \
                 mock.patch.object(ext_views, "get_effective_job_roster", return_value={"annotator_id": 10, "l1_qc_id": 2}), \
                 mock.patch.object(ext_views, "get_job_pipeline_step", side_effect=lambda jb: "annotator" if jb.id == 1001 else "completed"), \
                 mock.patch.object(ext_views, "get_job_work_state", side_effect=lambda jb: "rejected" if jb.id == 1001 else "completed"), \
                 mock.patch.object(ext_views, "get_job_review_round", side_effect=lambda jb: (2, None) if jb.id == 1001 else (1, None)), \
                 mock.patch.object(ext_views, "compute_qc_sampling_status", side_effect=lambda jb, **kw: {"threshold_met": jb.id == 1002}), \
                 mock.patch.object(ext_views, "get_configured_taxonomy", return_value=fake_tax), \
                 mock.patch.object(ext_views, "resolve_user_qc_role", return_value="l2_qc"):
                req = self.factory.get("/api/server/defect-explorer")
                req.user = SimpleNamespace(
                    id=3, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False
                )
                resp = view(req)
                self.assertEqual(resp.status_code, 200)
                data = resp.data

                # 1) Sub-defect frequency table
                by_code = {r["code"]: r for r in data["by_defect_code"]}
                self.assertEqual(set(by_code.keys()), {"GEO-HDG", "CLS-UNK", "EXI-MISS", "TRK-JUMP", "E4"})
                self.assertNotIn("[PARAMS:", by_code["GEO-HDG"]["label"])
                self.assertEqual(by_code["GEO-HDG"]["severity"], "critical")
                self.assertEqual(by_code["GEO-HDG"]["primary_category"], "E3")
                self.assertEqual(by_code["GEO-HDG"]["reopened"], 1)
                self.assertEqual(by_code["GEO-HDG"]["prelabel_count"], 1)
                self.assertEqual(by_code["GEO-HDG"]["share_pct"], 20.0)
                self.assertEqual(by_code["EXI-MISS"]["label"], "Missing Far Vehicle")
                self.assertEqual(by_code["EXI-MISS"]["disputed"], 1)
                self.assertEqual(by_code["TRK-JUMP"]["qc_fixed"], 1)
                self.assertEqual(by_code["E4"]["dismissed_fp"], 1)

                # 2) Progress dictionary
                prog = data["progress"]
                self.assertEqual(prog["total_issues"], 5)
                self.assertEqual(prog["resolved_count"], 0)
                self.assertEqual(prog["qc_fixed_count"], 1)
                self.assertEqual(prog["dismissed_fp_count"], 1)
                self.assertEqual(prog["closed_total"], 2)
                self.assertEqual(prog["addressed_pending_qc_count"], 0)
                self.assertEqual(prog["open_actionable_count"], 3)
                self.assertEqual(prog["reopened_count"], 2)
                self.assertEqual(prog["disputed_count"], 1)
                self.assertEqual(prog["escalation_count"], 0)
                self.assertEqual(prog["resolution_pct"], 40.0)
                self.assertEqual(prog["addressed_or_closed_pct"], 40.0)
                self.assertEqual(prog["jobs_total"], 2)
                self.assertEqual(prog["jobs_completed"], 1)
                self.assertEqual(prog["jobs_in_rework"], 1)
                self.assertEqual(prog["sampling_target_met_jobs"], 1)
                self.assertEqual(
                    prog["jobs_by_step"],
                    {
                        "pre_qc": 0,
                        "annotator": 1,
                        "l1_qc": 0,
                        "l2_qc": 0,
                        "dept_head": 0,
                        "completed": 1,
                    },
                )

                # 3) available_jobs
                self.assertEqual(len(data["available_jobs"]), 2)
                j_map = {j["job_id"]: j for j in data["available_jobs"]}
                self.assertEqual(j_map[1001]["task_id"], 10)
                self.assertEqual(j_map[1001]["pipeline_step"], "annotator")
                self.assertEqual(j_map[1001]["work_state"], "rejected")
                self.assertEqual(j_map[1001]["review_round"], 2)
                self.assertEqual(j_map[1001]["total_issues"], 3)
                self.assertEqual(j_map[1001]["open_issues"], 3)
                self.assertEqual(j_map[1002]["open_issues"], 0)

                # 4) ?defect_code= filters items + total while keeping full by_defect_code table intact
                req_dc = self.factory.get("/api/server/defect-explorer?defect_code=geo-hdg")
                req_dc.user = req.user
                resp_dc = view(req_dc)
                self.assertEqual(resp_dc.status_code, 200)
                self.assertEqual(resp_dc.data["total"], 1)
                self.assertEqual(resp_dc.data["items"][0]["issue_id"], 101)
                self.assertEqual(len(resp_dc.data["by_defect_code"]), 5)
                self.assertEqual(sum(r["total"] for r in resp_dc.data["by_defect_code"]), 5)

                # 5) ?defect_code=all acts as no filter
                req_all = self.factory.get("/api/server/defect-explorer?defect_code=all")
                req_all.user = req.user
                self.assertEqual(view(req_all).data["total"], 5)

                # 6) Annotator in mode=precedents gets zero spillage on new fields
                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value="annotator"), \
                     mock.patch.object(ext_views, "get_task_roster", return_value={"annotator_id": 10}):
                    req_prec = self.factory.get("/api/server/defect-explorer?mode=precedents&task_id=10")
                    req_prec.user = SimpleNamespace(
                        id=10, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False
                    )
                    resp_prec = view(req_prec)
                    self.assertEqual(resp_prec.status_code, 200)
                    self.assertEqual(resp_prec.data["by_defect_code"], [])
                    self.assertEqual(resp_prec.data["available_jobs"], [])
                    self.assertEqual(resp_prec.data["progress"]["total_issues"], 0)

    def test_issue_taxonomy_task_level_get_and_put_apply_to_task_rbac(self):
        import tempfile
        from pathlib import Path
        from django.core.cache import cache
        from django.test import override_settings

        task1, _, job1, job2, _ = self._build_fixture_jobs()
        job1b = SimpleNamespace(
            id=1003,
            stage="validation",
            state="in progress",
            assignee=SimpleNamespace(id=2, username="l1_reviewer"),
            assignee_id=2,
            segment=SimpleNamespace(task=task1, task_id=10, start_frame=50, stop_frame=99),
            issues=SimpleNamespace(all=lambda: []),
        )
        fake_models = SimpleNamespace(
            Job=SimpleNamespace(objects=_FakeQuerySet([job1, job1b, job2])),
            Task=SimpleNamespace(objects=_FakeQuerySet([task1])),
            Issue=mock.MagicMock(),
            Comment=mock.MagicMock(),
            Project=mock.MagicMock(),
            Segment=mock.MagicMock(),
        )
        ext_views = _ensure_ext_views(fake_models)
        cache.clear()
        with tempfile.TemporaryDirectory() as tmpdir:
            tax_file = str(Path(tmpdir) / "job_taxonomy_overrides.json")
            with override_settings(ISSUE_GATE_JOB_TAXONOMY_FILE=tax_file), \
                 mock.patch.dict("sys.modules", _make_fake_cvat_modules(fake_models)), \
                 mock.patch.object(ext_views, "models", fake_models), \
                 mock.patch.object(ext_views, "JobPermission", _make_fake_cvat_modules(fake_models)["cvat.apps.engine.permissions"].JobPermission):
                view = ext_views.IssueTaxonomyView.as_view()

                # 1) PUT blocked (403) for annotator and l1_qc
                for blocked_role in ("annotator", "l1_qc"):
                    with mock.patch.object(ext_views, "resolve_user_qc_role", return_value=blocked_role):
                        req_put = self.factory.put(
                            "/api/server/issue-taxonomy",
                            {
                                "task_id": 10,
                                "apply_to_task": True,
                                "codes": [
                                    {
                                        "code": "GEO-ROOF",
                                        "name": "Loose Roof Fit",
                                        "category": "E3",
                                        "owner": "annotator",
                                        "severity": "major",
                                        "enabled": True,
                                    }
                                ],
                            },
                            format="json",
                        )
                        req_put.user = SimpleNamespace(
                            id=2, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False
                        )
                        self.assertEqual(view(req_put).status_code, 403, blocked_role)

                # 2) PUT allowed (200) for l2_qc with job_id + apply_to_task=True -> applies to both 1001 & 1003 in task 10
                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value="l2_qc"):
                    req_l2 = self.factory.put(
                        "/api/server/issue-taxonomy",
                        {
                            "job_id": 1001,
                            "apply_to_task": True,
                            "codes": [
                                {
                                    "code": "GEO-ROOF",
                                    "name": "Loose Roof Fit",
                                    "category": "E3",
                                    "owner": "annotator",
                                    "severity": "major",
                                    "enabled": True,
                                },
                                {
                                    "code": "GEO-OLD",
                                    "name": "Deprecated Tilt",
                                    "category": "E3",
                                    "owner": "annotator",
                                    "severity": "minor",
                                    "enabled": False,
                                },
                            ],
                        },
                        format="json",
                    )
                    req_l2.user = SimpleNamespace(
                        id=3, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False
                    )
                    resp_l2 = view(req_l2)
                    self.assertEqual(resp_l2.status_code, 200)
                    self.assertEqual(resp_l2.data["task_id"], 10)
                    self.assertEqual(resp_l2.data["applied_job_ids"], [1001, 1003])
                    ret_codes = {c["code"]: c for c in resp_l2.data["codes"]}
                    self.assertIn("GEO-ROOF", ret_codes)
                    self.assertIn("GEO-OLD", ret_codes)
                    self.assertFalse(ret_codes["GEO-OLD"]["enabled"])

                # Verify job 1003 (same task 10) received overrides, while job 1002 (task 20) did not
                from cvat_ext.issue_gate import get_job_taxonomy_overrides

                self.assertIn("GEO-ROOF", get_job_taxonomy_overrides(1001))
                self.assertIn("GEO-ROOF", get_job_taxonomy_overrides(1003))
                self.assertNotIn("GEO-ROOF", get_job_taxonomy_overrides(1002))

                # 3) PUT allowed (200) for dept_head via task_id without job_id
                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value="dept_head"):
                    req_dh = self.factory.put(
                        "/api/server/issue-taxonomy",
                        {
                            "task_id": 10,
                            "GEO-ROOF": {
                                "name": "Roof Clearance Fit",
                                "category": "E3",
                                "owner": "annotator",
                                "severity": "critical",
                                "enabled": True,
                            },
                        },
                        format="json",
                    )
                    req_dh.user = SimpleNamespace(
                        id=99, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False
                    )
                    resp_dh = view(req_dh)
                    self.assertEqual(resp_dh.status_code, 200)
                    dh_codes = {c["code"]: c for c in resp_dh.data["codes"]}
                    self.assertEqual(dh_codes["GEO-ROOF"]["severity"], "critical")

                # 4) GET ?task_id=10&include_disabled=1: supervisor sees disabled codes; annotator does NOT
                for sup_role in ("l1_qc", "l2_qc", "dept_head"):
                    with mock.patch.object(ext_views, "resolve_user_qc_role", return_value=sup_role):
                        req_get_sup = self.factory.get("/api/server/issue-taxonomy?task_id=10&include_disabled=1")
                        req_get_sup.user = SimpleNamespace(
                            id=2, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False
                        )
                        resp_get_sup = view(req_get_sup)
                        self.assertEqual(resp_get_sup.status_code, 200)
                        self.assertEqual(resp_get_sup.data["user_role"], sup_role)
                        sup_codes = {c["code"]: c for c in resp_get_sup.data["codes"]}
                        self.assertIn("GEO-ROOF", sup_codes)
                        self.assertIn("GEO-OLD", sup_codes)

                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value="annotator"):
                    req_get_ann = self.factory.get("/api/server/issue-taxonomy?task_id=10&include_disabled=1")
                    req_get_ann.user = SimpleNamespace(
                        id=10, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False
                    )
                    resp_get_ann = view(req_get_ann)
                    self.assertEqual(resp_get_ann.status_code, 200)
                    self.assertEqual(resp_get_ann.data["user_role"], "annotator")
                    self.assertFalse(resp_get_ann.data["can_flag_defects"])
                    ann_codes = {c["code"]: c for c in resp_get_ann.data["codes"]}
                    self.assertIn("GEO-ROOF", ann_codes)
                    self.assertNotIn("GEO-OLD", ann_codes)

                # Unassigned user gets 403 on GET ?task_id=10
                with mock.patch.object(ext_views, "resolve_user_qc_role", return_value=None):
                    req_un = self.factory.get("/api/server/issue-taxonomy?task_id=10")
                    req_un.user = SimpleNamespace(
                        id=777, is_authenticated=True, is_active=True, is_superuser=False, is_staff=False
                    )
                    self.assertEqual(view(req_un).status_code, 403)
        cache.clear()

    def test_urls_wires_defect_explorer_route(self):
        fake_models = SimpleNamespace(
            Job=mock.MagicMock(),
            Task=mock.MagicMock(),
            Issue=mock.MagicMock(),
            Comment=mock.MagicMock(),
            Project=mock.MagicMock(),
            Segment=mock.MagicMock(),
        )
        _ensure_ext_views(fake_models)
        with mock.patch.dict("sys.modules", _make_fake_cvat_modules(fake_models)):
            from cvat_ext import urls as ext_urls

            names = [getattr(p, "name", None) for p in ext_urls.urlpatterns]
            self.assertIn("cvat-ext-defect-explorer", names)
