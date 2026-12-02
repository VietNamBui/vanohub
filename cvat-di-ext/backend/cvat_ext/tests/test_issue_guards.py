# SPDX-License-Identifier: MIT

# pyright: reportMissingImports=false

"""Regression tests for the gate's comment, bulk and reopen guards.

Each test of `CommentGuardTest`, `BulkTransitionTest` and `ReopenMarkerTest` closes one way an
annotator could get an issue (hand-made or auto-filed by the pre-label check) past the gate.
No database: models, IAM and OPA are mocked, and SimpleTestCase refuses any query.
"""

from __future__ import annotations

import contextlib
import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

from django.test import SimpleTestCase, override_settings  # type: ignore[import-unresolved]
from rest_framework.exceptions import PermissionDenied, ValidationError  # type: ignore[import-unresolved]

from cvat_ext import apps as ext_apps
from cvat_ext import defect_matrix, issue_gate, permissions as ext_permissions, views as ext_views
from cvat_ext.issue_gate import (
    REOPEN_ACTOR_ATTR,
    TaxonomyCode,
    check_user_can_delete_comment,
    check_user_can_edit_comment,
    check_user_can_mark_addressed,
    needs_reopen_marker,
)

ANNOTATOR, QC_AUTHOR, TASK_OWNER, OTHER = 1, 3, 4, 5

TAXONOMY = {
    "GEO-HDG": TaxonomyCode(owner="annotator", severity="major"),
    "GEO-TILT": TaxonomyCode(owner="annotator", severity="minor"),
    "FMT-FRAME": TaxonomyCode(owner="pipeline", severity="critical"),
}

IAM_USER = {"group_name": "user", "org_role": None}


def _c(cid: int, message: str, owner_id: int = QC_AUTHOR) -> SimpleNamespace:
    return SimpleNamespace(id=cid, message=message, owner_id=owner_id)


def _issue(*comments: SimpleNamespace, stage: str = "annotation", resolved: bool = False,
           owner_id: int = QC_AUTHOR, issue_id: int = 10) -> SimpleNamespace:
    task = SimpleNamespace(owner_id=TASK_OWNER, assignee_id=None, project=None)
    job = SimpleNamespace(id=7, assignee_id=ANNOTATOR, stage=stage, segment=SimpleNamespace(task=task))
    ordered = sorted(comments, key=lambda c: c.id)
    rel = SimpleNamespace(
        order_by=lambda *_: SimpleNamespace(first=lambda: ordered[0] if ordered else None),
        all=lambda: list(ordered),
    )
    issue = SimpleNamespace(id=issue_id, owner_id=owner_id, assignee_id=None, job=job,
                            resolved=resolved, comments=rel)
    for c in comments:
        c.issue = issue
    return issue


def _req(user_id: int) -> SimpleNamespace:
    return SimpleNamespace(user=SimpleNamespace(id=user_id))


@contextlib.contextmanager
def _iam(taxonomy: dict[str, TaxonomyCode] | None = None):
    with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value=IAM_USER), \
            mock.patch.object(issue_gate, "get_configured_taxonomy", return_value=taxonomy or TAXONOMY):
        yield


HAND = "[GEO-HDG][major] heading flipped"
AUTO = "[GEO-HDG][major][REF:auto:track:12:heading_flip] heading flipped [FRAMES:3-9]"


class NeedsReopenMarkerTest(SimpleTestCase):
    def test_no_marker_needed_without_lifecycle_history(self):
        self.assertFalse(needs_reopen_marker([_c(1, HAND), _c(2, "please check")]))

    def test_needed_after_addressed_unclear_or_not_an_issue(self):
        for marker in ("[ADDRESSED]", "[UNCLEAR]", "[NOT-AN-ISSUE]"):
            with self.subTest(marker=marker):
                self.assertTrue(needs_reopen_marker([_c(1, HAND), _c(2, marker)]))

    def test_not_needed_when_already_reopened(self):
        # the plugin writes [REOPENED] before saving resolved=False; the signal must not duplicate it
        self.assertFalse(needs_reopen_marker([_c(1, HAND), _c(2, "[ADDRESSED]"), _c(3, "[REOPENED]")]))

    def test_auto_check_reopen_comment_counts_as_reopened(self):
        self.assertFalse(needs_reopen_marker([
            _c(1, AUTO), _c(2, "[ADDRESSED] Auto-check passed (fix verified)"),
            _c(3, "[REOPENED] Auto-check detected that defect persists on frame 4"),
        ]))

    def test_order_is_by_id_not_list_order(self):
        self.assertTrue(needs_reopen_marker([_c(3, "[ADDRESSED]"), _c(1, HAND), _c(2, "[REOPENED]")]))


