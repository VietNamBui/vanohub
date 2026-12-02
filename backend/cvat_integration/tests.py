from __future__ import annotations

import io
from types import SimpleNamespace
from unittest import mock

import requests
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APITestCase

from accounts.models import User
from accounts.testing import ProjectFixture
from jobs.models import JobStatus
from projects.models import ActivityLog
from quality.models import Audit, AuditSample

from . import auto_qc
from .assignee import push_assignees
from .client import (
    MAX_PAGES,
    CvatClient,
    CvatError,
    _validate_base_url,
    _validate_host_header,
    sanitize_cvat_gateway_error,
)
from .models import CvatAccount


class FakeCvatClient:
    """Thay CvatClient thật: ghi lại các lần đặt assignee, trả user CVAT theo token."""

    users = {"tok-ann1": {"id": 11, "username": "cvat_ann1"}, "tok-other": {"id": 99, "username": "cvat_other"}}
    pushed: list[tuple[int, int | None]] = []

    def __init__(self, token=None, **kwargs):
        self.token = token
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> FakeCvatClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def get_self(self):
        if self.token not in self.users:
            raise CvatError("CVAT từ chối xác thực. Kiểm tra tài khoản/token CVAT.")
        return self.users[self.token]

    def set_job_assignee(self, job_id, cvat_user_id):
        FakeCvatClient.pushed.append((job_id, cvat_user_id))


