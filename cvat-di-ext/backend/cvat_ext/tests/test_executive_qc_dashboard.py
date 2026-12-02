# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from django.conf import settings as dj_settings

if not dj_settings.configured:
    dj_settings.configure(
        SECRET_KEY="test-secret-key-for-executive-dashboard",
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


class ExecutiveQcDashboardViewTests(unittest.TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()

    def test_empty_tasks_returns_zero_summary(self):
        fake_models = SimpleNamespace(
            Task=SimpleNamespace(
                objects=SimpleNamespace(
                    select_related=lambda *_: SimpleNamespace(
                        filter=lambda **_: SimpleNamespace(
                            order_by=lambda *_: []
                        )
                    )
                )
            ),
            Job=SimpleNamespace(
                objects=SimpleNamespace(
                    select_related=lambda *_: SimpleNamespace(
                        prefetch_related=lambda *_: SimpleNamespace(
                            filter=lambda **_: SimpleNamespace(order_by=lambda *_: [])
                        )
                    )
                )
            ),
            Issue=mock.MagicMock(),
            Comment=mock.MagicMock(),
            Project=mock.MagicMock(),
            Segment=mock.MagicMock(),
            StageChoice=SimpleNamespace(ANNOTATION="annotation", VALIDATION="validation", ACCEPTANCE="acceptance"),
            StateChoice=SimpleNamespace(NEW="new", IN_PROGRESS="in progress", COMPLETED="completed", REJECTED="rejected"),
        )

        fake_perms = SimpleNamespace(
            IssuePermission=SimpleNamespace(create=lambda *_: None),
            JobPermission=SimpleNamespace(create=lambda *_: None),
        )

        fake_iam = SimpleNamespace(
            get_iam_context=lambda *_: {},
        )
        fake_serializers = SimpleNamespace(
            CommentReadSerializer=SimpleNamespace,
        )

        with mock.patch.dict("sys.modules", {
            "cvat": SimpleNamespace(),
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
        }):
            from cvat_ext import views as ext_views
            from cvat_ext.views import ExecutiveQcSummaryView

            with mock.patch.object(ext_views, "models", fake_models):
                view = ExecutiveQcSummaryView.as_view()
                req = self.factory.get("/api/server/qc-dashboard-summary")
                req.user = SimpleNamespace(id=50, is_authenticated=True, is_active=True, is_superuser=True)

                resp = view(req)
                self.assertEqual(resp.status_code, 200)
                data = resp.data
                self.assertEqual(data["user_role"], "dept_head")
                self.assertEqual(data["overview"]["total_tasks"], 0)
                self.assertEqual(data["overview"]["total_jobs"], 0)
                self.assertEqual(data["tasks"], [])
                self.assertEqual(data["actionable_jobs"], [])

    def test_multi_task_summary_aggregates_metrics_and_actionable_jobs(self):
        # Create 2 3D tasks:
        # Task 101: 2 jobs (job 1001 at dept_head step; job 1002 at annotator step with 1 dispute)
        # Task 102: 1 job (job 2001 completed)
        task1 = SimpleNamespace(
            id=101,
            name="Urban Drive 3D",
            dimension="3d",
            project=SimpleNamespace(name="Autonomous Fleet"),
        )
        task2 = SimpleNamespace(
            id=102,
            name="Highway 3D",
            dimension="3d",
            project=None,
        )

        # Issues for job 1002
        dispute_issue = SimpleNamespace(
            id=701,
            resolved=False,
            comments=SimpleNamespace(
                all=lambda: [
                    SimpleNamespace(id=1, message="[CLS-LABEL][major] Wrong class"),
                    SimpleNamespace(id=2, message="[ADDRESSED] Dispute: Correct per guidelines"),
                ]
            ),
        )

        job1 = SimpleNamespace(
            id=1001,
            stage="acceptance",
            state="in progress",
            assignee=SimpleNamespace(id=50, username="dept_head_user"),
            segment=SimpleNamespace(task_id=101, start_frame=0, stop_frame=99),
            issues=SimpleNamespace(all=lambda: []),
        )
        job2 = SimpleNamespace(
            id=1002,
            stage="annotation",
            state="rejected",
            assignee=SimpleNamespace(id=10, username="annotator_user"),
            segment=SimpleNamespace(task_id=101, start_frame=100, stop_frame=199),
            issues=SimpleNamespace(all=lambda: [dispute_issue]),
        )
        job3 = SimpleNamespace(
            id=2001,
            stage="acceptance",
            state="completed",
            assignee=SimpleNamespace(id=50, username="dept_head_user"),
            segment=SimpleNamespace(task_id=102, start_frame=0, stop_frame=49),
            issues=SimpleNamespace(all=lambda: []),
        )

        jobs_list = [job1, job2, job3]

        fake_models = SimpleNamespace(
            Task=SimpleNamespace(
                objects=SimpleNamespace(
                    select_related=lambda *_: SimpleNamespace(
                        filter=lambda **_: SimpleNamespace(
                            order_by=lambda *_: [task1, task2]
                        )
                    )
                )
            ),
            Job=SimpleNamespace(
                objects=SimpleNamespace(
                    select_related=lambda *_: SimpleNamespace(
                        prefetch_related=lambda *_: SimpleNamespace(
                            filter=lambda **_: SimpleNamespace(
                                order_by=lambda *_: jobs_list
                            )
                        )
                    )
                )
            ),
            Issue=mock.MagicMock(),
            Comment=mock.MagicMock(),
            Project=mock.MagicMock(),
            Segment=mock.MagicMock(),
            StageChoice=SimpleNamespace(ANNOTATION="annotation", VALIDATION="validation", ACCEPTANCE="acceptance"),
            StateChoice=SimpleNamespace(NEW="new", IN_PROGRESS="in progress", COMPLETED="completed", REJECTED="rejected"),
        )

        fake_perms = SimpleNamespace(
            IssuePermission=SimpleNamespace(create=lambda *_: None),
            JobPermission=SimpleNamespace(create=lambda *_: None),
        )

        fake_iam = SimpleNamespace(
            get_iam_context=lambda *_: {},
        )
        fake_serializers = SimpleNamespace(
            CommentReadSerializer=SimpleNamespace,
        )

        with mock.patch.dict("sys.modules", {
            "cvat": SimpleNamespace(),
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
        }):
            from cvat_ext import issue_gate, views as ext_views
            from cvat_ext.views import ExecutiveQcSummaryView

            # Mock step helpers
            def fake_step(j):
                if j.id == 1001:
                    return "dept_head"
                if j.id == 1002:
                    return "annotator"
                return "completed"

            def fake_work_state(j):
                if j.id == 1002:
                    return "rejected"
                if j.id == 2001:
                    return "completed"
                return "in_progress"

            with mock.patch.object(ext_views, "get_job_pipeline_step", side_effect=fake_step), \
                 mock.patch.object(ext_views, "get_job_work_state", side_effect=fake_work_state), \
                 mock.patch.object(ext_views, "resolve_user_qc_role", return_value="dept_head"), \
                 mock.patch.object(issue_gate, "resolve_user_qc_role", return_value="dept_head"), \
                 mock.patch.object(ext_views, "get_task_roster", return_value={"dept_head_id": 50}), \
                 mock.patch.object(ext_views, "get_effective_job_roster", return_value={"dept_head_id": 50}), \
                 mock.patch.object(ext_views, "compute_qc_sampling_status", return_value={
                     "inspected_cuboids": 15,
                     "required_cuboids": 20,
                     "total_cuboids": 100,
                     "threshold_met": False,
                     "target_cuboid_rate": 0.2,
                     "policy": "warn",
                 }), \
                 mock.patch.object(issue_gate, "compute_qc_sampling_status", return_value={
                     "inspected_cuboids": 15,
                     "required_cuboids": 20,
                     "total_cuboids": 100,
                     "threshold_met": False,
                     "target_cuboid_rate": 0.2,
                     "policy": "warn",
                 }), \
                 mock.patch.object(ext_views, "models", fake_models):

                view = ExecutiveQcSummaryView.as_view()
                req = self.factory.get("/api/server/qc-dashboard-summary")
                req.user = SimpleNamespace(id=50, is_authenticated=True, is_active=True, is_superuser=False)

                resp = view(req)
                self.assertEqual(resp.status_code, 200)
                data = resp.data

                # Assert overview
                self.assertEqual(data["user_role"], "dept_head")
                overview = data["overview"]
                self.assertEqual(overview["total_tasks"], 2)
                self.assertEqual(overview["total_jobs"], 3)
                self.assertEqual(overview["pending_dept_head_signoff"], 1)
                self.assertEqual(overview["total_disputes"], 1)
                self.assertEqual(overview["total_rework"], 1)
                self.assertEqual(overview["total_completed"], 1)

                # Assert task summaries
                self.assertEqual(len(data["tasks"]), 2)
                t1 = data["tasks"][0]
                self.assertEqual(t1["task_id"], 101)
                self.assertEqual(t1["task_name"], "Urban Drive 3D")
                self.assertEqual(t1["project_name"], "Autonomous Fleet")
                self.assertEqual(t1["jobs_count"], 2)
                self.assertEqual(t1["disputes_count"], 1)

                # Assert actionable jobs: job1 (dept_head step) and job2 (dispute + rejected rework)
                self.assertEqual(len(data["actionable_jobs"]), 2)
                act_job_ids = [j["job_id"] for j in data["actionable_jobs"]]
                self.assertIn(1001, act_job_ids)
                self.assertIn(1002, act_job_ids)
                j2 = next(j for j in data["actionable_jobs"] if j["job_id"] == 1002)
                # Dispute is not counted as addressed (no double-counting)
                self.assertEqual(j2["counts"]["disputes"], 1)
                self.assertEqual(j2["counts"]["addressed"], 0)

    def test_annotator_user_scoped_to_assigned_jobs_and_tasks_only(self):
        task1 = SimpleNamespace(
            id=101,
            name="Urban Drive 3D",
            dimension="3d",
            project=SimpleNamespace(name="Autonomous Fleet"),
        )
        task2 = SimpleNamespace(
            id=102,
            name="Highway 3D",
            dimension="3d",
            project=None,
        )

        job1 = SimpleNamespace(
            id=1001,
            stage="acceptance",
            state="in progress",
            assignee_id=50,
            assignee=SimpleNamespace(id=50, username="dept_head_user"),
            segment=SimpleNamespace(task_id=101, start_frame=0, stop_frame=99),
            issues=SimpleNamespace(all=lambda: []),
        )
        job2 = SimpleNamespace(
            id=1002,
            stage="annotation",
            state="rejected",
            assignee_id=10,
            assignee=SimpleNamespace(id=10, username="annotator_user"),
            segment=SimpleNamespace(task_id=101, start_frame=100, stop_frame=199),
            issues=SimpleNamespace(all=lambda: []),
        )
        job3 = SimpleNamespace(
            id=2001,
            stage="acceptance",
            state="completed",
            assignee_id=50,
            assignee=SimpleNamespace(id=50, username="dept_head_user"),
            segment=SimpleNamespace(task_id=102, start_frame=0, stop_frame=49),
            issues=SimpleNamespace(all=lambda: []),
        )

        fake_models = SimpleNamespace(
            Task=SimpleNamespace(
                objects=SimpleNamespace(
                    select_related=lambda *_: SimpleNamespace(
                        filter=lambda **_: SimpleNamespace(
                            order_by=lambda *_: [task1, task2]
                        )
                    )
                )
            ),
            Job=SimpleNamespace(
                objects=SimpleNamespace(
                    select_related=lambda *_: SimpleNamespace(
                        prefetch_related=lambda *_: SimpleNamespace(
                            filter=lambda **_: SimpleNamespace(
                                order_by=lambda *_: [job1, job2, job3]
                            )
                        )
                    )
                )
            ),
            Issue=mock.MagicMock(),
            Comment=mock.MagicMock(),
            Project=mock.MagicMock(),
            Segment=mock.MagicMock(),
            StageChoice=SimpleNamespace(ANNOTATION="annotation", VALIDATION="validation", ACCEPTANCE="acceptance"),
            StateChoice=SimpleNamespace(NEW="new", IN_PROGRESS="in progress", COMPLETED="completed", REJECTED="rejected"),
        )

        fake_perms = SimpleNamespace(
            IssuePermission=SimpleNamespace(create=lambda *_: None),
            JobPermission=SimpleNamespace(create=lambda *_: None),
        )
        fake_iam = SimpleNamespace(get_iam_context=lambda *_: {})
        fake_serializers = SimpleNamespace(CommentReadSerializer=SimpleNamespace)

        with mock.patch.dict("sys.modules", {
            "cvat": SimpleNamespace(),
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
        }):
            from cvat_ext import issue_gate, views as ext_views
            from cvat_ext.views import ExecutiveQcSummaryView

            with mock.patch.object(ext_views, "get_job_pipeline_step", return_value="annotator"), \
                 mock.patch.object(ext_views, "get_job_work_state", return_value="rejected"), \
                 mock.patch.object(ext_views, "resolve_user_qc_role", return_value="annotator"), \
                 mock.patch.object(issue_gate, "resolve_user_qc_role", return_value="annotator"), \
                 mock.patch.object(ext_views, "get_task_roster", side_effect=lambda tid: {"annotator_id": 10, "dept_head_id": 50} if tid == 101 else {"annotator_id": 99, "dept_head_id": 50}), \
                 mock.patch.object(ext_views, "get_effective_job_roster", side_effect=lambda j: {"annotator_id": 10} if j.id == 1002 else {"annotator_id": 99}), \
                 mock.patch.object(ext_views, "compute_qc_sampling_status", return_value={
                     "inspected_cuboids": 0, "required_cuboids": 20, "total_cuboids": 50,
                 }), \
                 mock.patch.object(ext_views, "models", fake_models):

                view = ExecutiveQcSummaryView.as_view()
                req = self.factory.get("/api/server/qc-dashboard-summary")
                req.user = SimpleNamespace(id=10, is_authenticated=True, is_active=True, is_superuser=False)

                resp = view(req)
                self.assertEqual(resp.status_code, 200)
                data = resp.data

                # Annotator only sees task1 (where they hold annotator_id 10), not task2
                self.assertEqual(len(data["tasks"]), 1)
                self.assertEqual(data["tasks"][0]["task_id"], 101)
                # In actionable_jobs, annotator only sees job 1002 (their job), NOT job 1001 or job 2001
                self.assertEqual(len(data["actionable_jobs"]), 1)
                self.assertEqual(data["actionable_jobs"][0]["job_id"], 1002)


if __name__ == "__main__":
    unittest.main()