@override_settings(ISSUE_GATE_ENABLED=True)
class CommentGuardTest(SimpleTestCase):
    def test_annotator_cannot_edit_qc_reopened_marker(self):
        # bypass: rewriting [REOPENED] made the issue "addressed" again and passed submission
        reopened = _c(3, "[REOPENED]", owner_id=QC_AUTHOR)
        _issue(_c(1, HAND), _c(2, "[ADDRESSED]", owner_id=ANNOTATOR), reopened)
        with _iam(), self.assertRaises(PermissionDenied):
            check_user_can_edit_comment(_req(ANNOTATOR), reopened, "ok")

    def test_annotator_cannot_delete_qc_reopened_marker(self):
        reopened = _c(3, "[REOPENED] Auto-check detected that defect persists", owner_id=TASK_OWNER)
        _issue(_c(1, AUTO, owner_id=TASK_OWNER), _c(2, "[ADDRESSED]", owner_id=ANNOTATOR), reopened)
        with _iam(), self.assertRaises(PermissionDenied):
            check_user_can_delete_comment(_req(ANNOTATOR), reopened)

    def test_even_qc_cannot_delete_markers(self):
        marker = _c(2, "[NOT-AN-ISSUE]")
        _issue(_c(1, HAND), marker, resolved=True)
        with _iam(), self.assertRaises(PermissionDenied):
            check_user_can_delete_comment(_req(TASK_OWNER), marker)

    def test_nobody_can_delete_the_first_comment(self):
        # bypass: reply "[GEO-TILT][minor] ...", delete the first comment, the minor reply becomes
        # the issue's type and stops blocking acceptance
        first = _c(1, HAND)
        _issue(first, _c(2, "[GEO-TILT][minor] tiny", owner_id=ANNOTATOR))
        for user in (ANNOTATOR, QC_AUTHOR, TASK_OWNER):
            with self.subTest(user=user), _iam(), self.assertRaises(PermissionDenied):
                check_user_can_delete_comment(_req(user), first)

    def test_reply_can_be_deleted_by_its_author_or_qc_only(self):
        reply = _c(2, "fixed it", owner_id=ANNOTATOR)
        qc_reply = _c(3, "not yet", owner_id=QC_AUTHOR)
        _issue(_c(1, HAND), reply, qc_reply)
        with _iam():
            check_user_can_delete_comment(_req(ANNOTATOR), reply)
            check_user_can_delete_comment(_req(TASK_OWNER), reply)
            with self.assertRaises(PermissionDenied):
                check_user_can_delete_comment(_req(ANNOTATOR), qc_reply)

    def test_only_the_author_edits_a_reply(self):
        reply = _c(2, "fixed it", owner_id=ANNOTATOR)
        qc_reply = _c(3, "not yet", owner_id=QC_AUTHOR)
        _issue(_c(1, HAND), reply, qc_reply)
        with _iam():
            check_user_can_edit_comment(_req(ANNOTATOR), reply, "fixed it on frame 4")
            with self.assertRaises(PermissionDenied):
                check_user_can_edit_comment(_req(ANNOTATOR), qc_reply, "ok")

    def test_an_edit_cannot_turn_a_reply_into_a_marker(self):
        reply = _c(2, "fixed it", owner_id=ANNOTATOR)
        _issue(_c(1, HAND), reply)
        for marker in ("[ADDRESSED]", "[REOPENED]", "[NOT-AN-ISSUE]", "[UNCLEAR]"):
            with self.subTest(marker=marker), _iam(), self.assertRaises(PermissionDenied):
                check_user_can_edit_comment(_req(ANNOTATOR), reply, marker)

    def test_annotator_cannot_edit_the_first_comment(self):
        first = _c(1, HAND)
        _issue(first)
        with _iam(), self.assertRaises(PermissionDenied):
            check_user_can_edit_comment(_req(ANNOTATOR), first, "[GEO-HDG][major] fine now")

    def test_qc_can_edit_first_comment_text_but_not_its_type(self):
        first = _c(1, HAND)
        _issue(first)
        with _iam():
            check_user_can_edit_comment(_req(QC_AUTHOR), first, "[GEO-HDG][major] heading flipped on 3-9")
            with self.assertRaises(ValidationError):
                check_user_can_edit_comment(_req(QC_AUTHOR), first, "[GEO-TILT][minor] heading")

    def test_first_comment_of_auto_filed_issue_is_immutable(self):
        # the auto-check finds its issues by [REF:auto:...] and verifies fixes over [FRAMES:a-b]:
        # shrinking the span to one loaded frame would let the next run mark it fixed
        first = _c(1, AUTO, owner_id=TASK_OWNER)
        _issue(first, owner_id=TASK_OWNER)
        edited = AUTO.replace("[FRAMES:3-9]", "[FRAMES:3-3]")
        for user in (ANNOTATOR, TASK_OWNER):
            with self.subTest(user=user), _iam(), self.assertRaises(PermissionDenied):
                check_user_can_edit_comment(_req(user), first, edited)

    @override_settings(ISSUE_GATE_ENABLED=False)
    def test_upstream_rules_while_the_gate_is_off(self):
        first = _c(1, HAND)
        marker = _c(2, "[REOPENED]")
        _issue(first, marker)
        check_user_can_delete_comment(_req(ANNOTATOR), first)
        check_user_can_edit_comment(_req(ANNOTATOR), marker, "ok")