@mock.patch("cvat_integration.assignee.CvatClient", FakeCvatClient)
@mock.patch("cvat_integration.views.CvatClient", FakeCvatClient)
class CvatLinkTests(APITestCase):
    def setUp(self):
        FakeCvatClient.pushed = []
        self.f = ProjectFixture()
        self.client = self.f.client(self.f.ann1)

    def test_link_with_token_stores_only_id_and_username(self):
        response = self.client.post("/api/cvat/link/", {"token": "tok-ann1"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["linked"])
        account = CvatAccount.objects.get(user=self.f.ann1)
        self.assertEqual((account.cvat_user_id, account.cvat_username), (11, "cvat_ann1"))
        self.assertTrue(ActivityLog.objects.filter(action="cvat.link", actor=self.f.ann1).exists())

    def test_invalid_token_is_rejected(self):
        response = self.client.post("/api/cvat/link/", {"token": "sai"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(CvatAccount.objects.exists())

    def test_cvat_account_cannot_be_linked_to_two_people(self):
        CvatAccount.objects.create(user=self.f.ann2, cvat_user_id=11, cvat_username="cvat_ann1")
        response = self.client.post("/api/cvat/link/", {"token": "tok-ann1"}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_linking_pushes_jobs_assigned_before_link(self):
        """Giao trên VanoHub khi chưa liên kết → liên kết xong thì đẩy assignee sang CVAT."""
        job = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, cvat_job_id=500)
        response = self.client.post("/api/cvat/link/", {"token": "tok-ann1"}, format="json")
        self.assertEqual(response.data["sync"], {"pushed": 1, "error": None})
        self.assertEqual(FakeCvatClient.pushed, [(500, 11)])
        job.refresh_from_db()
        self.assertEqual(job.cvat_assignee_id, 11)

    def test_unlink_removes_assignee_on_cvat(self):
        CvatAccount.objects.create(user=self.f.ann1, cvat_user_id=11, cvat_username="cvat_ann1")
        self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, cvat_job_id=501, cvat_assignee_id=11)
        response = self.client.delete("/api/cvat/link/")
        self.assertFalse(response.data["linked"])
        self.assertEqual(FakeCvatClient.pushed, [(501, None)])


@mock.patch("cvat_integration.assignee.CvatClient", FakeCvatClient)
class AssigneePushTests(TestCase):
    def setUp(self):
        FakeCvatClient.pushed = []
        self.f = ProjectFixture()
        CvatAccount.objects.create(user=self.f.ann1, cvat_user_id=11, cvat_username="a1")
        CvatAccount.objects.create(user=self.f.qc1, cvat_user_id=33, cvat_username="q1")

    def test_holder_follows_status(self):
        annotating = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, cvat_job_id=1)
        in_qc1 = self.f.job(status=JobStatus.PENDING_QC1, annotator=self.f.ann1, cvat_job_id=2)
        approved = self.f.job(status=JobStatus.APPROVED, annotator=self.f.ann1, cvat_job_id=3)
        result = push_assignees([annotating, in_qc1, approved])
        self.assertEqual(result, {"pushed": 2, "waiting": 0, "warnings": []})
        self.assertEqual(FakeCvatClient.pushed, [(1, 11), (2, 33)])  # job đã duyệt: không động vào

    def test_unlinked_holder_is_waiting_and_old_assignee_removed(self):
        job = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann2, cvat_job_id=4, cvat_assignee_id=11)
        self.assertEqual(push_assignees([job]), {"pushed": 1, "waiting": 1, "warnings": []})
        self.assertEqual(FakeCvatClient.pushed, [(4, None)])

    def test_unchanged_assignee_is_not_pushed_again(self):
        job = self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, cvat_job_id=5, cvat_assignee_id=11)
        self.assertEqual(push_assignees([job])["pushed"], 0)
        self.assertEqual(FakeCvatClient.pushed, [])

    def test_qc2_sample_holder_is_auditor(self):
        CvatAccount.objects.create(user=self.f.qc2, cvat_user_id=22, cvat_username="q2")
        job = self.f.job(status=JobStatus.PENDING_QC2, cvat_job_id=6)
        audit = Audit.objects.create(
            project=self.f.project,
            batch=self.f.batch,
            method="random",
            sampling_rate=50,
            seed=1,
            eligible_count=1,
            created_by=self.f.pm,
        )
        AuditSample.objects.create(audit=audit, job=job, auditor=self.f.qc2)
        push_assignees([job])
        self.assertEqual(FakeCvatClient.pushed, [(6, 22)])

    def test_pm_assignment_pushes_after_commit(self):
        job = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann2, cvat_job_id=7)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.f.client(self.f.pm).post(
                self.f.url(f"jobs/{job.id}/assign/"), {"annotator": self.f.ann1.id}, format="json"
            )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(FakeCvatClient.pushed, [(7, 11)])

    def test_assignment_succeeds_even_if_cvat_is_down(self):
        job = self.f.job(status=JobStatus.PENDING_ANNOTATION, annotator=self.f.ann2, cvat_job_id=8)
        with (
            mock.patch.object(FakeCvatClient, "set_job_assignee", side_effect=CvatError("down")),
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = self.f.client(self.f.pm).post(
                self.f.url(f"jobs/{job.id}/assign/"), {"annotator": self.f.ann1.id}, format="json"
            )
        self.assertEqual(response.status_code, 200)
        job.refresh_from_db()
        self.assertEqual((job.annotator, job.cvat_assignee_id), (self.f.ann1, None))


class FakeOrgCvat:
    """CVAT giả có organization: user 11 có email (mời được), user 33 không có email."""

    def __init__(self, members=()):
        self.members = list(members)
        self.invited = []
        self.pushed = []

    def list_memberships(self, org_id):
        return [{"user": {"id": uid}, "is_active": True} for uid in self.members]

    def get_user(self, user_id):
        return {
            11: {"id": 11, "username": "a1", "email": "a1@example.com"},
            33: {"id": 33, "username": "q1", "email": ""},
        }[user_id]

    def invite_to_org(self, org_slug, email, role="worker"):
        self.invited.append((org_slug, email, role))

    def set_job_assignee(self, job_id, cvat_user_id):
        self.pushed.append((job_id, cvat_user_id))


class AutoOrgMembershipTests(TestCase):
    """Giao job cho người chưa là thành viên CVAT organization → tự mời (worker) để họ thấy job."""

    def setUp(self):
        self.f = ProjectFixture()
        self.f.project.cvat_org_id, self.f.project.cvat_org_slug = 7, "acme"
        self.f.project.save()
        CvatAccount.objects.create(user=self.f.ann1, cvat_user_id=11, cvat_username="a1")
        CvatAccount.objects.create(user=self.f.qc1, cvat_user_id=33, cvat_username="q1")

    def test_non_member_is_invited_once_then_assigned(self):
        client = FakeOrgCvat()
        jobs = [self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, cvat_job_id=n) for n in (1, 2)]
        result = push_assignees(jobs, client)
        self.assertEqual(client.invited, [("acme", "a1@example.com", "worker")])  # mời một lần cho cả hai job
        self.assertEqual(client.pushed, [(1, 11), (2, 11)])
        self.assertEqual(result["warnings"], [])

    def test_existing_member_is_not_invited(self):
        client = FakeOrgCvat(members=[11])
        push_assignees([self.f.job(status=JobStatus.ANNOTATING, annotator=self.f.ann1, cvat_job_id=3)], client)
        self.assertEqual(client.invited, [])

    def test_user_without_email_still_gets_job_with_warning(self):
        client = FakeOrgCvat()
        result = push_assignees([self.f.job(status=JobStatus.PENDING_QC1, cvat_job_id=4)], client)
        self.assertEqual(client.pushed, [(4, 33)])
        self.assertEqual(len(result["warnings"]), 1)
        self.assertIn("chưa có email", result["warnings"][0])


