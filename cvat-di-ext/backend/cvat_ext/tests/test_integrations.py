# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import types
import unittest
from unittest.mock import MagicMock, patch

if importlib.util.find_spec("cvat_ext") is None:
    _BACKEND_DIR = str(Path(__file__).resolve().parents[2])
    if _BACKEND_DIR not in sys.path:
        sys.path.insert(0, _BACKEND_DIR)

_HAS_CVAT = importlib.util.find_spec("cvat") is not None
if not _HAS_CVAT:
    from django.conf import settings as dj_settings

    if not dj_settings.configured:
        dj_settings.configure(
            SECRET_KEY="test-secret-key-for-integrations",
            ISSUE_GATE_ENABLED=True,
            ISSUE_GATE_TAXONOMY_PATH=None,
            ISSUE_GATE_JOB_TAXONOMY_FILE=None,
            ISSUE_GATE_UNTYPED_POLICY="block",
            QC_DEFAULT_CONFIG_PATH=None,
            CVAT_EXT_WEBHOOK_SYNC=True,
            CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
        )

from rest_framework.exceptions import PermissionDenied, ValidationError  # noqa: E402

from cvat_ext import integrations  # noqa: E402
from cvat_ext.issue_outcomes import issue_source  # noqa: E402


class _FakeHttpResponse:
    def __init__(self, payload: dict, status: int = 200):
        self._bytes = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self, _amt: int = -1) -> bytes:
        return self._bytes

    def getcode(self) -> int:
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _make_fake_job(job_id: int = 42, task_id: int = 7, project_id: int = 3):
    spec_motion = SimpleNamespace(id=201, name="motion")
    attr_rel = SimpleNamespace(all=lambda: [spec_motion])
    label_vehicle = SimpleNamespace(id=101, name="Vehicle", attributespec_set=attr_rel)
    task = SimpleNamespace(
        id=task_id,
        project_id=project_id,
        dimension="3d",
        owner=SimpleNamespace(id=1, username="owner_user"),
        assignee=None,
        get_labels=lambda: [label_vehicle],
        label_set=SimpleNamespace(all=lambda: [label_vehicle]),
    )
    segment = SimpleNamespace(
        task_id=task_id,
        task=task,
        start_frame=0,
        stop_frame=50,
    )
    issues_store: list[SimpleNamespace] = []

    class _IssuesManager:
        def prefetch_related(self, *_args):
            return self

        def all(self):
            return list(issues_store)

    return SimpleNamespace(
        id=job_id,
        segment=segment,
        stage="validation",
        state="in progress",
        status="validation",
        assignee_id=12,
        issues=_IssuesManager(),
        _issues_store=issues_store,
    )