@override_settings(ISSUE_GATE_ENABLED=True)
class MarkAddressedTest(SimpleTestCase):
    def test_assigned_annotator_during_annotation(self):
        with _iam():
            check_user_can_mark_addressed(_req(ANNOTATOR), _issue(_c(1, HAND)))

    def test_job_assignee_outside_annotation_is_refused(self):
        # an org worker left assigned when the job moves to validation/acceptance is neither QC nor an active annotator
        worker_iam = {"group_name": "user", "org_role": "worker"}
        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value=worker_iam), \
                mock.patch.object(issue_gate, "get_configured_taxonomy", return_value=TAXONOMY):
            with self.assertRaises(PermissionDenied):
                check_user_can_mark_addressed(_req(ANNOTATOR), _issue(_c(1, HAND), stage="acceptance"))

    def test_escalation_owned_defect_is_refused_for_annotator(self):
        tax = {**TAXONOMY, "CLS-UNK": TaxonomyCode(owner="escalation", severity="major")}
        with _iam(tax), self.assertRaises(ValidationError):
            check_user_can_mark_addressed(_req(ANNOTATOR), _issue(_c(1, "[CLS-UNK][major] unknown")))

    def test_non_assignee_is_refused_during_annotation(self):
        with _iam(), self.assertRaises(PermissionDenied):
            check_user_can_mark_addressed(_req(OTHER), _issue(_c(1, HAND)))

    def test_pipeline_owned_defect_is_refused(self):
        with _iam(), self.assertRaises(ValidationError):
            check_user_can_mark_addressed(_req(ANNOTATOR), _issue(_c(1, "[FMT-FRAME][critical] x")))

    def test_resolved_issue_is_refused(self):
        with _iam(), self.assertRaises(ValidationError):
            check_user_can_mark_addressed(_req(TASK_OWNER), _issue(_c(1, HAND), resolved=True))


class _FakeQS(list):
    def filter(self, **kw):
        ids = set(kw.get("id__in", []))
        return _FakeQS(i for i in self if i.id in ids)


class _FakeIssueRow(SimpleNamespace):
    def save(self, update_fields=None):
        self.saved = list(update_fields or [])


def _row(issue_id: int, *messages: str, resolved: bool = False) -> _FakeIssueRow:
    comments = [_c(i + 1, m) for i, m in enumerate(messages)]
    return _FakeIssueRow(id=issue_id, resolved=resolved, comments=SimpleNamespace(all=lambda: comments))


class BulkTransitionTest(SimpleTestCase):
    def _run(self, rows: list[_FakeIssueRow], transition: str, authorize=None, **kw: Any):
        created: list[tuple[int, str]] = []
        issues_rel = mock.Mock()
        issues_rel.select_related.return_value.prefetch_related.return_value.all.return_value = _FakeQS(rows)
        job = SimpleNamespace(issues=issues_rel)
        comment_cls = mock.Mock()
        comment_cls.objects.create.side_effect = lambda issue, owner, message: created.append((issue.id, message))
        with mock.patch("cvat.apps.engine.models.Job") as job_cls, \
                mock.patch("cvat.apps.engine.models.Comment", comment_cls), \
                mock.patch.object(defect_matrix.transaction, "atomic", contextlib.nullcontext):
            job_cls.objects.get.return_value = job
            res = defect_matrix.bulk_transition_job_issues(
                7, SimpleNamespace(id=OTHER), transition=transition, authorize=authorize, **kw
            )
        return res, created

    def test_refused_issues_are_skipped_and_reported(self):
        # bypass: bulk "addressed" used to skip every check, including pipeline-owned FMT issues
        rows = [_row(1, HAND), _row(2, "[FMT-FRAME][critical] no points")]

        def authorize(issue):
            if issue.id == 2:
                raise ValidationError("Pipeline-owned defect (FMT-FRAME) cannot be marked addressed by annotator")

        res, created = self._run(rows, "addressed", authorize)
        self.assertEqual(created, [(1, "[ADDRESSED]")])
        self.assertEqual(res["transitioned_count"], 1)
        self.assertEqual([s["id"] for s in res["skipped"]], [2])
        self.assertIn("FMT-FRAME", res["skipped"][0]["reason"])

    def test_permission_refusal_changes_nothing(self):
        rows = [_row(1, HAND)]

        def authorize(_issue):
            raise PermissionDenied("Only QC can resolve or reopen issues")

        res, created = self._run(rows, "resolve", authorize)
        self.assertFalse(rows[0].resolved)
        self.assertEqual((res["transitioned_count"], created), (0, []))

    def test_noop_issues_are_not_authorized_or_reported(self):
        rows = [_row(1, HAND, resolved=True)]
        authorize = mock.Mock()
        res, _ = self._run(rows, "resolve", authorize)
        authorize.assert_not_called()
        self.assertEqual(res["skipped"], [])

    def test_reopen_adds_marker_only_when_needed(self):
        rows = [
            _row(1, HAND, "[ADDRESSED]", resolved=True),
            _row(2, HAND, resolved=True),
            _row(3, HAND, "[ADDRESSED]", "[REOPENED]", resolved=True),
        ]
        res, created = self._run(rows, "reopen")
        self.assertEqual(created, [(1, "[REOPENED]")])
        self.assertEqual(res["transitioned_count"], 3)
        self.assertTrue(all(not r.resolved for r in rows))