class CvatClientHardeningTests(SimpleTestCase):
    def test_validate_base_url_rejects_bad_urls_and_enforces_https(self):
        _validate_base_url("http://cvat.internal:8080")
        _validate_base_url("https://cvat.example.com/subpath")

        bad_urls = [
            "ftp://cvat.internal",
            "file:///etc/passwd",
            "http://",
            "http://user:pass@cvat.internal:8080",
            "http://cvat.internal:8080?foo=bar",
            "http://cvat.internal:8080#frag",
            "http://cvat.internal:8080?",
            "http://cvat.internal:99999",
            "http://cvat.internal:0",
            "http://cvat.internal\r\n",
        ]
        for url in bad_urls:
            with self.subTest(url=url), self.assertRaises(CvatError):
                _validate_base_url(url)

        with override_settings(CVAT_REQUIRE_HTTPS=True):
            with self.assertRaises(CvatError):
                _validate_base_url("http://cvat.internal:8080")
            _validate_base_url("https://cvat.internal:8443")

    def test_validate_host_header_rejects_injection_and_warns_sni_mismatch(self):
        self.assertEqual(_validate_host_header("", base_url="http://127.0.0.1:8080"), "")
        self.assertEqual(_validate_host_header("localhost:8080", base_url="http://127.0.0.1:8080"), "localhost:8080")
        self.assertEqual(
            _validate_host_header("[2001:db8::1]:8443", base_url="http://[::1]:8443"), "[2001:db8::1]:8443"
        )

        bad_hosts = [
            "localhost\r\nX-Evil: 1",
            "bad host",
            "host/path",
            "host\\path",
            "user@host",
            "host?a=1",
            "host#frag",
            "host:0",
            "host:70000",
            "host:",
            "[::1",
            "[not-ipv6]",
            "-bad-.example.com",
            "   ",
        ]
        for raw in bad_hosts:
            with self.subTest(raw=raw), self.assertRaises(CvatError):
                _validate_host_header(raw, base_url="http://127.0.0.1:8080")

        with self.assertLogs("cvat_integration.client", level="WARNING") as logs:
            header = _validate_host_header("public.cvat.example", base_url="https://10.0.0.5:8443")
        self.assertEqual(header, "public.cvat.example")
        self.assertTrue(any("TLS SNI" in msg for msg in logs.output))

    def test_client_init_validates_token_sets_trust_env_false_and_strips_token(self):
        with override_settings(CVAT_URL="http://127.0.0.1:8080", CVAT_HOST_HEADER="localhost:8080"):
            client = CvatClient(token="  tok-valid-123  ")
            try:
                self.assertFalse(client.session.trust_env)
                self.assertEqual(client.session.headers["Authorization"], "Bearer tok-valid-123")
                self.assertEqual(client.session.headers["Host"], "localhost:8080")
            finally:
                client.close()

            for bad_token in ("tok with space", "tok\nline", "tok\x7fdel", "tôken", "   "):
                with self.subTest(bad_token=bad_token), self.assertRaises(CvatError):
                    CvatClient(token=bad_token)

    def test_request_streams_disables_redirects_closes_response_and_rejects_3xx(self):
        client = CvatClient(base_url="http://cvat.internal:8080", token="tok-123")
        try:
            redirect_resp = mock.Mock(status_code=302, headers={"Location": "http://169.254.169.254/latest"})
            with mock.patch.object(client.session, "request", return_value=redirect_resp) as req:
                with self.assertRaises(CvatError) as ctx:
                    client._request("GET", "server/about")
                self.assertNotIn("169.254.169.254", str(ctx.exception))
                self.assertIn("302", str(ctx.exception))
                self.assertTrue(req.call_args.kwargs["stream"])
                self.assertFalse(req.call_args.kwargs["allow_redirects"])
                redirect_resp.close.assert_called_once()
        finally:
            client.close()

    def test_request_hides_upstream_error_text_and_sanitizes_request_exception(self):
        client = CvatClient(base_url="http://10.99.0.5:8080", token="tok-123")
        try:
            err_resp = mock.Mock(status_code=500, ok=False, text="Internal stacktrace with secret_db_pw")
            with mock.patch.object(client.session, "request", return_value=err_resp):
                with self.assertRaises(CvatError) as ctx:
                    client._request("GET", "projects")
                self.assertNotIn("secret_db_pw", str(ctx.exception))
                self.assertNotIn("Internal stacktrace", str(ctx.exception))
                self.assertIn("500", str(ctx.exception))
                err_resp.close.assert_called_once()

            with (
                mock.patch.object(
                    client.session,
                    "request",
                    side_effect=requests.ConnectionError("Failed to connect to http://10.99.0.5:8080 token=leak123"),
                ),
                self.assertLogs("cvat_integration.client", level="WARNING") as logs,
                self.assertRaises(CvatError) as ctx,
            ):
                client._request("GET", "projects")
            self.assertEqual(str(ctx.exception), "Không kết nối được tới máy chủ CVAT.")
            self.assertNotIn("10.99.0.5", str(ctx.exception))
            self.assertNotIn("leak123", str(ctx.exception))
            self.assertTrue(any("ConnectionError" in msg for msg in logs.output))
        finally:
            client.close()

    def test_read_json_body_enforces_content_length_stream_bytes_and_deadline(self):
        client = CvatClient(base_url="http://cvat.internal:8080", token="tok-123", max_response_bytes=16)
        try:
            # 1. Content-Length pre-check
            oversized_header = mock.Mock(status_code=200, ok=True, headers={"Content-Length": "1024"})
            with mock.patch.object(client.session, "request", return_value=oversized_header):
                with self.assertRaises(CvatError):
                    client._request("GET", "server/about")
                oversized_header.close.assert_called_once()

            # 2. Streaming chunk cap on real requests.Response
            stream_resp = requests.Response()
            stream_resp.status_code = 200
            stream_resp.raw = io.BytesIO(b'{"payload": "' + (b"x" * 64) + b'"}')
            with (
                mock.patch.object(client.session, "request", return_value=stream_resp),
                self.assertRaises(CvatError),
            ):
                client._request("GET", "server/about")

            # 3. Streaming deadline cap on real requests.Response
            slow_resp = requests.Response()
            slow_resp.status_code = 200
            slow_resp.raw = io.BytesIO(b'{"ok": true}')
            with (
                mock.patch.object(client.session, "request", return_value=slow_resp),
                mock.patch("cvat_integration.client.time.monotonic", side_effect=[100.0, 105.0]),
                self.assertRaises(CvatError),
            ):
                client._request("GET", "server/about", timeout=1.0)

            # 4. Valid real streaming requests.Response succeeds
            ok_resp = requests.Response()
            ok_resp.status_code = 200
            ok_resp.raw = io.BytesIO(b'{"ok": 1}')
            with mock.patch.object(client.session, "request", return_value=ok_resp):
                self.assertEqual(client._request("GET", "server/about"), {"ok": 1})
        finally:
            client.close()

    def test_get_all_enforces_max_pages_ceiling(self):
        client = CvatClient(base_url="http://cvat.internal:8080", token="tok-123")
        try:
            with (
                mock.patch.object(
                    client, "_get", return_value={"results": [{"id": 1}], "next": "http://cvat/p2"}
                ) as get,
                self.assertRaises(CvatError) as ctx,
            ):
                client._get_all("projects")
            self.assertEqual(get.call_count, MAX_PAGES)
            self.assertIn(str(MAX_PAGES), str(ctx.exception))
        finally:
            client.close()

    def test_sanitize_cvat_gateway_error_redacts_secrets_and_urls(self):
        msg = sanitize_cvat_gateway_error(
            CvatError("Error at http://10.10.1.2:8080/api/jobs Authorization: Bearer secret_token_12345 token=abc")
        )
        self.assertNotIn("10.10.1.2", msg)
        self.assertNotIn("secret_token_12345", msg)
        self.assertNotIn("abc", msg)
        self.assertIn("[CVAT]", msg)
        self.assertIn("[REDACTED]", msg)