class TestIntegrationsEngine(unittest.TestCase):
    def setUp(self):
        self._stack = contextlib.ExitStack()
        self._tmp = tempfile.TemporaryDirectory()
        self._stack.callback(self._tmp.cleanup)
        store_file = os.path.join(self._tmp.name, "integrations.json")
        snap_root = os.path.join(self._tmp.name, "snapshots")
        log_root = os.path.join(self._tmp.name, "logs")
        self._stack.enter_context(
            patch.dict(
                os.environ,
                {
                    "CVAT_EXT_INTEGRATIONS_FILE": store_file,
                    "CVAT_EXT_SNAPSHOT_ROOT": snap_root,
                    "CVAT_EXT_LOG_ROOT": log_root,
                },
            )
        )
        integrations.clear_integrations_cache()

        self._created_issues: list[SimpleNamespace] = []
        self._next_issue_id = 500
        self._next_comment_id = 9000

        def _create_issue(job, frame, position, owner, resolved=False):
            self._next_issue_id += 1
            comments_list: list[SimpleNamespace] = []
            iss = SimpleNamespace(
                id=self._next_issue_id,
                job=job,
                frame=frame,
                position=list(position),
                owner=owner,
                resolved=resolved,
                comments=SimpleNamespace(all=lambda: list(comments_list)),
                _comments_list=comments_list,
                save=lambda **_kw: None,
            )
            job._issues_store.append(iss)
            self._created_issues.append(iss)
            return iss

        def _create_comment(issue, owner, message):
            self._next_comment_id += 1
            c = SimpleNamespace(id=self._next_comment_id, owner=owner, message=message)
            issue._comments_list.append(c)
            return c

        if not _HAS_CVAT:
            cvat_mod = types.ModuleType("cvat")
            apps_mod = types.ModuleType("cvat.apps")
            engine_mod = types.ModuleType("cvat.apps.engine")
            models_mod = types.ModuleType("cvat.apps.engine.models")
            iam_mod = types.ModuleType("cvat.apps.iam")
            iam_perm_mod = types.ModuleType("cvat.apps.iam.permissions")
            iam_perm_mod.get_iam_context = lambda *_a, **_kw: {}
            engine_perm_mod = types.ModuleType("cvat.apps.engine.permissions")
            engine_perm_mod.IssuePermission = MagicMock()
            engine_perm_mod.JobPermission = MagicMock()
            engine_ser_mod = types.ModuleType("cvat.apps.engine.serializers")
            engine_ser_mod.CommentReadSerializer = MagicMock()
            engine_ser_mod.LabeledDataSerializer = MagicMock()

            models_mod.Job = type("Job", (), {"objects": MagicMock()})
            models_mod.Task = type("Task", (), {"objects": MagicMock()})
            models_mod.Issue = SimpleNamespace(objects=SimpleNamespace(create=_create_issue, filter=MagicMock()))
            models_mod.Comment = SimpleNamespace(objects=SimpleNamespace(create=_create_comment))
            models_mod.LabeledTrack = SimpleNamespace(
                objects=SimpleNamespace(
                    filter=lambda **_kw: SimpleNamespace(
                        select_related=lambda *_a: SimpleNamespace(
                            prefetch_related=lambda *_b: SimpleNamespace(order_by=lambda *_c: [])
                        )
                    )
                )
            )
            models_mod.LabeledShape = SimpleNamespace(
                objects=SimpleNamespace(
                    filter=lambda **_kw: SimpleNamespace(
                        select_related=lambda *_a: SimpleNamespace(
                            prefetch_related=lambda *_b: SimpleNamespace(order_by=lambda *_c: [])
                        )
                    )
                )
            )
            models_mod.ShapeType = SimpleNamespace(CUBOID="cuboid")
            models_mod.StageChoice = SimpleNamespace(ANNOTATION="annotation", VALIDATION="validation", L2_QC="l2_qc", ACCEPTANCE="acceptance")
            models_mod.StateChoice = SimpleNamespace(NEW="new", IN_PROGRESS="in progress", REJECTED="rejected", COMPLETED="completed")
            models_mod.StatusChoice = SimpleNamespace(ANNOTATION="annotation", VALIDATION="validation", COMPLETED="completed")

            cvat_mod.apps = apps_mod
            apps_mod.engine = engine_mod
            apps_mod.iam = iam_mod
            iam_mod.permissions = iam_perm_mod
            engine_mod.models = models_mod
            engine_mod.permissions = engine_perm_mod
            engine_mod.serializers = engine_ser_mod

            self._stack.enter_context(
                patch.dict(
                    sys.modules,
                    {
                        "cvat": cvat_mod,
                        "cvat.apps": apps_mod,
                        "cvat.apps.engine": engine_mod,
                        "cvat.apps.engine.models": models_mod,
                        "cvat.apps.engine.permissions": engine_perm_mod,
                        "cvat.apps.engine.serializers": engine_ser_mod,
                        "cvat.apps.iam": iam_mod,
                        "cvat.apps.iam.permissions": iam_perm_mod,
                    },
                )
            )
        else:
            self._stack.enter_context(patch("cvat.apps.engine.models.Issue.objects.create", side_effect=_create_issue))
            self._stack.enter_context(patch("cvat.apps.engine.models.Comment.objects.create", side_effect=_create_comment))
            self._stack.enter_context(patch("cvat_ext.integrations.job_rows", return_value=[]))
        self._stack.enter_context(patch("cvat_ext.integrations.transaction.atomic", contextlib.nullcontext))
        self._stack.enter_context(patch("cvat_ext.integrations.ensure_issue_category_meta"))

    def tearDown(self):
        self._stack.close()

    def test_tool_crud_secret_masking_and_task_overrides(self):
        # Reserved built-in slugs are rejected
        with self.assertRaises(ValidationError):
            integrations.upsert_custom_tool(
                {
                    "name": "Bad Slug Tool",
                    "slug": "preqc",
                    "tool_type": "qa",
                    "endpoint_url": "https://qa.internal/check",
                }
            )

        saved = integrations.upsert_custom_tool(
            {
                "name": "Multi-Model 3D QA",
                "slug": "mm_qa",
                "tool_type": "qa",
                "endpoint_url": "https://qa.internal/v1/run",
                "scope": "global",
                "secret": "super-secret-hmac",
                "bearer_token": "tok-xyz",
            },
            actor_username="dept_boss",
        )
        self.assertEqual(saved["slug"], "mm_qa")
        self.assertTrue(saved["has_secret"])
        self.assertTrue(saved["has_bearer_token"])
        self.assertNotIn("secret", saved)
        self.assertNotIn("bearer_token", saved)

        # Updating name without resending secret preserves existing secret
        updated = integrations.upsert_custom_tool(
            {
                "id": saved["id"],
                "name": "Multi-Model 3D QA v2",
                "slug": "mm_qa",
                "tool_type": "qa",
                "endpoint_url": "https://qa.internal/v2/run",
            }
        )
        self.assertTrue(updated["has_secret"])
        self.assertTrue(updated["has_bearer_token"])

        # Task-scoped tool only appears for its assigned task
        task_tool = integrations.upsert_custom_tool(
            {
                "name": "Task 99 Special Prelabeller",
                "slug": "prelabel_t99",
                "tool_type": "prelabel",
                "endpoint_url": "http://prelabel.internal:8000/predict",
                "scope": "task",
                "task_ids": [99],
            }
        )
        t7_list = integrations.list_integrations_payload(task_id=7)
        self.assertEqual([t["slug"] for t in t7_list["tools"]], ["mm_qa"])

        t99_list = integrations.list_integrations_payload(task_id=99)
        self.assertEqual({t["slug"] for t in t99_list["tools"]}, {"mm_qa", "prelabel_t99"})

        # Task-level override disables global tool on task 7 while keeping it active on task 99
        integrations.save_task_integration_overrides(7, disabled_tool_ids=[saved["id"]])
        t7_after = integrations.list_integrations_payload(task_id=7)
        self.assertFalse(t7_after["tools"][0]["effective_enabled"])
        self.assertTrue(t7_after["tools"][0]["task_disabled"])
        t99_after = integrations.list_integrations_payload(task_id=99)
        mm_on_99 = next(t for t in t99_after["tools"] if t["slug"] == "mm_qa")
        self.assertTrue(mm_on_99["effective_enabled"])

        self.assertTrue(integrations.delete_custom_tool(task_tool["id"]))

    def test_webhook_classification_hmac_signature_and_dispatch(self):
        self.assertIsNone(integrations.classify_stage_webhook_event("start_work", "l1_qc", "l1_qc"))
        self.assertEqual(integrations.classify_stage_webhook_event("advance", "pre_qc", "annotator"), "stage.released")
        self.assertEqual(integrations.classify_stage_webhook_event("submit_for_review", "annotator", "l1_qc"), "stage.submitted")
        self.assertEqual(integrations.classify_stage_webhook_event("advance", "l1_qc", "l2_qc"), "stage.approved")
        self.assertEqual(integrations.classify_stage_webhook_event("reject", "l2_qc", "l1_qc"), "stage.rejected")
        self.assertEqual(integrations.classify_stage_webhook_event("return_to_annotator", "l1_qc", "annotator"), "stage.returned")
        self.assertEqual(integrations.classify_stage_webhook_event("escalate_l2", "l1_qc", "l2_qc"), "stage.escalated")
        self.assertEqual(integrations.classify_stage_webhook_event("accept_final", "dept_head", "completed"), "stage.completed")

        hook = integrations.upsert_webhook(
            {
                "name": "Jenkins Stage Pipeline",
                "target_url": "https://ci.internal/hooks/cvat",
                "events": ["stage.submitted", "stage.completed"],
                "secret": "wh-secret-123",
            },
            actor_username="dept_boss",
        )
        captured_requests: list[urllib.request.Request] = []

        def _fake_urlopen(req, timeout=10):
            captured_requests.append(req)
            return _FakeHttpResponse({"received": True}, status=200)

        import urllib.request

        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            # Non-subscribed event (stage.rejected) does not fire
            skipped = integrations.dispatch_stage_transition_webhooks(
                job_id=42,
                task_id=7,
                project_id=3,
                stage="annotation",
                state="rejected",
                work_state="rejected",
                assignee_id=5,
                action="reject",
                from_step="l1_qc",
                to_step="annotator",
                reason="Missing boxes",
                actor_id=6,
                actor_username="qc1",
                actor_role="l1_qc",
                sync=True,
            )
            self.assertEqual(skipped, [])
            self.assertEqual(len(captured_requests), 0)

            # Subscribed event (stage.submitted) fires with valid HMAC-SHA256 signature
            delivered = integrations.dispatch_stage_transition_webhooks(
                job_id=42,
                task_id=7,
                project_id=3,
                stage="validation",
                state="new",
                work_state="new",
                assignee_id=6,
                action="submit_for_review",
                from_step="annotator",
                to_step="l1_qc",
                actor_id=5,
                actor_username="ann1",
                actor_role="annotator",
                sync=True,
            )
            self.assertEqual(len(delivered), 1)
            self.assertTrue(delivered[0]["ok"])
            self.assertEqual(delivered[0]["status_code"], 200)

            req = captured_requests[0]
            body_bytes = req.data
            headers_ci = {k.lower(): v for k, v in req.header_items()}
            self.assertEqual(headers_ci["x-cvat-event"], "stage.submitted")
            self.assertEqual(
                headers_ci["x-cvat-signature-256"],
                integrations.sign_payload_hmac("wh-secret-123", body_bytes),
            )
            body_json = json.loads(body_bytes.decode("utf-8"))
            self.assertEqual(body_json["job"]["id"], 42)
            self.assertEqual(body_json["transition"]["to_step"], "l1_qc")

            # Ping test endpoint
            ping_res = integrations.ping_webhook(hook["id"], actor_username="dept_boss", job_id=42, task_id=7)
            self.assertTrue(ping_res["ok"])
            self.assertEqual(ping_res["event"], "webhook.ping")

        listed = integrations.list_integrations_payload(task_id=7)
        self.assertEqual(listed["webhooks"][0]["delivery_count"], 2)
        self.assertEqual(listed["webhooks"][0]["last_status_code"], 200)

    def test_custom_qa_tool_sync_execution_outcomes_and_reconciliation(self):
        job = _make_fake_job(job_id=42, task_id=7)
        tool = integrations.upsert_custom_tool(
            {
                "name": "Disagreement Detector",
                "slug": "disagree_bot",
                "tool_type": "qa",
                "endpoint_url": "http://qa-bot.internal:9000/evaluate",
                "bearer_token": "bot-token-1",
            }
        )

        first_findings = {
            "findings": [
                {
                    "code": "GEO-HDG",
                    "severity": "major",
                    "frame": 4,
                    "track_id": 15,
                    "sub_key": "heading_180",
                    "position": [10.0, 2.0, -0.5, 0.0, 0.0, 3.14, 4.5, 1.9, 1.6],
                    "message": "Heading disagrees with ego motion by 178 deg",
                }
            ]
        }

        with patch("urllib.request.urlopen", return_value=_FakeHttpResponse(first_findings, status=200)):
            res1 = integrations.execute_custom_tool_for_job(
                job,
                tool["id"],
                actor_user=SimpleNamespace(id=11, username="l1_user"),
                actor_role="l1_qc",
            )
        self.assertEqual(res1["status"], "completed")
        self.assertEqual(res1["created_count"], 1)
        self.assertEqual(res1["gate_status"], "REWORK")
        self.assertEqual(len(job._issues_store), 1)
        msg0 = job._issues_store[0]._comments_list[0].message
        self.assertIn("[REF:disagree_bot:GEO-HDG:t15:heading_180]", msg0)
        # Verify issue_outcomes.py attributes precision tracking to ext:disagree_bot
        self.assertEqual(issue_source(msg0), "ext:disagree_bot")

        # Re-running with empty findings resolves the tool's issue cleanly
        with patch("urllib.request.urlopen", return_value=_FakeHttpResponse({"findings": []}, status=200)):
            res2 = integrations.execute_custom_tool_for_job(
                job,
                tool["id"],
                actor_user=SimpleNamespace(id=12, username="l2_user"),
                actor_role="l2_qc",
            )
        self.assertEqual(res2["resolved_count"], 1)
        self.assertTrue(job._issues_store[0].resolved)

    def test_custom_prelabel_async_callback_and_replay_protection(self):
        job = _make_fake_job(job_id=42, task_id=7)
        tool = integrations.upsert_custom_tool(
            {
                "name": "CenterPoint Prelabeller",
                "slug": "centerpoint_3d",
                "tool_type": "both",
                "endpoint_url": "http://ml.internal:8080/infer",
                "replace_annotations": True,
                "capture_s0": True,
            }
        )

        persisted_payloads: list[tuple[int, dict, bool]] = []

        def _fake_persist(jid: int, data_payload: dict, *, replace: bool):
            persisted_payloads.append((jid, data_payload, replace))

        with patch("urllib.request.urlopen", return_value=_FakeHttpResponse({"status": "accepted"}, status=202)):
            queued = integrations.execute_custom_tool_for_job(
                job,
                tool["id"],
                actor_user=SimpleNamespace(id=13, username="l2_user"),
                actor_role="l2_qc",
                callback_base_url="http://cvat.local:8080",
            )
        self.assertEqual(queued["status"], "accepted")
        self.assertEqual(queued["callback_url"], "http://cvat.local:8080/api/jobs/42/tools/callback")

        # Read the generated callback token for the queued run
        store = integrations._read_store()
        run_entry = store["async_runs"][queued["run_id"]]
        valid_token = integrations.make_callback_token(
            queued["run_id"], 42, tool["id"], run_entry["expires_ts"]
        )

        # Wrong job_id or tampered signature is rejected
        with self.assertRaises(PermissionDenied):
            integrations.verify_callback_token(valid_token, job_id=999)
        with self.assertRaises(PermissionDenied):
            integrations.verify_callback_token(f"{valid_token}tampered", job_id=42)

        cb_payload = {
            "tracks": [
                {
                    "label": "Vehicle",
                    "frame": 0,
                    "attributes": {"motion": "moving"},
                    "shapes": [
                        {
                            "frame": 0,
                            "points": [12.0, -1.5, -0.4, 0.0, 0.0, 0.2, 4.6, 1.95, 1.65],
                            "occluded": False,
                            "outside": False,
                        }
                    ],
                }
            ],
            "findings": [
                {
                    "code": "FMT-ROT",
                    "severity": "critical",
                    "frame": 0,
                    "sub_key": "uncalibrated_extrinsics",
                    "message": "Extrinsic pitch offset detected",
                }
            ],
        }

        with (
            patch("cvat_ext.integrations._persist_job_annotations", side_effect=_fake_persist),
            patch("cvat_ext.integrations.capture_snapshot", return_value={"stage": "S0"}),
        ):
            completed = integrations.complete_async_tool_callback(
                job,
                callback_token=valid_token,
                payload=cb_payload,
            )

        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["imported_tracks"], 1)
        self.assertTrue(completed["s0_captured"])
        self.assertEqual(completed["gate_status"], "PIPELINE_HOLD")
        self.assertEqual(len(persisted_payloads), 1)
        self.assertEqual(persisted_payloads[0][1]["tracks"][0]["label_id"], 101)
        self.assertEqual(persisted_payloads[0][1]["tracks"][0]["attributes"], [{"spec_id": 201, "value": "moving"}])

        # Replaying the consumed callback token is strictly denied
        with self.assertRaises(PermissionDenied):
            integrations.complete_async_tool_callback(
                job,
                callback_token=valid_token,
                payload=cb_payload,
            )

    def test_view_rbac_dept_head_configures_and_l1_to_l2_execute(self):
        from cvat_ext import views as ext_views

        job = _make_fake_job(job_id=42, task_id=7)
        cfg_view = ext_views.QcIntegrationsConfigView()
        exec_view = ext_views.JobCustomToolExecuteView()

        def _req(role_uid: int, *, data=None, qp=None):
            return SimpleNamespace(
                user=SimpleNamespace(id=role_uid, username=f"u_{role_uid}", is_superuser=False),
                data=data or {},
                query_params=qp or {"job_id": "42"},
                headers={},
                META={},
                build_absolute_uri=lambda p="/": f"http://cvat.local{p}",
            )

        role_by_uid = {
            1: "annotator",
            2: "l1_qc",
            4: "l2_qc",
            5: "dept_head",
            6: None,
        }

        with (
            patch.object(ext_views.transaction, "atomic", contextlib.nullcontext),
            patch.object(ext_views, "_get_authorized_job", return_value=job),
            patch.object(
                ext_views,
                "resolve_user_qc_role",
                side_effect=lambda req, _job, **_kw: role_by_uid.get(req.user.id),
            ),
        ):
            # Non-dept_head roles CANNOT add custom tools or webhooks
            for denied_uid in (1, 2, 4, 6):
                with self.assertRaises(PermissionDenied):
                    cfg_view.post(
                        _req(
                            denied_uid,
                            data={
                                "kind": "tool",
                                "name": "Unauthorized Tool",
                                "slug": "unauth_tool",
                                "tool_type": "qa",
                                "endpoint_url": "http://qa.internal/run",
                            },
                        )
                    )

            # Dept Head CAN add custom tool & webhook
            create_resp = cfg_view.post(
                _req(
                    5,
                    data={
                        "kind": "tool",
                        "name": "Approved QA Tool",
                        "slug": "approved_qa",
                        "tool_type": "qa",
                        "endpoint_url": "http://qa.internal/run",
                    },
                )
            )
            tool_id = create_resp.data["tool"]["id"]

            wh_resp = cfg_view.post(
                _req(
                    5,
                    data={
                        "kind": "webhook",
                        "name": "Stage Hook",
                        "target_url": "http://ci.internal/webhook",
                    },
                )
            )
            self.assertIn("webhook", wh_resp.data)

            # Annotator (1) and Unassigned (6) CANNOT list or execute tools
            for denied_uid in (1, 6):
                with self.assertRaises(PermissionDenied):
                    cfg_view.get(_req(denied_uid))
                with self.assertRaises(PermissionDenied):
                    exec_view.post(_req(denied_uid), job_id=42, tool_id=tool_id)

            # L1 QC (2), L2 QC (4), and Dept Head (5) CAN list & execute tools
            with patch("urllib.request.urlopen", return_value=_FakeHttpResponse({"findings": []}, status=200)):
                for allowed_uid in (2, 4, 5):
                    list_resp = cfg_view.get(_req(allowed_uid))
                    self.assertTrue(list_resp.data["can_execute_tools"])
                    self.assertEqual(list_resp.data["can_manage_integrations"], allowed_uid == 5)
                    run_resp = exec_view.post(_req(allowed_uid), job_id=42, tool_id=tool_id)
                    self.assertEqual(run_resp.status_code, 200)
                    self.assertEqual(run_resp.data["status"], "completed")

    def test_stage_transition_view_triggers_outbound_webhook(self):
        from cvat_ext import views as ext_views

        job = _make_fake_job(job_id=42, task_id=7)
        job.stage = "validation"
        job.state = "in progress"
        job.status = "validation"
        job.save = lambda *a, **kw: None

        integrations.upsert_webhook(
            {
                "name": "Stage Approval Hook",
                "target_url": "http://ci.internal/stage-approved",
                "events": ["stage.approved"],
                "secret": "stage-sec",
            },
            actor_username="dept_head_user",
        )

        tx_view = ext_views.JobQcStageTransitionView()
        req = SimpleNamespace(
            user=SimpleNamespace(id=2, username="l1_user", is_staff=False, is_superuser=False),
            data={"action": "advance"},
            query_params={},
            headers={},
            META={},
        )

        dispatched_calls: list[dict] = []
        orig_dispatch = ext_views.dispatch_stage_transition_webhooks

        def _sync_capture(**kwargs):
            kwargs["sync"] = True
            res = orig_dispatch(**kwargs)
            dispatched_calls.append({"kwargs": kwargs, "result": res})
            return res

        with (
            patch.object(ext_views.transaction, "atomic", contextlib.nullcontext),
            patch.object(ext_views, "_get_authorized_job", return_value=job),
            patch.object(ext_views, "resolve_user_qc_role", return_value="l1_qc"),
            patch.object(ext_views, "get_job_pipeline_step", return_value="l1_qc"),
            patch.object(ext_views, "check_job_can_be_accepted"),
            patch.object(ext_views, "set_job_pipeline_step"),
            patch.object(ext_views, "get_job_rejection_note", return_value=None),
            patch.object(ext_views, "get_effective_job_roster", return_value={"l2_qc_id": 4}),
            patch.object(ext_views, "dispatch_stage_transition_webhooks", side_effect=_sync_capture),
            patch("urllib.request.urlopen", return_value=_FakeHttpResponse({"ok": True}, status=200)) as mock_url,
        ):
            resp = tx_view.post(req, job_id=42)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["pipeline_step"], "l2_qc")
        self.assertEqual(resp.data["stage"], "l2_qc")
        self.assertEqual(len(dispatched_calls), 1)
        self.assertEqual(dispatched_calls[0]["kwargs"]["from_step"], "l1_qc")
        self.assertEqual(dispatched_calls[0]["kwargs"]["to_step"], "l2_qc")
        self.assertEqual(dispatched_calls[0]["kwargs"]["stage"], "l2_qc")
        self.assertEqual(len(dispatched_calls[0]["result"]), 1)
        self.assertTrue(dispatched_calls[0]["result"][0]["ok"])
        self.assertEqual(mock_url.call_count, 1)


if __name__ == "__main__":
    unittest.main()