class BulkViewAuthorizeTest(SimpleTestCase):
    """The bulk view hands every issue to upstream's issue-update check and the gate's rule."""

    def _authorize(self, transition: str, opa_allows: bool = True):
        captured: dict[str, Any] = {}

        def fake_bulk(job_id, user, **kw):
            captured.update(kw)
            return {"job_id": job_id, "transition": kw["transition"], "transitioned_count": 0, "skipped": []}

        perm_cls = mock.Mock()
        perm_cls.Scopes.UPDATE = "update"
        perm_cls.return_value.check_access.return_value = SimpleNamespace(
            allow=opa_allows, reasons=[] if opa_allows else ["not issue staff"]
        )
        request = SimpleNamespace(user=SimpleNamespace(id=ANNOTATOR), data={"transition": transition})
        with mock.patch.object(ext_views, "_get_authorized_job", return_value=SimpleNamespace(id=7)), \
                mock.patch.object(ext_views, "get_iam_context", return_value=IAM_USER), \
                mock.patch.object(ext_views, "user_can_flag_defects", return_value=True), \
                mock.patch.object(ext_views, "user_can_flag_issues", return_value=True), \
                mock.patch.object(ext_views, "bulk_transition_job_issues", side_effect=fake_bulk), \
                mock.patch.object(ext_views, "IssuePermission", perm_cls):
            ext_views.JobBulkIssueQcTransitionView().post(request, 7)
        return captured["authorize"], perm_cls

    def test_addressed_uses_the_single_issue_rule(self):
        authorize, _ = self._authorize("addressed")
        issue = SimpleNamespace(id=1, owner_id=QC_AUTHOR, assignee_id=None)
        with mock.patch.object(ext_views, "IssuePermission") as perm_cls, \
                mock.patch.object(ext_views, "check_user_can_mark_addressed") as rule:
            perm_cls.return_value.check_access.return_value = SimpleNamespace(allow=True, reasons=[])
            authorize(issue)
            rule.assert_called_once()

    def test_opa_refusal_is_raised_and_cached_per_owner_assignee(self):
        authorize, _ = self._authorize("resolve")
        with mock.patch.object(ext_views, "IssuePermission") as perm_cls:
            perm_cls.Scopes.UPDATE = "update"
            perm_cls.return_value.check_access.return_value = SimpleNamespace(allow=False, reasons=["no"])
            for issue_id in (1, 2):
                with self.assertRaises(PermissionDenied):
                    authorize(SimpleNamespace(id=issue_id, owner_id=QC_AUTHOR, assignee_id=None))
            self.assertEqual(perm_cls.return_value.check_access.call_count, 1)


class ReopenMarkerTest(SimpleTestCase):
    """A plain `PATCH /api/issues/<id> {"resolved": false}` (stock 2D UI) also ends as "open"."""

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_signal_adds_marker_after_resolved_to_unresolved(self):
        instance = SimpleNamespace(pk=10, id=10, resolved=False, _state=SimpleNamespace(adding=False))
        actor = SimpleNamespace(id=TASK_OWNER)
        setattr(instance, REOPEN_ACTOR_ATTR, actor)
        with mock.patch("cvat.apps.engine.models.Issue") as issue_cls, \
                mock.patch.object(issue_gate, "add_reopen_marker_if_needed") as add:
            issue_cls.objects.filter.return_value.values_list.return_value.first.return_value = True
            ext_apps._remember_issue_was_resolved(None, instance)
            ext_apps._mark_reopened_issue(None, instance)
        add.assert_called_once_with(instance, actor)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_signal_ignores_saves_that_do_not_reopen(self):
        cases = [
            SimpleNamespace(pk=10, id=10, resolved=True, _state=SimpleNamespace(adding=False)),
            SimpleNamespace(pk=None, id=None, resolved=False, _state=SimpleNamespace(adding=True)),
        ]
        with mock.patch("cvat.apps.engine.models.Issue") as issue_cls, \
                mock.patch.object(issue_gate, "add_reopen_marker_if_needed") as add:
            issue_cls.objects.filter.return_value.values_list.return_value.first.return_value = False
            cases.append(SimpleNamespace(pk=11, id=11, resolved=False, _state=SimpleNamespace(adding=False)))
            for inst in cases:
                ext_apps._remember_issue_was_resolved(None, inst)
                ext_apps._mark_reopened_issue(None, inst)
        add.assert_not_called()

    @override_settings(ISSUE_GATE_ENABLED=False)
    def test_signal_is_off_with_the_gate(self):
        instance = SimpleNamespace(pk=10, id=10, resolved=False, _state=SimpleNamespace(adding=False))
        with mock.patch.object(issue_gate, "add_reopen_marker_if_needed") as add:
            ext_apps._remember_issue_was_resolved(None, instance)
            ext_apps._mark_reopened_issue(None, instance)
        add.assert_not_called()

    def test_add_reopen_marker_is_idempotent(self):
        comment_cls = mock.Mock()
        comment_cls.objects.filter.return_value.only.return_value = [_c(1, HAND), _c(2, "[ADDRESSED]")]
        issue = SimpleNamespace(id=10)
        with mock.patch("cvat.apps.engine.models.Comment", comment_cls):
            issue_gate.add_reopen_marker_if_needed(issue, "qc")
            comment_cls.objects.create.assert_called_once_with(issue=issue, owner="qc", message="[REOPENED]")
            comment_cls.objects.create.reset_mock()
            comment_cls.objects.filter.return_value.only.return_value = [
                _c(1, HAND), _c(2, "[ADDRESSED]"), _c(3, "[REOPENED]"),
            ]
            self.assertIsNone(issue_gate.add_reopen_marker_if_needed(issue, "qc"))
            comment_cls.objects.create.assert_not_called()