class CvatViewsHardeningTests(APITestCase):
    def setUp(self):
        self.f = ProjectFixture("CVAT_VIEW")

    def test_status_uses_context_manager_and_sanitizes_errors(self):
        closed_flags: list[bool] = []

        class FailingClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                closed_flags.append(True)

            def about(self):
                raise CvatError("Cannot reach http://10.20.30.40:8080 Bearer tok_secret_xyz")

        with mock.patch("cvat_integration.views.CvatClient", FailingClient):
            res = self.f.client(self.f.pm).get("/api/cvat/status/")
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.data["connected"])
        self.assertEqual(closed_flags, [True])
        self.assertNotIn("10.20.30.40", res.data["detail"])
        self.assertNotIn("tok_secret_xyz", res.data["detail"])

    def test_link_preserves_400_auth_message_and_sanitizes_gateway_error(self):
        class AuthFailClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                pass

            def get_self(self):
                raise CvatError("CVAT từ chối xác thực tại http://10.20.30.40:8080")

        with mock.patch("cvat_integration.views.CvatClient", AuthFailClient):
            res_auth = self.f.client(self.f.ann1).post("/api/cvat/link/", {"token": "bad"}, format="json")
        self.assertEqual(res_auth.status_code, 400)
        self.assertIn("Token không hợp lệ", res_auth.data["detail"])

        class LeakClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                pass

            def get_self(self):
                raise CvatError("Error http://10.20.30.40:8080 token=secret999")

        with mock.patch("cvat_integration.views.CvatClient", LeakClient):
            res_leak = self.f.client(self.f.ann1).post("/api/cvat/link/", {"token": "tok"}, format="json")
        self.assertEqual(res_leak.status_code, 400)
        self.assertNotIn("10.20.30.40", res_leak.data["detail"])
        self.assertNotIn("secret999", res_leak.data["detail"])

    def test_create_organization_closes_client_and_sanitizes_502(self):
        CvatAccount.objects.create(user=self.f.pm, cvat_user_id=55, cvat_username="pm_cvat")
        closed_flags: list[bool] = []

        class OrgFailClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                closed_flags.append(True)

            def list_organizations(self):
                raise CvatError("Timeout at http://10.0.0.9:8080/api Bearer very_secret_token")

        with mock.patch("cvat_integration.views.CvatClient", OrgFailClient):
            res = self.f.client(self.f.pm).post("/api/cvat/organizations/", {"name": "NewOrg"}, format="json")
        self.assertEqual(res.status_code, 502)
        self.assertEqual(closed_flags, [True])
        self.assertNotIn("10.0.0.9", res.data["detail"])
        self.assertNotIn("very_secret_token", res.data["detail"])

    def test_sync_organizations_filters_cross_tenant_metadata_and_sanitizes_502(self):
        sync_payload = {
            "created": [self.f.project.name, "SecretOrg"],
            "updated": ["SecretOrg", self.f.project.name],
            "pm_added": [
                {"organization": self.f.project.name, "user": "pm1"},
                {"organization": "SecretOrg", "user": "other_pm"},
            ],
            "members_added": [
                {"organization": self.f.project.name, "user": "ann1"},
                {"organization": "SecretOrg", "user": "other_ann"},
            ],
            "waiting": [{"cvat_org_id": 999, "name": "UnlinkedOrg", "reason": "No PM"}],
        }
        with mock.patch("cvat_integration.views.sync_organizations", return_value=sync_payload):
            res = self.f.client(self.f.ann1).post("/api/cvat/sync-organizations/", {}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["created"], [self.f.project.name])
        self.assertEqual(res.data["updated"], [self.f.project.name])
        self.assertEqual(res.data["pm_added"], [{"organization": self.f.project.name, "user": "pm1"}])
        self.assertEqual(res.data["members_added"], [{"organization": self.f.project.name, "user": "ann1"}])
        self.assertEqual(res.data["waiting"], [])

        su = User.objects.create_superuser("cvat_su", password="pw", email="su@example.com")
        with mock.patch("cvat_integration.views.sync_organizations", return_value=sync_payload):
            su_res = self.f.client(su).post("/api/cvat/sync-organizations/", {}, format="json")
        self.assertEqual(su_res.status_code, 200)
        self.assertEqual(su_res.data, sync_payload)

        with mock.patch(
            "cvat_integration.views.sync_organizations",
            side_effect=CvatError("Down at http://10.1.2.3:8080/api token=supersecret"),
        ):
            err_res = self.f.client(self.f.ann1).post("/api/cvat/sync-organizations/", {}, format="json")
        self.assertEqual(err_res.status_code, 502)
        self.assertNotIn("10.1.2.3", err_res.data["detail"])
        self.assertNotIn("supersecret", err_res.data["detail"])

    def test_link_filters_cross_tenant_orgs_and_sanitizes_sync_errors(self):
        sync_payload = {
            "created": [self.f.project.name, "OtherTenantOrg"],
            "updated": ["OtherTenantOrg"],
            "pm_added": [{"organization": "OtherTenantOrg", "user": "x"}],
            "members_added": [{"organization": self.f.project.name, "user": "ann1"}],
            "waiting": [{"cvat_org_id": 88, "name": "HiddenWaiting", "reason": "No PM"}],
        }
        with (
            mock.patch("cvat_integration.views.CvatClient", FakeCvatClient),
            mock.patch("cvat_integration.assignee.CvatClient", FakeCvatClient),
            mock.patch("cvat_integration.views.sync_organizations_quietly", return_value=sync_payload),
        ):
            res = self.f.client(self.f.ann1).post("/api/cvat/link/", {"token": "tok-ann1"}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            res.data["organizations"],
            {
                "created": [self.f.project.name],
                "updated": [],
                "pm_added": [],
                "members_added": [{"organization": self.f.project.name, "user": "ann1"}],
                "waiting": [],
            },
        )

        with (
            mock.patch("cvat_integration.views.CvatClient", FakeCvatClient),
            mock.patch("cvat_integration.assignee.CvatClient", FakeCvatClient),
            mock.patch(
                "cvat_integration.views.sync_organizations_quietly",
                return_value={"error": "Fail http://10.1.1.1:8080 Bearer leak_tok_12345"},
            ),
        ):
            err_res = self.f.client(self.f.ann1).post("/api/cvat/link/", {"token": "tok-other"}, format="json")
        self.assertEqual(err_res.status_code, 200)
        self.assertNotIn("10.1.1.1", err_res.data["organizations"]["error"])
        self.assertNotIn("leak_tok_12345", err_res.data["organizations"]["error"])