class PermissionRoutingTest(SimpleTestCase):
    """IssueGateEnforcer sends comment deletes and edits to the guards, and tags reopening issues."""

    def setUp(self):
        self.issue_vs = type("IssueVS", (), {})
        self.comment_vs = type("CommentVS", (), {})
        self.job_vs = type("JobVS", (), {})
        patches = [
            mock.patch.object(ext_permissions, "_engine_viewsets",
                              return_value=(self.issue_vs, self.comment_vs, self.job_vs)),
            mock.patch.object(ext_permissions.PolicyEnforcer, "is_metadata_request", return_value=False),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.enforcer = ext_permissions.IssueGateEnforcer()

    def _view(self, cls, action):
        view = cls()
        view.action = action
        return view

    def test_comment_destroy_is_guarded(self):
        comment = ext_permissions.models.Comment(id=2, message="[REOPENED]")
        req = SimpleNamespace(user=SimpleNamespace(id=ANNOTATOR), data={})
        with mock.patch.object(ext_permissions, "check_user_can_delete_comment",
                               side_effect=PermissionDenied("no")) as guard:
            with self.assertRaises(PermissionDenied):
                self.enforcer.has_object_permission(req, self._view(self.comment_vs, "destroy"), comment)
        guard.assert_called_once_with(req, comment)

    def test_issue_destroy_is_guarded(self):
        issue = ext_permissions.models.Issue(id=11, resolved=False)
        req = SimpleNamespace(user=SimpleNamespace(id=ANNOTATOR), data={})
        with mock.patch.object(ext_permissions, "check_user_can_change_issue_resolution",
                               side_effect=PermissionDenied("no")) as guard:
            with self.assertRaises(PermissionDenied):
                self.enforcer.has_object_permission(req, self._view(self.issue_vs, "destroy"), issue)
        guard.assert_called_once_with(req, issue)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_creator_can_destroy_fresh_cls_unk_pin_until_commented_while_l1_adjudicates(self):
        class _FakeIssue(SimpleNamespace):
            pass

        L1_USER = 77
        task = SimpleNamespace(owner_id=TASK_OWNER, assignee_id=L1_USER, project=None)
        ann_job = SimpleNamespace(id=7, assignee_id=ANNOTATOR, stage="annotation", segment=SimpleNamespace(task=task))
        val_job = SimpleNamespace(id=7, assignee_id=L1_USER, stage="validation", segment=SimpleNamespace(task=task))
        ann_req = SimpleNamespace(user=SimpleNamespace(id=ANNOTATOR), data={})
        l1_req = SimpleNamespace(user=SimpleNamespace(id=L1_USER), data={})

        def _mk_issue(iid: int, owner_id: int, job_obj: Any, messages: list[str]) -> _FakeIssue:
            cmts = [SimpleNamespace(id=idx + 1, message=m) for idx, m in enumerate(messages)]
            return _FakeIssue(
                id=iid,
                owner_id=owner_id,
                resolved=False,
                job=job_obj,
                comments=SimpleNamespace(
                    order_by=lambda *_: SimpleNamespace(first=lambda: cmts[0]),
                    all=lambda: list(cmts),
                    count=lambda: len(cmts),
                ),
            )

        fresh_ann_unk = _mk_issue(50, ANNOTATOR, ann_job, ["[CLS-UNK][major] unknown"])
        commented_ann_unk = _mk_issue(
            51, ANNOTATOR, ann_job, ["[CLS-UNK][major] unknown", "needs schema update"]
        )
        commented_l1_unk = _mk_issue(
            52, L1_USER, val_job, ["[CLS-UNK][major] unknown", "adjudicating in L1"]
        )

        with mock.patch.object(ext_permissions.models, "Issue", _FakeIssue), \
                _iam({**TAXONOMY, "CLS-UNK": TaxonomyCode(owner="escalation", severity="major")}):
            self.assertTrue(
                self.enforcer.has_object_permission(ann_req, self._view(self.issue_vs, "destroy"), fresh_ann_unk)
            )
            with self.assertRaises(PermissionDenied):
                self.enforcer.has_object_permission(ann_req, self._view(self.issue_vs, "destroy"), commented_ann_unk)
            # Merged L1 QC has can_adjudicate_escalation=True, so L1 QC can destroy/adjudicate even after comments
            self.assertTrue(
                self.enforcer.has_object_permission(l1_req, self._view(self.issue_vs, "destroy"), commented_l1_unk)
            )

    def test_comment_edit_is_guarded(self):
        comment = ext_permissions.models.Comment(id=2, message="[REOPENED]")
        req = SimpleNamespace(user=SimpleNamespace(id=ANNOTATOR), data={"message": "ok"})
        with mock.patch.object(ext_permissions, "check_user_can_edit_comment") as guard:
            self.enforcer.has_object_permission(req, self._view(self.comment_vs, "partial_update"), comment)
        guard.assert_called_once_with(req, comment, "ok")

    def test_reopening_issue_is_tagged_with_the_actor(self):
        issue = ext_permissions.models.Issue(id=10, resolved=True)
        user = SimpleNamespace(id=TASK_OWNER)
        req = SimpleNamespace(user=user, data={"resolved": False})
        with mock.patch.object(ext_permissions, "check_user_can_change_issue_resolution"):
            self.enforcer.has_object_permission(req, self._view(self.issue_vs, "partial_update"), issue)
        self.assertIs(getattr(issue, REOPEN_ACTOR_ATTR), user)

    def test_job_submission_and_acceptance_capture_only_on_post_save(self):
        from cvat_ext.snapshots import JOB_STAGE_ACTOR_ATTR

        job = ext_permissions.models.Job(id=7, stage="annotation", state="in progress")
        user = SimpleNamespace(id=ANNOTATOR, username="ann1")
        req = SimpleNamespace(user=user, data={"stage": "annotation", "state": "completed"})
        with mock.patch.object(ext_permissions, "check_user_can_submit_job") as guard, \
                mock.patch("cvat_ext.snapshots.capture_safely") as cap:
            self.enforcer.has_object_permission(req, self._view(self.job_vs, "partial_update"), job)
            guard.assert_called_once_with(req, job)
            cap.assert_not_called()
            self.assertIs(getattr(job, JOB_STAGE_ACTOR_ATTR), user)

            # Now simulate Job pre_save + post_save after validation succeeds
            job_instance = SimpleNamespace(
                pk=7,
                id=7,
                stage="annotation",
                state="completed",
                _state=SimpleNamespace(adding=False),
            )
            setattr(job_instance, JOB_STAGE_ACTOR_ATTR, user)
            with mock.patch("cvat.apps.engine.models.Job") as job_cls:
                job_cls.objects.filter.return_value.values_list.return_value.first.return_value = (
                    "annotation",
                    "in progress",
                )
                ext_apps._remember_job_stage_state(None, job_instance)
                ext_apps._capture_job_lifecycle_snapshot(None, job_instance)
            self.assertEqual(
                cap.mock_calls,
                [
                    mock.call(job_instance, "S1", trigger="submission", user=user),
                    mock.call(job_instance, "S1_LATEST", trigger="submission", user=user),
                ],
            )

    def test_post_action_middleware_rebinds_and_prevents_renderer_side_effects(self):
        from cvat_ext.middleware import IssueGatePostActionMiddleware, MIDDLEWARE_ACTIVE_ATTR
        from cvat_ext.renderers import _enrich_or_record

        req = SimpleNamespace(
            method="PUT",
            user=SimpleNamespace(id=ANNOTATOR),
            resolver_match=SimpleNamespace(
                func=SimpleNamespace(cls=self.job_vs, actions={"put": "annotations"}),
                kwargs={"pk": "19"},
            ),
        )
        resp = SimpleNamespace(status_code=200)
        mw = IssueGatePostActionMiddleware(lambda _r: resp)
        with mock.patch("cvat_ext.middleware._post_action_viewsets", return_value=(self.job_vs, self.issue_vs)), \
                mock.patch("cvat_ext.middleware.rebind_detached_3d_issues_for_job") as rebind_mw, \
                mock.patch("cvat_ext.renderers.rebind_detached_3d_issues_for_job") as rebind_ren, \
                mock.patch("cvat_ext.renderers._hooked_viewsets", return_value=(self.issue_vs, self.job_vs, self.comment_vs)):
            mw(req)
            rebind_mw.assert_called_once_with(19)
            self.assertTrue(getattr(req, MIDDLEWARE_ACTIVE_ATTR, False))
            view = self._view(self.job_vs, "annotations")
            view.kwargs = {"pk": "19"}
            _enrich_or_record({}, {"request": req, "view": view, "response": resp})
            rebind_ren.assert_not_called()

    def test_post_action_middleware_handles_consumed_stream_on_issue_create(self):
        from django.http.request import RawPostDataException

        from cvat_ext.middleware import IssueGatePostActionMiddleware

        class _StreamConsumingRequest:
            def __init__(self, payload: bytes, path: str = "/api/issues", consumed: bool = False):
                self.method = "POST"
                self.path = path
                self._payload = payload
                self._consumed = consumed
                self.body_reads = 0
                self.user = SimpleNamespace(id=TASK_OWNER, username="qc1")
                self.resolver_match = SimpleNamespace(
                    func=SimpleNamespace(cls=self_issue_vs, actions={"post": "create"}),
                    kwargs={},
                )

            @property
            def body(self) -> bytes:
                self.body_reads += 1
                if self._consumed:
                    raise RawPostDataException("You cannot access body after reading from request's data stream")
                return self._payload

        self_issue_vs = self.issue_vs
        events_vs = type("EventsVS", (), {})

        # Case 1: DRF consumes stream inside get_response; pre-caching on /api/issues preserves code & severity.
        req = _StreamConsumingRequest(b'{"message": "[GEO-HDG][major] bad box"}')
        resp = SimpleNamespace(
            status_code=201,
            data={"id": 91, "job": 61, "frame": 0, "position": [0.0, 0.0]},
        )

        def _drf_create(r):
            r._consumed = True
            return resp

        mw = IssueGatePostActionMiddleware(_drf_create)
        with mock.patch("cvat_ext.middleware._post_action_viewsets", return_value=(self.job_vs, events_vs, self.issue_vs)), \
                mock.patch("cvat_ext.middleware.append_qc_event") as append_mock:
            out = mw(req)
        self.assertIs(out, resp)
        self.assertEqual(req.body_reads, 1)
        append_mock.assert_called_once()
        self.assertEqual(append_mock.call_args.kwargs["code"], "GEO-HDG")
        self.assertEqual(append_mock.call_args.kwargs["severity"], "major")

        # Case 2: Stream already consumed before middleware -> never raises RawPostDataException, falls back to response comments.
        req_consumed = _StreamConsumingRequest(b"", path="/api/issues", consumed=True)
        resp_with_comment = SimpleNamespace(
            status_code=201,
            data={
                "id": 92,
                "job": 61,
                "frame": 1,
                "position": [0.0, 0.0],
                "comments": [{"message": "[GEO-TILT][minor] comment fallback"}],
            },
        )
        mw2 = IssueGatePostActionMiddleware(lambda _r: resp_with_comment)
        with mock.patch("cvat_ext.middleware._post_action_viewsets", return_value=(self.job_vs, events_vs, self.issue_vs)), \
                mock.patch("cvat_ext.middleware.append_qc_event") as append_mock2:
            out2 = mw2(req_consumed)
        self.assertIs(out2, resp_with_comment)
        append_mock2.assert_called_once()
        self.assertEqual(append_mock2.call_args.kwargs["code"], "GEO-TILT")
        self.assertEqual(append_mock2.call_args.kwargs["severity"], "minor")

        # Case 3: POST /api/events with stream consumed by view still records telemetry without raising.
        ev_req = _StreamConsumingRequest(b'{"events": [{"scope": "change:frame", "job_id": 61}]}', path="/api/events")
        ev_req.resolver_match = SimpleNamespace(
            func=SimpleNamespace(cls=events_vs, actions={"post": "create"}),
            kwargs={},
        )
        ev_resp = SimpleNamespace(status_code=201, data=None)

        def _drf_events(r):
            r._consumed = True
            return ev_resp

        mw_ev = IssueGatePostActionMiddleware(_drf_events)
        with override_settings(QC_SAMPLING_GATE_POLICY="warn"), \
                mock.patch("cvat_ext.middleware._post_action_viewsets", return_value=(self.job_vs, events_vs, self.issue_vs)), \
                mock.patch("cvat_ext.middleware.record_recent_qc_client_events") as rec_mock:
            out_ev = mw_ev(ev_req)
        self.assertIs(out_ev, ev_resp)
        rec_mock.assert_called_once_with(user_id=TASK_OWNER, events=[{"scope": "change:frame", "job_id": 61}])

        # Case 4: Non-JSON upload path must NOT pre-read request.body.
        upload_req = _StreamConsumingRequest(b"binary", path="/api/tasks/50/data", consumed=False)
        upload_req.resolver_match = SimpleNamespace(
            func=SimpleNamespace(cls=self.job_vs, actions={"post": "data"}),
            kwargs={},
        )
        mw3 = IssueGatePostActionMiddleware(lambda _r: SimpleNamespace(status_code=202))
        with mock.patch("cvat_ext.middleware._post_action_viewsets", return_value=(self.job_vs, events_vs, self.issue_vs)):
            mw3(upload_req)
        self.assertEqual(upload_req.body_reads, 0)


@override_settings(ISSUE_GATE_ENABLED=True)
class AuditDetailAndSelfCheckTest(SimpleTestCase):
    def test_resolved_marker_is_qc_only_and_immutable(self):
        issue = _issue(_c(1, HAND))
        with _iam():
            with self.assertRaises(PermissionDenied):
                issue_gate.check_user_can_post_comment(_req(ANNOTATOR), issue, "[RESOLVED] L: 5.10->4.50m")
            issue_gate.check_user_can_post_comment(_req(TASK_OWNER), issue, "[RESOLVED] L: 5.10->4.50m")

        resolved_comment = _c(2, "[RESOLVED] L: 5.10->4.50m", owner_id=TASK_OWNER)
        _issue(_c(1, HAND), resolved_comment, resolved=True)
        with _iam():
            with self.assertRaises(PermissionDenied):
                check_user_can_delete_comment(_req(TASK_OWNER), resolved_comment)
            with self.assertRaises(PermissionDenied):
                check_user_can_edit_comment(_req(TASK_OWNER), resolved_comment, "edited")

    def test_qc_transition_serializer_accepts_optional_audit_detail(self):
        ser = ext_views.IssueQcTransitionRequestSerializer(
            data={"transition": "resolve", "detail": "L: 5.10->4.50m (5 KF)"}
        )
        self.assertTrue(ser.is_valid(), ser.errors)
        self.assertEqual(ser.validated_data["detail"], "L: 5.10->4.50m (5 KF)")

    def test_defect_matrix_self_check_runs_read_only_rule_evaluation(self):
        view = ext_views.JobDefectMatrixView()
        fake_job = SimpleNamespace(id=42)
        req = SimpleNamespace(query_params={"self_check": "1", "coord_preset": "wlu_nuscenes"})
        fake_payload = {"job_id": 42, "qc_status": "PASS", "violations": [], "capabilities": {}}
        with mock.patch.object(ext_views, "_get_authorized_job", return_value=fake_job), \
                mock.patch.object(ext_views, "evaluate_job_qc_rules", return_value=fake_payload) as eval_mock, \
                mock.patch.object(ext_views, "sync_job_auto_defects") as sync_mock:
            resp = view.get(req, 42)
        eval_mock.assert_called_once_with(42, thresholds_override={"coord_preset": "wlu_nuscenes"})
        sync_mock.assert_not_called()
        self.assertEqual(resp.data["qc_status"], "PASS")

    def test_job_issue_clear_view_enforces_qc_role_and_deletes_job_issues(self):
        view = ext_views.JobIssueClearView()
        fake_job = SimpleNamespace(id=15)
        req = SimpleNamespace(user=SimpleNamespace(id=ANNOTATOR))

        with mock.patch.object(ext_views, "_get_authorized_job", return_value=fake_job), \
                mock.patch.object(ext_views, "user_is_job_qc", return_value=False):
            with self.assertRaises(PermissionDenied):
                view.post(req, 15)

        fake_qs = mock.MagicMock()
        fake_qs.count.return_value = 7
        with mock.patch.object(ext_views, "_get_authorized_job", return_value=fake_job), \
                mock.patch.object(ext_views, "user_is_job_qc", return_value=True), \
                mock.patch.object(ext_views.transaction, "atomic", return_value=mock.MagicMock()), \
                mock.patch.object(ext_views.models.Issue.objects, "filter", return_value=fake_qs) as flt:
            resp = view.delete(req, 15)
        flt.assert_called_once_with(job_id=15)
        fake_qs.delete.assert_called_once_with()
        self.assertEqual(resp.data, {"job_id": 15, "deleted": 7})

    def test_bulk_create_blocks_annotator_e2_wrong_class_and_allows_cls_unk(self):
        view = ext_views.JobBulkIssueCreateView()
        fake_job = SimpleNamespace(
            id=19,
            stage="annotation",
            assignee_id=ANNOTATOR,
            segment=SimpleNamespace(task=SimpleNamespace(id=5, dimension="3d")),
        )
        tax = {
            **TAXONOMY,
            "E2": TaxonomyCode(owner="annotator", severity="major", category="E2"),
            "CLS-UNK": TaxonomyCode(owner="escalation", severity="major", category="E2"),
        }
        req_e2 = SimpleNamespace(
            user=SimpleNamespace(id=ANNOTATOR, username="ann1"),
            data={"issues": [{"code": "E2", "frame": 0, "message": "Wrong class", "params": {"sub_code": "CLS-LABEL"}}]},
        )
        with mock.patch.object(ext_views, "_get_authorized_job", return_value=fake_job), \
                mock.patch.object(ext_views.transaction, "atomic", contextlib.nullcontext), \
                mock.patch.object(issue_gate, "resolve_user_qc_role", return_value="annotator"), \
                mock.patch.object(ext_views, "get_configured_taxonomy", return_value=tax):
            with self.assertRaises(PermissionDenied):
                view.post(req_e2, 19)

        req_unk_resolved = SimpleNamespace(
            user=SimpleNamespace(id=ANNOTATOR, username="ann1"),
            data={"issues": [{"code": "CLS-UNK", "frame": 0, "message": "Unknown", "qc_fixed": True}]},
        )
        with mock.patch.object(ext_views, "_get_authorized_job", return_value=fake_job), \
                mock.patch.object(ext_views.transaction, "atomic", contextlib.nullcontext), \
                mock.patch.object(issue_gate, "resolve_user_qc_role", return_value="annotator"), \
                mock.patch.object(ext_views, "get_configured_taxonomy", return_value=tax):
            with self.assertRaises(PermissionDenied):
                view.post(req_unk_resolved, 19)

        created_issue = SimpleNamespace(id=901)
        req_unk_ok = SimpleNamespace(
            user=SimpleNamespace(id=ANNOTATOR, username="ann1"),
            data={"issues": [{"code": "E2", "frame": 0, "message": "Unknown", "params": {"sub_code": "CLS-UNK"}}]},
        )
        with mock.patch.object(ext_views, "_get_authorized_job", return_value=fake_job), \
                mock.patch.object(ext_views.transaction, "atomic", contextlib.nullcontext), \
                mock.patch.object(issue_gate, "resolve_user_qc_role", return_value="annotator"), \
                mock.patch.object(ext_views, "get_configured_taxonomy", return_value=tax), \
                mock.patch.object(ext_views.models.Issue.objects, "create", return_value=created_issue), \
                mock.patch.object(ext_views.models.Comment.objects, "create"), \
                mock.patch.object(ext_views, "ensure_issue_category_meta"), \
                mock.patch.object(ext_views, "append_qc_event"):
            resp = view.post(req_unk_ok, 19)
        self.assertEqual(resp.data["created_count"], 1)
        self.assertEqual(resp.data["issue_ids"], [901])

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_unassigned_user_has_none_role_and_is_denied_403(self):
        fake_job = SimpleNamespace(
            id=19,
            stage="annotation",
            assignee_id=ANNOTATOR,
            segment=SimpleNamespace(task=SimpleNamespace(id=5, dimension="3d")),
        )
        outsider_req = SimpleNamespace(user=SimpleNamespace(id=999, is_superuser=False))
        with mock.patch(
            "cvat.apps.iam.permissions.get_iam_context",
            return_value={"group_name": "user", "org_role": "worker"},
        ):
            self.assertIsNone(issue_gate.resolve_user_qc_role(outsider_req, fake_job))
            with self.assertRaises(PermissionDenied):
                issue_gate.check_user_has_job_role(outsider_req, fake_job)


if __name__ == "__main__":
    unittest.main()