class AutoQcHardeningTests(TestCase):
    def test_validate_auto_qc_url_rejects_unsafe_urls(self):
        self.assertTrue(auto_qc._validate_auto_qc_url("http://autoqc:9000"))
        self.assertTrue(auto_qc._validate_auto_qc_url("https://autoqc.internal/v1"))
        self.assertFalse(auto_qc._validate_auto_qc_url(""))
        for bad in (
            "ftp://autoqc",
            "http://user:pass@autoqc",
            "http://autoqc?x=1",
            "http://autoqc#frag",
            "http://autoqc:99999",
            "http://autoqc\r\n",
        ):
            with self.subTest(bad=bad), override_settings(AUTO_QC_URL=bad):
                self.assertFalse(auto_qc.available())
                self.assertIsNone(auto_qc._tool_status([1]))

    def test_trigger_refuses_unsigned_webhook_when_debug_false(self):
        job = SimpleNamespace(cvat_job_id=42, auto_qc_state="", auto_qc_started_at=None, auto_qc_finished_at=None)
        with (
            override_settings(AUTO_QC_URL="http://autoqc", AUTO_QC_SECRET="", DEBUG=False),
            mock.patch("cvat_integration.auto_qc.requests.Session") as session_cls,
        ):
            self.assertFalse(auto_qc.trigger(job))
            session_cls.assert_not_called()

        mock_session = mock.MagicMock()
        mock_session.__enter__.return_value = mock_session
        mock_session.post.return_value = mock.Mock(status_code=200, ok=True, json=lambda: {"accepted": True})
        with (
            override_settings(AUTO_QC_URL="http://autoqc", AUTO_QC_SECRET="", DEBUG=True),
            mock.patch("cvat_integration.auto_qc.requests.Session", return_value=mock_session),
        ):
            self.assertTrue(auto_qc.trigger(job))
        self.assertFalse(mock_session.trust_env)
        self.assertNotIn("X-Signature-256", mock_session.post.call_args.kwargs["headers"])

    def test_trigger_and_tool_status_use_session_trust_env_false_and_reject_3xx(self):
        job = SimpleNamespace(cvat_job_id=43, auto_qc_state="", auto_qc_started_at=None, auto_qc_finished_at=None)
        redirect_session = mock.MagicMock()
        redirect_session.__enter__.return_value = redirect_session
        redirect_session.post.return_value = mock.Mock(status_code=302, ok=True, json=lambda: {"accepted": True})
        redirect_session.get.return_value = mock.Mock(status_code=301, json=lambda: {"jobs": {"43": {}}})

        with (
            override_settings(AUTO_QC_URL="http://autoqc", AUTO_QC_SECRET="sec", DEBUG=False),
            mock.patch("cvat_integration.auto_qc.requests.Session", return_value=redirect_session),
        ):
            self.assertFalse(auto_qc.trigger(job))
            self.assertIsNone(auto_qc._tool_status([43]))

        self.assertFalse(redirect_session.trust_env)
        self.assertFalse(redirect_session.post.call_args.kwargs["allow_redirects"])
        self.assertEqual(redirect_session.post.call_args.kwargs["timeout"], 10)
        self.assertFalse(redirect_session.get.call_args.kwargs["allow_redirects"])
        self.assertEqual(redirect_session.get.call_args.kwargs["timeout"], 10)
