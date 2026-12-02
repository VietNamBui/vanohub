# Copyright (C) CVAT.ai Corporation
#
# SPDX-License-Identifier: MIT

# pyright: reportMissingImports=false, reportOptionalSubscript=false

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

from django.test import override_settings  # type: ignore[import-unresolved]
from rest_framework.exceptions import PermissionDenied, ValidationError  # type: ignore[import-unresolved]

from cvat_ext import issue_gate
from cvat_ext.issue_gate import (
    BlockReason,
    IssueRoles,
    OpenIssue,
    ServiceUnavailableError,
    TaxonomyCode,
    can_change_issue_resolution,
    check_issue_type_unchanged,
    check_job_can_be_accepted,
    check_qc_sampling_gate,
    check_user_can_change_issue_resolution,
    check_user_can_create_issue,
    check_user_can_post_comment,
    check_user_can_submit_job,
    clear_taxonomy_cache,
    compute_qc_sampling_status,
    compute_random_sample_frames,
    find_blocking_issues,
    get_issue_resolution_status,
    is_issue_addressed,
    is_job_acceptance,
    is_job_submission,
    load_taxonomy,
    normalize_new_issue_message,
    summarize_issue_metadata,
    user_can_flag_issues,
    validate_3d_issue_track_rebind,
    wilson_score_interval,
)

TAXONOMY = {
    "GEO-HDG": TaxonomyCode(owner="annotator", severity="major", name="heading_flipped"),
    "GEO-YAW": TaxonomyCode(owner="annotator", severity="minor", name="yaw_error"),
    "GEO-FIT": TaxonomyCode(owner="annotator", severity="minor", name="loose_or_tight_fit"),
    "FMT-FRAME": TaxonomyCode(owner="pipeline", severity="critical"),
}


def _issue(message: str, issue_id: int = 1) -> OpenIssue:
    return OpenIssue(id=issue_id, frame=5, message=message)


class FindBlockingIssuesTest(unittest.TestCase):
    def _reasons(self, *messages: str) -> list[tuple[int, BlockReason]]:
        issues = [_issue(m, i) for i, m in enumerate(messages)]
        return [(b.issue.id, b.reason) for b in find_blocking_issues(issues, TAXONOMY)]

    def test_major_and_critical_issues_must_be_fixed(self):
        self.assertEqual(
            self._reasons("[GEO-HDG][major] heading flipped", "[GEO-HDG][critical] whole track"),
            [(0, BlockReason.FIX), (1, BlockReason.FIX)],
        )

    def test_minor_issues_block_until_fixed(self):
        self.assertEqual(self._reasons("[GEO-YAW][minor] slightly off"), [(0, BlockReason.FIX)])

    def test_pipeline_codes_are_held(self):
        self.assertEqual(self._reasons("[FMT-FRAME][critical] no points"), [(0, BlockReason.HOLD)])

    def test_pipeline_codes_are_held_even_when_minor(self):
        self.assertEqual(self._reasons("[FMT-FRAME][minor] check"), [(0, BlockReason.HOLD)])

    def test_untyped_issue_blocks(self):
        self.assertEqual(self._reasons("please check this box"), [(0, BlockReason.UNTYPED)])

    def test_unknown_code_blocks_instead_of_getting_a_default_severity(self):
        blocking = find_blocking_issues([_issue("[GEO-NEW][minor] new code")], TAXONOMY)
        self.assertEqual(
            [(b.reason, b.code) for b in blocking], [(BlockReason.UNKNOWN_CODE, "GEO-NEW")]
        )

    def test_prefix_must_be_at_the_start(self):
        self.assertEqual(self._reasons("note: [GEO-YAW][minor] off"), [(0, BlockReason.UNTYPED)])

    def test_surrounding_whitespace_is_ignored(self):
        self.assertEqual(self._reasons("  [GEO-YAW][minor] off"), [(0, BlockReason.FIX)])

    def test_a_severity_below_the_code_default_still_blocks(self):
        # GEO-HDG is major by default; an edited "minor" cannot let it through
        self.assertEqual(self._reasons("[GEO-HDG][minor] flipped"), [(0, BlockReason.FIX)])

    def test_without_a_taxonomy_every_open_issue_blocks(self):
        blocking = find_blocking_issues([_issue("[GEO-YAW][minor] off")], None)
        self.assertEqual([b.reason for b in blocking], [BlockReason.FIX])


class LoadTaxonomyTest(unittest.TestCase):
    def test_reads_default_severities_and_names(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            json.dump(
                {
                    "error_types": [
                        {
                            "code": "GEO-HDG",
                            "owner": "annotator",
                            "default_severity": "major",
                            "name": "heading_flipped",
                            "category": "GEO",
                        },
                    ]
                },
                f,
            )
            f.flush()
            code = load_taxonomy(f.name)["GEO-HDG"]

        self.assertEqual(
            (code.severity, code.name, code.category), ("major", "heading_flipped", "GEO")
        )

    def test_reads_codes_and_owners(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            json.dump(
                {
                    "error_types": [
                        {"code": "TRK-IDSW", "owner": "annotator", "default_severity": "major"},
                        {"code": "FMT-ROT", "owner": "pipeline", "default_severity": "critical"},
                    ]
                },
                f,
            )
            f.flush()
            taxonomy = load_taxonomy(f.name)

        self.assertEqual(taxonomy["TRK-IDSW"].owner, "annotator")
        self.assertEqual(taxonomy["FMT-ROT"].owner, "pipeline")


class IsJobAcceptanceTest(unittest.TestCase):
    def test_moving_to_acceptance(self):
        self.assertTrue(
            is_job_acceptance(
                old_stage="validation", old_state="in progress",
                new_stage="acceptance", new_state="new",
            )
        )

    def test_completing_validation(self):
        self.assertTrue(
            is_job_acceptance(
                old_stage="validation", old_state="in progress",
                new_stage="validation", new_state="completed",
            )
        )

    def test_completing_annotation_is_not_acceptance(self):
        self.assertFalse(
            is_job_acceptance(
                old_stage="annotation", old_state="in progress",
                new_stage="annotation", new_state="completed",
            )
        )

    def test_returning_to_annotation_is_not_acceptance(self):
        self.assertFalse(
            is_job_acceptance(
                old_stage="validation", old_state="in progress",
                new_stage="annotation", new_state="rejected",
            )
        )

    def test_unchanged_accepted_job_is_not_accepted_again(self):
        self.assertFalse(
            is_job_acceptance(
                old_stage="acceptance", old_state="completed",
                new_stage="acceptance", new_state="completed",
            )
        )


def _job(*issues: tuple[int, list[str]]) -> SimpleNamespace:
    db_issues = [
        SimpleNamespace(
            id=issue_id,
            frame=0,
            comments=SimpleNamespace(
                all=lambda messages=messages: [
                    SimpleNamespace(id=n, message=m) for n, m in enumerate(messages)
                ]
            ),
        )
        for issue_id, messages in issues
    ]
    queryset = mock.Mock()
    queryset.prefetch_related.return_value = db_issues
    return SimpleNamespace(issues=mock.Mock(filter=mock.Mock(return_value=queryset)))


class CheckJobCanBeAcceptedTest(unittest.TestCase):
    def setUp(self):
        clear_taxonomy_cache()

    @override_settings(ISSUE_GATE_ENABLED=False)
    def test_disabled_gate_never_blocks(self):
        check_job_can_be_accepted(_job((1, ["anything"])))

    @override_settings(ISSUE_GATE_ENABLED=True, ISSUE_GATE_TAXONOMY_PATH=None)
    def test_open_issue_blocks_with_its_id(self):
        with self.assertRaisesRegex(ValidationError, "#7 on frame 0"):
            check_job_can_be_accepted(_job((7, ["please fix"])))

    @override_settings(ISSUE_GATE_ENABLED=True, ISSUE_GATE_TAXONOMY_PATH=None)
    def test_job_without_open_issues_is_accepted(self):
        check_job_can_be_accepted(_job())

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_only_the_first_comment_types_the_issue(self):
        with mock.patch.object(issue_gate, "_load_configured_taxonomy", return_value=TAXONOMY):
            with override_settings(ISSUE_GATE_TAXONOMY_PATH="taxonomy.json"):
                # a later reply cannot change the code or severity of the issue
                with self.assertRaisesRegex(ValidationError, "GEO-YAW"):
                    check_job_can_be_accepted(
                        _job((1, ["[GEO-YAW][minor] off", "[GEO-HDG][major] actually flipped"]))
                    )

    @override_settings(ISSUE_GATE_ENABLED=True, ISSUE_GATE_TAXONOMY_PATH=None)
    def test_only_unresolved_issues_are_checked(self):
        job = _job()
        check_job_can_be_accepted(job)
        job.issues.filter.assert_called_once_with(resolved=False)


ANNOTATOR, REVIEWER, QC_AUTHOR, TASK_OWNER, OTHER = 1, 2, 3, 4, 5


def _roles(stage: str = "annotation", job_assignee: int = ANNOTATOR) -> IssueRoles:
    return IssueRoles(
        issue_owner_id=QC_AUTHOR,
        job_assignee_id=job_assignee,
        job_stage=stage,
        task_staff_ids=frozenset({TASK_OWNER}),
    )


def _may_resolve(user_id: int, roles: IssueRoles, privilege: str = "user", org_role: str | None = None) -> bool:
    return can_change_issue_resolution(
        user_id=user_id, privilege=privilege, org_role=org_role, roles=roles
    )


class CanChangeIssueResolutionTest(unittest.TestCase):
    def test_annotator_holding_the_job_cannot_resolve(self):
        self.assertFalse(_may_resolve(ANNOTATOR, _roles(stage="annotation")))

    def test_qc_who_wrote_the_issue_can_resolve(self):
        self.assertTrue(_may_resolve(QC_AUTHOR, _roles()))

    def test_task_staff_can_resolve(self):
        self.assertTrue(_may_resolve(TASK_OWNER, _roles()))

    def test_reviewer_holding_the_job_in_validation_l2_qc_or_acceptance_can_resolve(self):
        self.assertTrue(_may_resolve(REVIEWER, _roles(stage="validation", job_assignee=REVIEWER)))
        self.assertTrue(_may_resolve(REVIEWER, _roles(stage="l2_qc", job_assignee=REVIEWER)))
        self.assertTrue(_may_resolve(REVIEWER, _roles(stage="acceptance", job_assignee=REVIEWER)))

    def test_job_assignee_in_annotation_or_worker_in_acceptance_cannot_resolve(self):
        self.assertFalse(_may_resolve(REVIEWER, _roles(stage="annotation", job_assignee=REVIEWER)))
        self.assertFalse(
            _may_resolve(
                REVIEWER,
                _roles(stage="acceptance", job_assignee=REVIEWER),
                org_role="worker",
            )
        )
        self.assertFalse(_may_resolve(OTHER, _roles(), org_role=None))

    def test_organization_supervisors_maintainers_and_owners_can_resolve(self):
        self.assertTrue(_may_resolve(OTHER, _roles(), org_role="supervisor"))
        self.assertTrue(_may_resolve(OTHER, _roles(), org_role="maintainer"))
        self.assertTrue(_may_resolve(OTHER, _roles(), org_role="owner"))
        self.assertFalse(_may_resolve(OTHER, _roles(), org_role="worker"))

    def test_admins_can_resolve(self):
        self.assertTrue(_may_resolve(OTHER, _roles(), privilege="admin"))


def _db_issue(
    owner_id: int = QC_AUTHOR,
    job_assignee_id: int = ANNOTATOR,
    stage: str = "annotation",
    resolved: bool = False,
    first_message: str = "[GEO-HDG][major] flipped",
) -> SimpleNamespace:
    task = SimpleNamespace(owner_id=TASK_OWNER, assignee_id=None, project=None)
    job = SimpleNamespace(
        assignee_id=job_assignee_id, stage=stage, segment=SimpleNamespace(task=task)
    )
    comments = SimpleNamespace(
        order_by=mock.Mock(
            return_value=SimpleNamespace(
                first=lambda: SimpleNamespace(id=1, message=first_message)
            )
        ),
        all=lambda: [SimpleNamespace(id=1, message=first_message)],
    )
    return SimpleNamespace(owner_id=owner_id, job=job, resolved=resolved, comments=comments)


class CheckUserCanChangeIssueResolutionTest(unittest.TestCase):
    def _check(self, user_id: int, issue: SimpleNamespace) -> None:
        request = SimpleNamespace(user=SimpleNamespace(id=user_id))
        iam_context = {"group_name": "user", "org_role": None}
        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value=iam_context):
            check_user_can_change_issue_resolution(request, issue)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_annotator_is_refused(self):
        with self.assertRaisesRegex(PermissionDenied, "Only QC can resolve"):
            self._check(ANNOTATOR, _db_issue())

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_issue_author_is_allowed(self):
        self._check(QC_AUTHOR, _db_issue())

    @override_settings(ISSUE_GATE_ENABLED=False)
    def test_no_restriction_while_the_gate_is_off(self):
        self._check(ANNOTATOR, _db_issue())


class NormalizeNewIssueMessageTest(unittest.TestCase):
    def test_severity_comes_from_the_code(self):
        self.assertEqual(
            normalize_new_issue_message("[GEO-HDG] heading flipped", TAXONOMY),
            "[GEO-HDG][major] heading flipped",
        )

    def test_client_cannot_lower_severity(self):
        # severity is owned by the defect definition; a reporter-supplied tag is discarded
        self.assertEqual(
            normalize_new_issue_message("[GEO-HDG][minor] heading flipped", TAXONOMY),
            "[GEO-HDG][major] heading flipped",
        )

    def test_client_cannot_raise_severity(self):
        self.assertEqual(
            normalize_new_issue_message("[GEO-HDG][critical] whole track", TAXONOMY),
            "[GEO-HDG][major] whole track",
        )

    def test_sub_code_definition_wins_over_category(self):
        tax = dict(TAXONOMY)
        tax["E3"] = SimpleNamespace(severity="major", owner="annotator")
        self.assertEqual(
            normalize_new_issue_message("[E3][critical] yaw [PARAMS:sub_code=GEO-YAW]", tax),
            "[E3][minor] yaw [PARAMS:sub_code=GEO-YAW]",
        )

    def test_code_without_text(self):
        self.assertEqual(normalize_new_issue_message("[GEO-YAW]", TAXONOMY), "[GEO-YAW][minor]")

    def test_message_without_a_code_is_kept(self):
        self.assertEqual(normalize_new_issue_message("please check", TAXONOMY), "please check")

    def test_unknown_code_is_rejected(self):
        with self.assertRaisesRegex(ValidationError, "GEO-NEW"):
            normalize_new_issue_message("[GEO-NEW] something", TAXONOMY)


class CheckIssueTypeUnchangedTest(unittest.TestCase):
    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_text_can_be_edited(self):
        check_issue_type_unchanged(
            "[GEO-HDG][major] flipped", "[GEO-HDG][major] flipped at frame 30"
        )

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_code_and_severity_cannot_be_edited(self):
        for new in ("[GEO-YAW][minor] flipped", "[GEO-HDG][minor] flipped", "flipped"):
            with self.subTest(new=new), self.assertRaisesRegex(ValidationError, "cannot be edited"):
                check_issue_type_unchanged("[GEO-HDG][major] flipped", new)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_a_code_cannot_be_added_by_editing(self):
        with self.assertRaises(ValidationError):
            check_issue_type_unchanged("please check", "[GEO-YAW][minor] please check")

    @override_settings(ISSUE_GATE_ENABLED=False)
    def test_no_restriction_while_the_gate_is_off(self):
        check_issue_type_unchanged("[GEO-HDG][major] flipped", "flipped")


class CheckUserCanCreateIssueTest(unittest.TestCase):
    def _check(self, user_id: int, job: SimpleNamespace) -> None:
        request = SimpleNamespace(user=SimpleNamespace(id=user_id))
        iam_context = {"group_name": "user", "org_role": None}
        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value=iam_context):
            check_user_can_create_issue(request, job)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_annotator_cannot_open_issues(self):
        with self.assertRaisesRegex(PermissionDenied, "Annotators may only escalate unknown objects"):
            self._check(ANNOTATOR, _db_issue().job)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_task_staff_can_open_issues(self):
        self._check(TASK_OWNER, _db_issue().job)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_reviewer_in_validation_can_open_issues(self):
        self._check(REVIEWER, _db_issue(job_assignee_id=REVIEWER, stage="validation").job)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_being_an_earlier_issue_author_is_not_enough(self):
        # authorship only matters for one's own issues, not for opening new ones
        with self.assertRaises(PermissionDenied):
            self._check(QC_AUTHOR, _db_issue().job)

    @override_settings(ISSUE_GATE_ENABLED=False)
    def test_anyone_can_open_issues_while_the_gate_is_off(self):
        request = SimpleNamespace(user=SimpleNamespace(id=ANNOTATOR))
        self.assertTrue(user_can_flag_issues(request, _db_issue().job))


class CheckUserCanPostCommentTest(unittest.TestCase):
    def _check(self, user_id: int, message: str) -> None:
        request = SimpleNamespace(user=SimpleNamespace(id=user_id))
        iam_context = {"group_name": "user", "org_role": None}
        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value=iam_context):
            check_user_can_post_comment(request, _db_issue(), message)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_annotator_can_reply(self):
        self._check(ANNOTATOR, "fixed the heading")

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_annotator_cannot_mark_not_an_issue_or_reopen(self):
        for message in ("[NOT-AN-ISSUE] looks fine to me", "[REOPENED]"):
            with self.subTest(message=message), self.assertRaises(PermissionDenied):
                self._check(ANNOTATOR, message)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_qc_can_mark_not_an_issue(self):
        self._check(TASK_OWNER, "[NOT-AN-ISSUE] false alarm")


class IsJobSubmissionTest(unittest.TestCase):
    def test_completing_the_annotation_stage_is_a_submission(self):
        self.assertTrue(
            is_job_submission(
                old_stage="annotation", old_state="in progress",
                new_stage="annotation", new_state="completed",
            )
        )

    def test_other_changes_are_not(self):
        for old_stage, old_state, new_stage, new_state in [
            ("annotation", "completed", "annotation", "completed"),  # already completed
            ("annotation", "new", "annotation", "in progress"),
            ("validation", "in progress", "validation", "completed"),  # that is an acceptance
            ("annotation", "in progress", "validation", "new"),
        ]:
            with self.subTest(change=(old_stage, old_state, new_stage, new_state)):
                self.assertFalse(
                    is_job_submission(
                        old_stage=old_stage, old_state=old_state,
                        new_stage=new_stage, new_state=new_state,
                    )
                )


def _submittable_job(*issues: tuple[int, list[str]], **job_fields: Any) -> SimpleNamespace:
    job = _db_issue(**job_fields).job
    job.issues = _job(*issues).issues
    return job


class CheckUserCanSubmitJobTest(unittest.TestCase):
    def setUp(self):
        clear_taxonomy_cache()

    def _check(self, user_id: int, job: SimpleNamespace, taxonomy: dict[str, TaxonomyCode] = TAXONOMY) -> None:
        request = SimpleNamespace(user=SimpleNamespace(id=user_id))
        iam_context = {"group_name": "user", "org_role": None}
        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value=iam_context), \
                mock.patch.object(issue_gate, "_load_configured_taxonomy", return_value=taxonomy), \
                override_settings(ISSUE_GATE_TAXONOMY_PATH="taxonomy.json"):
            check_user_can_submit_job(request, job)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_annotator_cannot_return_a_job_with_an_open_major_issue(self):
        job = _submittable_job((7, ["[GEO-HDG][major] flipped"]))
        with self.assertRaisesRegex(
            ValidationError, "returned to the reviewer.*#7 on frame 0 \\(GEO-HDG\\).*Ask QC"
        ):
            self._check(ANNOTATOR, job)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_annotator_cannot_return_a_job_with_a_pipeline_issue(self):
        job = _submittable_job((7, ["[FMT-FRAME][critical] no points"]))
        with self.assertRaises(ValidationError):
            self._check(ANNOTATOR, job)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_untyped_open_issue_blocks_too(self):
        with self.assertRaises(ValidationError):
            self._check(ANNOTATOR, _submittable_job((7, ["please check"])))

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_minor_open_issues_block_submission(self):
        with self.assertRaises(ValidationError):
            self._check(ANNOTATOR, _submittable_job((7, ["[GEO-FIT][minor] loose"])))

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_a_job_without_open_issues_can_be_returned(self):
        self._check(ANNOTATOR, _submittable_job())

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_qc_is_not_restricted(self):
        self._check(TASK_OWNER, _submittable_job((7, ["[GEO-HDG][major] flipped"])))

    @override_settings(ISSUE_GATE_ENABLED=False)
    def test_no_restriction_while_the_gate_is_off(self):
        self._check(ANNOTATOR, _submittable_job((7, ["[GEO-HDG][major] flipped"])))

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_only_unresolved_issues_are_looked_at(self):
        job = _submittable_job()
        self._check(ANNOTATOR, job)
        job.issues.filter.assert_called_once_with(resolved=False)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_addressed_annotator_issue_allows_submission_but_still_blocks_acceptance(self):
        job = _submittable_job((7, ["[GEO-HDG][major] flipped", "[ADDRESSED]"]))
        self._check(ANNOTATOR, job)
        with mock.patch.object(issue_gate, "_load_configured_taxonomy", return_value=TAXONOMY), \
                override_settings(ISSUE_GATE_TAXONOMY_PATH="taxonomy.json"):
            with self.assertRaisesRegex(ValidationError, "#7 on frame 0 \\(GEO-HDG\\)"):
                check_job_can_be_accepted(job)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_reopened_after_addressed_blocks_submission_again(self):
        job = _submittable_job((7, ["[GEO-HDG][major] flipped", "[ADDRESSED]", "[REOPENED]"]))
        with self.assertRaises(ValidationError):
            self._check(ANNOTATOR, job)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_pipeline_hold_still_blocks_submission_even_if_marked_addressed(self):
        job = _submittable_job((7, ["[FMT-FRAME][critical] no points", "[ADDRESSED]"]))
        with self.assertRaises(ValidationError):
            self._check(ANNOTATOR, job)


class LifecycleAndSafeguardsTest(unittest.TestCase):
    def test_addressed_and_resolution_status_transitions(self):
        def _comments(*msgs: str) -> list[SimpleNamespace]:
            return [SimpleNamespace(id=i, message=m) for i, m in enumerate(msgs)]

        self.assertFalse(is_issue_addressed(_comments("[GEO-HDG][major] x")))
        self.assertTrue(is_issue_addressed(_comments("[GEO-HDG][major] x", "[ADDRESSED]")))
        self.assertFalse(
            is_issue_addressed(_comments("[GEO-HDG][major] x", "[ADDRESSED]", "[REOPENED]"))
        )
        self.assertEqual(
            get_issue_resolution_status(
                resolved=False, comments=_comments("[GEO-HDG][major] x", "[ADDRESSED]")
            ),
            "addressed",
        )
        self.assertEqual(
            get_issue_resolution_status(
                resolved=True, comments=_comments("[GEO-HDG][major] x", "[NOT-AN-ISSUE]")
            ),
            "not-an-issue",
        )

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_annotator_can_post_addressed_marker(self):
        request = SimpleNamespace(user=SimpleNamespace(id=ANNOTATOR))
        iam_context = {"group_name": "user", "org_role": "worker"}
        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value=iam_context):
            check_user_can_post_comment(request, _db_issue(), "[ADDRESSED] fixed yaw")

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_addressed_guard_rejects_unassigned_user_resolved_and_pipeline_issues(self):
        iam_context = {"group_name": "user", "org_role": "worker"}
        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value=iam_context):
            # Unassigned worker cannot post [ADDRESSED]
            unassigned_req = SimpleNamespace(user=SimpleNamespace(id=OTHER))
            with self.assertRaises(PermissionDenied):
                check_user_can_post_comment(unassigned_req, _db_issue(), "[ADDRESSED]")

            # Assigned annotator cannot post [ADDRESSED] on resolved issue
            annotator_req = SimpleNamespace(user=SimpleNamespace(id=ANNOTATOR))
            with self.assertRaises(ValidationError):
                check_user_can_post_comment(
                    annotator_req, _db_issue(resolved=True), "[ADDRESSED]"
                )

            # Assigned annotator cannot post [ADDRESSED] on FMT-* pipeline hold
            with mock.patch.object(issue_gate, "_load_configured_taxonomy", return_value=TAXONOMY), \
                    override_settings(ISSUE_GATE_TAXONOMY_PATH="taxonomy.json"):
                with self.assertRaises(ValidationError):
                    check_user_can_post_comment(
                        annotator_req,
                        _db_issue(first_message="[FMT-FRAME][critical] corrupted"),
                        "[ADDRESSED]",
                    )

    def test_summarize_issue_metadata_and_track_rebind_validation(self):
        issue = _db_issue(first_message="[GEO-HDG][major] flipped")
        issue.position = [1.0, 2.0, 3.0, 0.0, 0.0, 1.5, 4.0, 2.0, 1.8, 0.0, 42.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        with mock.patch.object(issue_gate, "_load_configured_taxonomy", return_value=TAXONOMY), \
                override_settings(ISSUE_GATE_TAXONOMY_PATH="taxonomy.json"):
            meta = summarize_issue_metadata(issue)
        self.assertEqual(meta["resolution_status"], "open")
        self.assertEqual(meta["defect_code"], "GEO-HDG")
        self.assertEqual(meta["severity"], "major")
        self.assertEqual(meta["bound_track_id"], 41)
        self.assertIsNone(meta["bound_shape_id"])

        job_3d = SimpleNamespace(
            id=None,
            segment=SimpleNamespace(task=SimpleNamespace(dimension="3d")),
        )
        # Rebinding slot 10 with identical slots 0..9 and 11..15 succeeds
        rebound = [1.0, 2.0, 3.0, 0.0, 0.0, 1.5, 4.0, 2.0, 1.8, 0.0, 99.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        self.assertEqual(validate_3d_issue_track_rebind(issue.position, rebound, job_3d), 98)
        # Tampering with slot 0 fails
        tampered = [9.0, 2.0, 3.0, 0.0, 0.0, 1.5, 4.0, 2.0, 1.8, 0.0, 99.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        with self.assertRaises(ValidationError):
            validate_3d_issue_track_rebind(issue.position, tampered, job_3d)

    @override_settings(
        ISSUE_GATE_ENABLED=True,
        QC_SAMPLING_GATE_POLICY="enforce",
        QC_SAMPLE_FRACTION=0.20,
        QC_MAX_DEFECTIVE_SAMPLE_RATE=0.10,
        QC_MIN_FRAME_DWELL_MS=1500,
    )
    @unittest.skip("AQL dwell timer sampling removed")
    def test_qc_sampling_gate_dwell_and_rework_cycle_reset(self):
        job = SimpleNamespace(
            id=14,
            stage="validation",
            assignee_id=REVIEWER,
            segment=SimpleNamespace(
                frame_count=10,
                task=SimpleNamespace(
                    id=13,
                    dimension="3d",
                    owner_id=TASK_OWNER,
                    assignee_id=None,
                    project=None,
                ),
            ),
            issues=SimpleNamespace(
                prefetch_related=mock.Mock(return_value=SimpleNamespace(all=lambda: []))
            ),
        )
        # Case 1: Only 1 frame dwelled >= 1500ms (frame 0 dwelled 2s, frame 1 dwelled 0.5s) -> fails (needs 2 of 10)
        ch_rows_insufficient = [
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_000_000.0, "payload": json.dumps({"to": 0})},
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_002_000.0, "payload": json.dumps({"to": 1})},
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_002_500.0, "payload": json.dumps({"to": 2})},
        ]
        with mock.patch.object(issue_gate, "_fetch_clickhouse_job_events", return_value=ch_rows_insufficient), \
                mock.patch("django.core.cache.cache.get", return_value=[]):
            status_insufficient = compute_qc_sampling_status(job, now_ms=1_002_600.0)
            self.assertEqual(status_insufficient["required_frames"], 2)
            self.assertEqual(status_insufficient["inspected_frames"], 1)
            self.assertFalse(status_insufficient["passed"])
            with mock.patch.object(issue_gate, "compute_qc_sampling_status", return_value=status_insufficient):
                with self.assertRaises(ValidationError) as ctx:
                    check_qc_sampling_gate(job)
                self.assertIn("qc_sampling", ctx.exception.detail)
                assert isinstance(ctx.exception.detail, dict)
                self.assertEqual(int(ctx.exception.detail["qc_sampling"]["inspected_frames"]), 1)

        # Case 2: Rework cycle reset via update:job to annotation invalidates earlier frame dwell
        # and enforce mode requires dwelling on all Round-2 target_sample_frames (not arbitrary non-targets)
        r2_targets = compute_random_sample_frames(
            14, range(10), required_frames=2, review_round=2, prior_inspected={0}
        )
        non_targets = [f for f in range(10) if f not in r2_targets and f != 0]
        ch_rows_non_target = [
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_000_000.0, "payload": json.dumps({"to": 0})},
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_003_000.0, "payload": json.dumps({"to": 1})},
            {"scope": "update:job", "user_id": REVIEWER, "ts_ms": 1_006_000.0, "payload": json.dumps({"stage": "annotation"})},
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_060_000.0, "payload": json.dumps({"to": non_targets[0]})},
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_062_000.0, "payload": json.dumps({"to": non_targets[1]})},
            {"scope": "save:job", "user_id": REVIEWER, "ts_ms": 1_064_000.0, "payload": "{}"},
        ]
        with mock.patch.object(issue_gate, "_fetch_clickhouse_job_events", return_value=ch_rows_non_target), \
                mock.patch("django.core.cache.cache.get", return_value=[]):
            status_non_target = compute_qc_sampling_status(job, now_ms=1_064_100.0)
            self.assertEqual(status_non_target["inspected_frames"], 2)
            self.assertEqual(status_non_target["inspected_sample_frames"], 0)
            self.assertFalse(status_non_target["passed"])

        ch_rows_rework = [
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_000_000.0, "payload": json.dumps({"to": 0})},
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_003_000.0, "payload": json.dumps({"to": 1})},
            {"scope": "update:job", "user_id": REVIEWER, "ts_ms": 1_006_000.0, "payload": json.dumps({"stage": "annotation"})},
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_060_000.0, "payload": json.dumps({"to": r2_targets[0]})},
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_062_000.0, "payload": json.dumps({"to": r2_targets[1]})},
            {"scope": "save:job", "user_id": REVIEWER, "ts_ms": 1_064_000.0, "payload": "{}"},
        ]
        with mock.patch.object(issue_gate, "_fetch_clickhouse_job_events", return_value=ch_rows_rework), \
                mock.patch("django.core.cache.cache.get", return_value=[]):
            status_rework = compute_qc_sampling_status(job, now_ms=1_064_100.0)
            self.assertEqual(status_rework["inspected_frame_numbers"], sorted(r2_targets))
            self.assertEqual(status_rework["inspected_sample_frames"], 2)
            self.assertTrue(status_rework["passed"])
            with mock.patch.object(issue_gate, "compute_qc_sampling_status", return_value=status_rework):
                check_qc_sampling_gate(job)

        # Case 3: ClickHouse unavailable in enforce mode raises 503 ServiceUnavailableError
        with mock.patch.object(
            issue_gate,
            "_fetch_clickhouse_job_events",
            side_effect=RuntimeError("ClickHouse down"),
        ):
            with self.assertRaises(ServiceUnavailableError):
                check_qc_sampling_gate(job)

    def test_worker_in_validation_does_not_gain_qc_rights(self):
        self.assertFalse(
            _may_resolve(
                ANNOTATOR,
                _roles(stage="validation", job_assignee=ANNOTATOR),
                org_role="worker",
            )
        )
        self.assertTrue(
            _may_resolve(
                REVIEWER,
                _roles(stage="validation", job_assignee=REVIEWER),
                org_role="supervisor",
            )
        )

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_ref_tag_is_preserved_and_immutable(self):
        normalized = normalize_new_issue_message(
            "[GEO-HDG][REF:alert_882] heading flipped", TAXONOMY
        )
        self.assertEqual(normalized, "[GEO-HDG][major][REF:alert_882] heading flipped")
        check_issue_type_unchanged(
            normalized, "[GEO-HDG][major][REF:alert_882] updated explanation"
        )
        for bad_edit in (
            "[GEO-HDG][major] heading flipped",
            "[GEO-HDG][major][REF:alert_999] heading flipped",
        ):
            with self.subTest(bad_edit=bad_edit), self.assertRaises(ValidationError):
                check_issue_type_unchanged(normalized, bad_edit)

    def test_untyped_warn_policy_skips_untyped_but_keeps_typed_blocks(self):
        issues = [_issue("legacy untyped note", 1), _issue("[GEO-HDG][major] flipped", 2)]
        blocking = find_blocking_issues(issues, TAXONOMY, untyped_policy="warn")
        self.assertEqual([(b.issue.id, b.reason) for b in blocking], [(2, BlockReason.FIX)])

    def test_wilson_score_interval_distinguishes_small_and_large_samples(self):
        lo_2, hi_2 = wilson_score_interval(2, 2)
        lo_20, hi_20 = wilson_score_interval(20, 20)
        self.assertAlmostEqual(lo_2, 0.342372, places=4)
        self.assertEqual(hi_2, 1.0)
        self.assertAlmostEqual(lo_20, 0.83887, places=4)
        self.assertEqual(hi_20, 1.0)
        self.assertEqual(wilson_score_interval(0, 0), (0.0, 0.0))

    @override_settings(
        ISSUE_GATE_ENABLED=True,
        QC_SAMPLING_GATE_POLICY="enforce",
        QC_SAMPLE_FRACTION=0.20,
        QC_MAX_DEFECTIVE_SAMPLE_RATE=0.05,
        QC_MIN_FRAME_DWELL_MS=1500,
    )
    @unittest.skip("AQL dwell timer sampling removed")
    def test_random_sampling_round_rotation_redaction_and_lot_rejection(self):
        all_frames = list(range(20))
        r1 = compute_random_sample_frames(42, all_frames, required_frames=4, review_round=1)
        r2 = compute_random_sample_frames(
            42, all_frames, required_frames=4, review_round=2, prior_inspected={0, 1}
        )
        self.assertEqual(len(r1), 4)
        self.assertEqual(len(r2), 4)
        # Round 2 draws a fresh random sample disjoint from Round 1 and prior inspected frames
        self.assertTrue(set(r1).isdisjoint(set(r2)))
        self.assertTrue({0, 1}.isdisjoint(set(r2)))

        db_issue = SimpleNamespace(
            id=501,
            frame=3,
            resolved=False,
            created_date=None,
            comments=SimpleNamespace(all=lambda: [SimpleNamespace(id=1, message="[GEO-HDG][major] flipped")]),
        )
        job = SimpleNamespace(
            id=42,
            stage="validation",
            assignee_id=ANNOTATOR,
            segment=SimpleNamespace(
                frame_count=20,
                start_frame=0,
                stop_frame=19,
                task=SimpleNamespace(
                    id=13,
                    dimension="3d",
                    owner_id=TASK_OWNER,
                    assignee_id=REVIEWER,
                    project=None,
                ),
            ),
            issues=SimpleNamespace(
                prefetch_related=mock.Mock(return_value=SimpleNamespace(all=lambda: [db_issue]))
            ),
        )
        ch_rows = [
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_000_000.0, "payload": json.dumps({"to": 0})},
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_002_000.0, "payload": json.dumps({"to": 5})},
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_004_000.0, "payload": json.dumps({"to": 9})},
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_006_000.0, "payload": json.dumps({"to": 14})},
            {"scope": "save:job", "user_id": REVIEWER, "ts_ms": 1_008_000.0, "payload": "{}"},
        ]

        annotator_req = SimpleNamespace(user=SimpleNamespace(id=ANNOTATOR, is_superuser=False, groups=SimpleNamespace(values_list=lambda *a, **k: [])))
        reviewer_req = SimpleNamespace(user=SimpleNamespace(id=REVIEWER, is_superuser=False, groups=SimpleNamespace(values_list=lambda *a, **k: [])))

        with mock.patch.object(issue_gate, "_is_qc", side_effect=lambda req, *a, **kw: req is reviewer_req):
            status_ann = compute_qc_sampling_status(
                job, request=annotator_req, now_ms=1_008_500.0, ch_events_override=ch_rows
            )
            status_qc = compute_qc_sampling_status(
                job, request=reviewer_req, now_ms=1_008_500.0, ch_events_override=ch_rows
            )

        # Annotator never sees target_sample_frames or inspected_frame_numbers
        self.assertEqual(status_ann["target_sample_frames"], [])
        self.assertEqual(status_ann["inspected_frame_numbers"], [])
        # Reviewer sees Round 1 random sample and lot_rejected (1/5 = 20% > 5% max)
        self.assertEqual(status_qc["review_round"], 1)
        self.assertEqual(status_qc["target_sample_frames"], r1)
        self.assertTrue(status_qc["lot_rejected"])
        self.assertFalse(status_qc["passed"])
        with mock.patch.object(issue_gate, "compute_qc_sampling_status", return_value=status_qc):
            with self.assertRaises(ValidationError) as ctx:
                check_qc_sampling_gate(job, request=reviewer_req)
            self.assertIn("AQL Lot Rejected", str(ctx.exception.detail))


class ClsUnkEscalationAndRbacTest(unittest.TestCase):
    def setUp(self):
        clear_taxonomy_cache()

    def test_taxonomy_file_and_simplified_codes_define_cls_unk_as_point_cloud_escalation(self):
        from pathlib import Path

        tax_path = (
            Path(__file__).resolve().parents[1] / "core_3d" / "configs" / "3d_error_taxonomy.json"
        )
        loaded = load_taxonomy(tax_path)
        self.assertIn("CLS-UNK", loaded)
        cls_unk = loaded["CLS-UNK"]
        self.assertEqual(cls_unk.owner, "escalation")
        self.assertEqual(cls_unk.severity, "major")
        self.assertEqual(cls_unk.short_code, "U")
        self.assertEqual(cls_unk.target_scope, "point_cloud")
        self.assertEqual(issue_gate.SIMPLIFIED_PRIMARY_CODES["CLS-UNK"].owner, "escalation")
        self.assertEqual(
            issue_gate.SIMPLIFIED_PRIMARY_CODES["CLS-UNK"].target_scope, "point_cloud"
        )
        ov = issue_gate._normalize_taxonomy_override_entry(
            "CLS-UNK", {"owner": "escalation", "severity": "major"}
        )
        self.assertEqual(ov.owner, "escalation")
        self.assertEqual(ov.target_scope, "point_cloud")

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_cls_unk_blocks_as_hold_and_rejects_annotator_addressed(self):
        tax = {
            **TAXONOMY,
            "CLS-UNK": TaxonomyCode(
                owner="escalation", severity="major", short_code="U", target_scope="point_cloud"
            ),
        }
        blocking = find_blocking_issues([_issue("[CLS-UNK][major] unknown crane", 9)], tax)
        self.assertEqual([(b.issue.id, b.reason, b.code) for b in blocking], [(9, BlockReason.HOLD, "CLS-UNK")])

        # Pipeline data errors (FMT-*) block submission as HOLD
        fmt_job = _submittable_job((9, ["[FMT-FRAME][critical] corrupted frame", "[ADDRESSED]"]))
        req_ann = SimpleNamespace(user=SimpleNamespace(id=ANNOTATOR))
        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value={"group_name": "user", "org_role": "worker"}), \
                mock.patch.object(issue_gate, "_load_configured_taxonomy", return_value=tax), \
                override_settings(ISSUE_GATE_TAXONOMY_PATH="taxonomy.json"):
            with self.assertRaises(ValidationError):
                check_user_can_submit_job(req_ann, fmt_job)

            # Clarification request (CLS-UNK) does NOT block annotator from submitting to QC
            unk_job = _submittable_job((9, ["[CLS-UNK][major] unknown crane"]))
            check_user_can_submit_job(req_ann, unk_job)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_four_role_mapping_l1_qc_merged_team_lead_and_l2_qc_stage(self):
        PROJ_OWNER, PROJ_ASSIGNEE, TSK_OWNER, TSK_ASSIGNEE, SUP_USER, L1_VAL, L2_USER, UNASSIGNED = (
            10, 11, 12, 13, 14, 15, 16, 99
        )
        project = SimpleNamespace(owner_id=PROJ_OWNER, assignee_id=PROJ_ASSIGNEE)
        task = SimpleNamespace(owner_id=TSK_OWNER, assignee_id=TSK_ASSIGNEE, project=project)

        def _make_job(stage: str = "annotation", assignee_id: int | None = ANNOTATOR) -> SimpleNamespace:
            j = _job()
            j.id = None
            j.stage = stage
            j.assignee_id = assignee_id
            j.segment = SimpleNamespace(task=task)
            return j

        def _role_for(
            uid: int,
            job_obj: SimpleNamespace,
            *,
            group: str = "user",
            org_role: str | None = None,
            issue_owner: int | None = None,
        ) -> str | None:
            req = SimpleNamespace(user=SimpleNamespace(id=uid, is_superuser=(group == "admin")))
            with mock.patch(
                "cvat.apps.iam.permissions.get_iam_context",
                return_value={"group_name": group, "org_role": org_role},
            ):
                return issue_gate.resolve_user_qc_role(req, job_obj, issue_owner_id=issue_owner)

        ann_job = _make_job("annotation", ANNOTATOR)
        val_job = _make_job("validation", L1_VAL)
        l2_job = _make_job("l2_qc", L2_USER)
        acc_job = _make_job("acceptance", L2_USER)

        self.assertEqual(_role_for(UNASSIGNED, ann_job, group="admin"), "dept_head")
        self.assertEqual(_role_for(UNASSIGNED, ann_job, org_role="owner"), "dept_head")
        self.assertEqual(_role_for(UNASSIGNED, ann_job, org_role="maintainer"), "dept_head")
        self.assertEqual(_role_for(PROJ_OWNER, ann_job, org_role="supervisor"), "dept_head")

        self.assertEqual(_role_for(PROJ_ASSIGNEE, ann_job), "l2_qc")
        self.assertEqual(_role_for(TSK_OWNER, ann_job), "l2_qc")
        self.assertEqual(_role_for(L2_USER, l2_job), "l2_qc")
        self.assertEqual(_role_for(L2_USER, acc_job), "l2_qc")

        # Organization supervisor maps to l1_qc unless assigned to l2_qc/acceptance stage
        self.assertEqual(_role_for(TSK_OWNER, ann_job, org_role="supervisor"), "l1_qc")
        self.assertEqual(_role_for(SUP_USER, val_job, org_role="supervisor"), "l1_qc")
        self.assertEqual(_role_for(L1_VAL, val_job, org_role="supervisor"), "l1_qc")
        self.assertEqual(_role_for(L2_USER, l2_job, org_role="supervisor"), "l2_qc")
        self.assertEqual(_role_for(L2_USER, acc_job, org_role="supervisor"), "l2_qc")

        self.assertEqual(_role_for(L1_VAL, val_job), "l1_qc")
        self.assertEqual(_role_for(TSK_ASSIGNEE, ann_job), "l1_qc")
        self.assertEqual(_role_for(UNASSIGNED, ann_job, issue_owner=UNASSIGNED), "l1_qc")
        self.assertEqual(_role_for(ANNOTATOR, ann_job, org_role="worker"), "annotator")
        self.assertIsNone(_role_for(UNASSIGNED, ann_job, org_role="worker"))

        # Merged L1 QC (including supervisor): flags/resolves regular issues, adjudicates CLS-UNK escalations,
        # approves intermediate steps, yet remains blocked on final_acceptance!
        ann_req = SimpleNamespace(user=SimpleNamespace(id=ANNOTATOR, is_superuser=False), data={})
        sup_req = SimpleNamespace(user=SimpleNamespace(id=SUP_USER, is_superuser=False), data={})
        l1_req = SimpleNamespace(user=SimpleNamespace(id=L1_VAL, is_superuser=False), data={})
        l2_req = SimpleNamespace(user=SimpleNamespace(id=L2_USER, is_superuser=False), data={})

        regular_issue = SimpleNamespace(
            owner_id=L1_VAL,
            job=val_job,
            resolved=False,
            comments=SimpleNamespace(
                order_by=lambda *_: SimpleNamespace(first=lambda: SimpleNamespace(id=1, message="[GEO-HDG][major] x")),
                all=lambda: [SimpleNamespace(id=1, message="[GEO-HDG][major] x")],
            ),
        )
        cls_unk_issue = SimpleNamespace(
            owner_id=L1_VAL,
            job=val_job,
            resolved=False,
            comments=SimpleNamespace(
                order_by=lambda *_: SimpleNamespace(first=lambda: SimpleNamespace(id=1, message="[CLS-UNK][major] crane")),
                all=lambda: [SimpleNamespace(id=1, message="[CLS-UNK][major] crane")],
            ),
        )

        with mock.patch(
            "cvat.apps.iam.permissions.get_iam_context",
            side_effect=lambda req, _obj: {
                "group_name": "user",
                "org_role": "supervisor" if req is sup_req else ("worker" if req is ann_req else None),
            },
        ):
            self.assertFalse(issue_gate.user_is_senior_qc(sup_req, val_job))
            self.assertFalse(issue_gate.user_is_senior_qc(l1_req, val_job))
            self.assertTrue(issue_gate.user_is_senior_qc(l2_req, l2_job))
            self.assertTrue(issue_gate.user_is_senior_qc(l2_req, acc_job))
            self.assertFalse(issue_gate.user_can_adjudicate_escalation(ann_req, ann_job))
            self.assertTrue(issue_gate.user_can_adjudicate_escalation(sup_req, val_job))
            self.assertTrue(issue_gate.user_can_adjudicate_escalation(l1_req, val_job))
            self.assertTrue(issue_gate.user_can_adjudicate_escalation(l2_req, l2_job))

            check_user_can_create_issue(sup_req, val_job)
            check_user_can_change_issue_resolution(sup_req, regular_issue)
            check_job_can_be_accepted(val_job, request=sup_req, final_acceptance=False)
            with self.assertRaises(PermissionDenied):
                check_job_can_be_accepted(val_job, request=sup_req, final_acceptance=True)

            # Annotator cannot resolve/dismiss CLS-UNK; L1 QC, Supervisor (l1_qc), & L2 QC CAN resolve/dismiss CLS-UNK
            cls_unk_on_ann = SimpleNamespace(**{**cls_unk_issue.__dict__, "job": ann_job})
            with self.assertRaises(PermissionDenied):
                check_user_can_change_issue_resolution(ann_req, cls_unk_on_ann)
            with self.assertRaises(PermissionDenied):
                check_user_can_post_comment(ann_req, cls_unk_on_ann, "[NOT-AN-ISSUE]")

            check_user_can_create_issue(l1_req, val_job)
            check_user_can_change_issue_resolution(l1_req, cls_unk_issue)
            check_user_can_post_comment(l1_req, cls_unk_issue, "[NOT-AN-ISSUE]")
            check_user_can_change_issue_resolution(sup_req, cls_unk_issue)
            check_user_can_post_comment(sup_req, cls_unk_issue, "[NOT-AN-ISSUE]")
            check_user_can_change_issue_resolution(l2_req, SimpleNamespace(**{**cls_unk_issue.__dict__, "job": l2_job}))

            # Sampling redaction for Team Lead (when sampling active) + clean short-circuit when policy='off'
            sample_job = SimpleNamespace(
                id=55,
                stage="validation",
                assignee_id=L1_VAL,
                segment=SimpleNamespace(
                    frame_count=10,
                    start_frame=0,
                    stop_frame=9,
                    task=SimpleNamespace(id=9, dimension="3d", owner_id=TSK_OWNER, assignee_id=None, project=project),
                ),
                issues=SimpleNamespace(
                    prefetch_related=mock.Mock(return_value=SimpleNamespace(all=lambda: [regular_issue]))
                ),
            )
            # Forced L1 QC sampling policy is "block" until 100% cuboids & frames checked;
            # when future Q1 configurability is enabled, QC_SAMPLING_GATE_POLICY='off' short-circuits cleanly
            l1_sampling = compute_qc_sampling_status(sample_job, request=l1_req)
            self.assertEqual(l1_sampling["policy"], "block")
            self.assertFalse(l1_sampling["passed"])
            self.assertFalse(l1_sampling["lot_rejected"])

            with override_settings(QC_L1_THRESHOLD_CONFIGURABLE=True, QC_SAMPLING_GATE_POLICY="off"), \
                    mock.patch.object(issue_gate, "_fetch_clickhouse_job_events") as mock_ch:
                off_sampling = compute_qc_sampling_status(sample_job, request=l1_req)
                mock_ch.assert_not_called()
                self.assertEqual(off_sampling["policy"], "off")
                self.assertEqual(off_sampling["required_frames"], 0)
                self.assertEqual(off_sampling["target_sample_frames"], [])
                self.assertFalse(off_sampling["lot_rejected"])
                self.assertTrue(off_sampling["passed"])
                check_qc_sampling_gate(sample_job, request=l1_req)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_disputed_issue_lifecycle_allows_l1_and_l2_adjudication_actions(self):
        L1_USER, L2_USER = 21, 22
        task = SimpleNamespace(owner_id=L2_USER, assignee_id=None, project=None)
        job = SimpleNamespace(id=30, stage="validation", assignee_id=L1_USER, segment=SimpleNamespace(task=task))

        def _make_disputed(*msgs: str) -> SimpleNamespace:
            cmts = [SimpleNamespace(id=i + 1, message=m) for i, m in enumerate(msgs)]
            return SimpleNamespace(
                owner_id=L1_USER,
                job=job,
                resolved=False,
                comments=SimpleNamespace(
                    order_by=lambda *_: SimpleNamespace(first=lambda: cmts[0]),
                    all=lambda: list(cmts),
                ),
            )

        disputed_issue = _make_disputed("[GEO-HDG][major] flipped", "[ADDRESSED] Dispute: sensor reflection")
        plain_addressed = _make_disputed("[GEO-HDG][major] flipped", "[ADDRESSED] Fixed full track")
        reopened_after_dispute = _make_disputed(
            "[GEO-HDG][major] flipped", "[ADDRESSED] [DISPUTE] tree", "[REOPENED]"
        )

        self.assertTrue(issue_gate.is_issue_disputed_comments(disputed_issue.comments.all()))
        self.assertFalse(issue_gate.is_issue_disputed_comments(plain_addressed.comments.all()))
        self.assertFalse(issue_gate.is_issue_disputed_comments(reopened_after_dispute.comments.all()))

        l1_req_reopen = SimpleNamespace(user=SimpleNamespace(id=L1_USER), data={"transition": "reject_fix"})
        l1_req_cancel = SimpleNamespace(user=SimpleNamespace(id=L1_USER), data={"transition": "not_an_issue"})
        l1_req_unclear = SimpleNamespace(user=SimpleNamespace(id=L1_USER), data={"transition": "unclear"})
        l2_req_reopen = SimpleNamespace(user=SimpleNamespace(id=L2_USER), data={"transition": "reject_fix"})
        admin_req = SimpleNamespace(user=SimpleNamespace(id=99, is_superuser=True), data={"transition": "reopen"})

        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value={"group_name": "user", "org_role": None}):
            # L1 MAY self-cancel [NOT-AN-ISSUE] or escalate [UNCLEAR]
            check_user_can_change_issue_resolution(l1_req_cancel, disputed_issue)
            check_user_can_post_comment(l1_req_cancel, disputed_issue, "[NOT-AN-ISSUE]")
            check_user_can_change_issue_resolution(l1_req_unclear, disputed_issue)
            check_user_can_post_comment(l1_req_unclear, disputed_issue, "[UNCLEAR]")

            # L1 MAY reopen a non-disputed [ADDRESSED] issue
            check_user_can_change_issue_resolution(l1_req_reopen, plain_addressed)
            check_user_can_post_comment(l1_req_reopen, plain_addressed, "[REOPENED]")

            # L1 MAY post [REOPENED] or reopen/reject_fix a disputed issue
            check_user_can_post_comment(l1_req_reopen, disputed_issue, "[REOPENED]")
            check_user_can_change_issue_resolution(l1_req_reopen, disputed_issue)

            # L2 and Dept Head (admin) retain full [REOPENED] authority on disputed issues
            check_user_can_change_issue_resolution(l2_req_reopen, disputed_issue)
            check_user_can_post_comment(l2_req_reopen, disputed_issue, "[REOPENED]")
            check_user_can_change_issue_resolution(admin_req, disputed_issue)
            check_user_can_post_comment(admin_req, disputed_issue, "[REOPENED]")


@unittest.skip("AQL dwell timer sampling removed")
class SamplingMultiSegmentMiniClipsAndParityTest(unittest.TestCase):
    @override_settings(
        ISSUE_GATE_ENABLED=True,
        QC_SAMPLING_GATE_POLICY="enforce",
        QC_SAMPLE_FRACTION=0.20,
        QC_MAX_DEFECTIVE_SAMPLE_RATE=0.05,
        QC_MIN_FRAME_DWELL_MS=1500,
    )
    def test_multi_segment_job2_frame_bounds_and_qc_fixed_round2_parity(self):
        # Job 2 starts at frame 100..109 (10 frames)
        r2_qc_fixed_issue = SimpleNamespace(
            id=701,
            frame=104,
            resolved=True,
            created_date=1_061_000.0,
            comments=SimpleNamespace(
                all=lambda: [
                    SimpleNamespace(id=1, message="[GEO-SIZE][major] slightly wide"),
                    SimpleNamespace(id=2, message="[QC-FIXED] adjusted width"),
                ]
            ),
        )
        job2 = SimpleNamespace(
            id=88,
            stage="validation",
            assignee_id=REVIEWER,
            segment=SimpleNamespace(
                frame_count=10,
                start_frame=100,
                stop_frame=109,
                task=SimpleNamespace(
                    id=13,
                    dimension="3d",
                    owner_id=TASK_OWNER,
                    assignee_id=None,
                    project=None,
                ),
            ),
            issues=SimpleNamespace(
                prefetch_related=mock.Mock(return_value=SimpleNamespace(all=lambda: [r2_qc_fixed_issue]))
            ),
        )
        # Round 1: load:job dwells on frame 100 (first frame of Job 2), then change:frame closes dwell,
        # then rework reset -> Round 2
        r2_targets = compute_random_sample_frames(
            88, range(100, 110), required_frames=2, review_round=2, prior_inspected={100}
        )
        self.assertTrue(all(100 <= f <= 109 for f in r2_targets))
        ch_events = [
            {"scope": "load:job", "user_id": REVIEWER, "ts_ms": 1_000_000.0, "payload": "{}"},
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_002_500.0, "payload": json.dumps({"to": 105})},
            {"scope": "update:job", "user_id": REVIEWER, "ts_ms": 1_003_500.0, "payload": json.dumps({"stage": "annotation"})},
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_060_000.0, "payload": json.dumps({"to": 5})},  # out-of-segment frame ignored
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_062_000.0, "payload": json.dumps({"to": r2_targets[0]})},
            {"scope": "change:frame", "user_id": REVIEWER, "ts_ms": 1_064_000.0, "payload": json.dumps({"to": r2_targets[1]})},
            {"scope": "save:job", "user_id": REVIEWER, "ts_ms": 1_066_000.0, "payload": "{}"},
        ]
        st = compute_qc_sampling_status(job2, now_ms=1_066_100.0, ch_events_override=ch_events)
        self.assertEqual(st["review_round"], 2)
        self.assertEqual(st["target_sample_frames"], r2_targets)
        self.assertNotIn(5, st["inspected_frame_numbers"])
        self.assertEqual(st["inspected_sample_frames"], 2)
        # [QC-FIXED] resolved issue on Round 2 does NOT trigger lot_rejected
        self.assertEqual(st["defective_sampled_frames"], 0)
        self.assertFalse(st["lot_rejected"])
        self.assertTrue(st["passed"])

    def test_completing_acceptance_stage_counts_as_job_acceptance(self):
        self.assertTrue(
            is_job_acceptance(
                old_stage="acceptance",
                old_state="new",
                new_stage="acceptance",
                new_state="completed",
            )
        )

    def test_contiguous_mini_clips_on_large_jobs_and_preserved_small_jobs(self):
        # 50-frame job, k=10 -> two contiguous 5-frame mini-clips
        large_frames = list(range(100, 150))
        r1 = compute_random_sample_frames(77, large_frames, required_frames=10, review_round=1)
        self.assertEqual(len(r1), 10)
        runs: list[list[int]] = []
        for f in r1:
            if runs and f == runs[-1][-1] + 1:
                runs[-1].append(f)
            else:
                runs.append([f])
        # Either 2 separate 5-frame clips or 1 merged 10-frame clip if adjacent
        self.assertTrue(all(len(run) >= 5 for run in runs))

        r2 = compute_random_sample_frames(
            77, large_frames, required_frames=10, review_round=2, prior_inspected=set(r1)
        )
        self.assertEqual(len(r2), 10)
        self.assertTrue(set(r1).isdisjoint(set(r2)))

        # Small 10-frame job (< 20 frames) keeps frame-level draw
        small_r1 = compute_random_sample_frames(14, list(range(10)), required_frames=2, review_round=1)
        self.assertEqual(len(small_r1), 2)

    def test_defect_analytics_multi_segment_step_and_cls_unk_exclusion(self):
        from cvat.apps.engine import models

        seg = SimpleNamespace(
            frame_count=10,
            start_frame=100,
            stop_frame=118,  # step = 2 -> 10 frames (100, 102, ..., 118)
            task=SimpleNamespace(data=SimpleNamespace(get_frame_step=lambda: 2)),
        )
        fake_job = SimpleNamespace(id=201, segment=seg)
        cls_unk_issue = SimpleNamespace(
            id=801,
            job_id=201,
            resolved=False,
            position=[1.0, 2.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
            comments=SimpleNamespace(all=lambda: [SimpleNamespace(id=1, message="[CLS-UNK][major] unknown crane")]),
        )
        issue_qs = mock.MagicMock()
        issue_qs.aggregate.return_value = {"total": 1, "latest": "t1"}
        issue_qs.prefetch_related.return_value = [cls_unk_issue]

        comment_qs = mock.MagicMock()
        comment_qs.aggregate.return_value = {"total": 1, "latest": "t1"}

        job_qs = mock.MagicMock()
        job_qs.select_related.return_value = [fake_job]

        track_qs = mock.MagicMock()
        track_qs.values_list.return_value = [55]

        shape_qs = mock.MagicMock()
        shape_qs.count.return_value = 0

        tracked_qs = mock.MagicMock()
        tracked_qs.values_list.return_value.order_by.return_value = [(55, 201, 100, False)]

        tax = {
            **TAXONOMY,
            "CLS-UNK": TaxonomyCode(owner="escalation", severity="major", category="CLS", short_code="U", target_scope="point_cloud"),
        }
        with mock.patch("django.core.cache.cache.get", return_value=None), \
                mock.patch("django.core.cache.cache.set"), \
                mock.patch.object(models.Issue.objects, "filter", return_value=issue_qs), \
                mock.patch.object(models.Comment.objects, "filter", return_value=comment_qs), \
                mock.patch.object(models.Job.objects, "filter", return_value=job_qs), \
                mock.patch.object(models.LabeledTrack.objects, "filter", return_value=track_qs), \
                mock.patch.object(models.LabeledShape.objects, "filter", return_value=shape_qs), \
                mock.patch.object(models.TrackedShape.objects, "filter", return_value=tracked_qs):
            res = issue_gate.compute_defect_analytics(job_ids=[201], scope={"job_id": 201}, taxonomy=tax)

        self.assertEqual(res["total_frames"], 10)
        self.assertEqual(res["total_cuboid_frames"], 10)
        self.assertEqual(res["rates"]["defective_cuboid_frames"], 0)
        self.assertEqual([row["code"] for row in res["by_code"]], ["CLS-UNK"])


class FiveRolePipelineRosterAndExportGatesTest(unittest.TestCase):
    def test_roster_keeps_supervisor_l1_qc_static_across_stage_handoffs(self):
        from pathlib import Path
        from cvat_ext.job_roster import clear_roster_cache, get_effective_job_roster, save_job_roster

        with tempfile.TemporaryDirectory() as tmp:
            roster_path = str(Path(tmp) / "qc_role_roster.json")
            with override_settings(ISSUE_GATE_ENABLED=True, QC_ROLE_ROSTER_FILE=roster_path):
                clear_roster_cache()
                # Legacy team_lead_id coerces to l1_qc_id when l1_qc_id is unset
                coerced = save_job_roster(76, {"team_lead_id": 101}, task_id=54, apply_to_task=False)
                self.assertEqual(coerced["l1_qc_id"], 101)
                self.assertNotIn("team_lead_id", coerced)

                save_job_roster(
                    77,
                    {
                        "l1_qc_id": 102,
                        "l2_qc_id": 103,
                        "dept_head_id": 104,
                    },
                    task_id=55,
                    apply_to_task=True,
                )
                save_job_roster(77, {"annotator_id": 100}, task_id=55, apply_to_task=False)

                # Roster slots remain static across annotation, validation, l2_qc, and acceptance stages
                for stg, cur_assignee in (
                    ("annotation", 100),
                    ("validation", 102),
                    ("l2_qc", 103),
                    ("acceptance", 104),
                ):
                    job_obj = SimpleNamespace(
                        id=77,
                        stage=stg,
                        state="in progress",
                        assignee_id=cur_assignee,
                        segment=SimpleNamespace(
                            task_id=55,
                            task=SimpleNamespace(id=55, owner_id=999, assignee_id=None, project=None),
                        ),
                    )
                    eff = get_effective_job_roster(job_obj)
                    self.assertEqual(eff["annotator_id"], 100)
                    self.assertEqual(eff["l1_qc_id"], 102)
                    self.assertEqual(eff["l2_qc_id"], 103)
                    self.assertEqual(eff["dept_head_id"], 104)
                    with mock.patch(
                        "cvat.apps.iam.permissions.get_iam_context",
                        return_value={"group_name": "user", "org_role": "supervisor"},
                    ):
                        self.assertEqual(
                            issue_gate.resolve_user_qc_role(
                                SimpleNamespace(user=SimpleNamespace(id=102, is_superuser=False)),
                                job_obj,
                            ),
                            "l1_qc",
                        )
                        self.assertEqual(
                            issue_gate.resolve_user_qc_role(
                                SimpleNamespace(user=SimpleNamespace(id=101, is_superuser=False)),
                                job_obj,
                            ),
                            "l1_qc",
                        )
                    with mock.patch(
                        "cvat.apps.iam.permissions.get_iam_context",
                        return_value={"group_name": "worker", "org_role": "worker"},
                    ):
                        self.assertEqual(
                            issue_gate.resolve_user_qc_role(
                                SimpleNamespace(user=SimpleNamespace(id=100, is_superuser=False)),
                                job_obj,
                            ),
                            "annotator",
                        )

    @override_settings(ISSUE_GATE_ENABLED=True, QC_SAMPLING_GATE_POLICY="off")
    def test_final_acceptance_and_annotation_mutation_and_export_gates(self):
        ann_req = SimpleNamespace(user=SimpleNamespace(id=100, is_superuser=False))
        tl_req = SimpleNamespace(user=SimpleNamespace(id=101, is_superuser=False))
        l1_req = SimpleNamespace(user=SimpleNamespace(id=102, is_superuser=False))
        l2_req = SimpleNamespace(user=SimpleNamespace(id=103, is_superuser=False))
        dh_req = SimpleNamespace(user=SimpleNamespace(id=104, is_superuser=True))

        def _mk_job(stage: str, state: str, assignee_id: int | None):
            return SimpleNamespace(
                id=77,
                type="annotation",
                stage=stage,
                state=state,
                assignee_id=assignee_id,
                segment=SimpleNamespace(
                    task_id=55,
                    task=SimpleNamespace(
                        id=55,
                        owner_id=103,
                        assignee_id=102,
                        project=SimpleNamespace(owner_id=104, assignee_id=103),
                    ),
                ),
                issues=SimpleNamespace(
                    filter=lambda **_: SimpleNamespace(prefetch_related=lambda *_: [])
                ),
            )

        val_job = _mk_job("validation", "in progress", 102)
        with mock.patch(
            "cvat.apps.iam.permissions.get_iam_context",
            side_effect=lambda req, _obj: {
                "group_name": "admin" if req.user.id == 104 else "user",
                "org_role": "supervisor" if req.user.id == 101 else None,
            },
        ):
            # L1 QC can pass L1 acceptance check, but is BLOCKED (403) on final_acceptance=True!
            check_job_can_be_accepted(val_job, request=l1_req, final_acceptance=False)
            with self.assertRaises(PermissionDenied):
                check_job_can_be_accepted(val_job, request=l1_req, final_acceptance=True)
            check_job_can_be_accepted(val_job, request=l2_req, final_acceptance=True)

            # Annotation mutation locks:
            ann_job = _mk_job("annotation", "in progress", 100)
            issue_gate.check_user_can_mutate_annotations(ann_req, ann_job)
            with self.assertRaises(PermissionDenied):
                issue_gate.check_user_can_mutate_annotations(tl_req, ann_job)
            # Annotator blocked once job moves to validation
            with self.assertRaises(PermissionDenied):
                issue_gate.check_user_can_mutate_annotations(
                    SimpleNamespace(user=SimpleNamespace(id=100, is_superuser=False)),
                    val_job,
                )
            # Review roles are strictly read-only for cuboid annotations
            done_job = _mk_job("acceptance", "completed", 103)
            with self.assertRaises(PermissionDenied):
                issue_gate.check_user_can_mutate_annotations(l2_req, done_job)
            with self.assertRaises(PermissionDenied):
                issue_gate.check_user_can_mutate_annotations(dh_req, done_job)

            # Dataset / backup export gates on Job & Task:
            # 1) L1 QC and Team Lead blocked with 403 even on finalized job
            with self.assertRaises(PermissionDenied):
                issue_gate.check_resource_can_be_exported(l1_req, done_job)
            with self.assertRaises(PermissionDenied):
                issue_gate.check_resource_can_be_exported(tl_req, done_job)
            # 2) L2 QC blocked with ValidationError (400) before final acceptance
            l1_accepted_job = _mk_job("acceptance", "new", 103)
            with self.assertRaises(ValidationError):
                issue_gate.check_resource_can_be_exported(l2_req, l1_accepted_job)
            # 3) L2 QC allowed on finalized job
            issue_gate.check_resource_can_be_exported(l2_req, done_job)

            # 4) Task export blocked if any production annotation job is not acceptance+completed
            gt_job = SimpleNamespace(
                id=78,
                type="ground_truth",
                stage="annotation",
                state="new",
                segment=SimpleNamespace(task_id=55),
            )
            task_unfinalized = SimpleNamespace(
                id=55,
                _export_kind="task",
                owner_id=103,
                project=SimpleNamespace(owner_id=104, assignee_id=103),
                _jobs=[l1_accepted_job, gt_job],
            )
            with self.assertRaises(ValidationError):
                issue_gate.check_resource_can_be_exported(l2_req, task_unfinalized)

            task_finalized = SimpleNamespace(
                id=55,
                _export_kind="task",
                owner_id=103,
                project=SimpleNamespace(owner_id=104, assignee_id=103),
                _jobs=[done_job, gt_job],
            )
            with self.assertRaises(PermissionDenied):
                issue_gate.check_resource_can_be_exported(tl_req, task_finalized)
            issue_gate.check_resource_can_be_exported(l2_req, task_finalized)


class FiveTierPipelineAndAnnotatorEscalationTest(unittest.TestCase):
    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_annotator_can_escalate_unknown_object_but_cannot_flag_missing_object(self):
        job = SimpleNamespace(id=88, stage="annotation", assignee_id=10, segment=SimpleNamespace(task=SimpleNamespace(dimension="3d")))
        ann_req = SimpleNamespace(user=SimpleNamespace(id=10, is_superuser=False))
        l1_req = SimpleNamespace(user=SimpleNamespace(id=20, is_superuser=False))
        dh_req = SimpleNamespace(user=SimpleNamespace(id=50, is_superuser=False))

        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value={"group_name": "user", "org_role": None}), \
             mock.patch.object(issue_gate, "resolve_user_qc_role", side_effect=lambda r, j: "annotator" if r is ann_req else ("l1_qc" if r is l1_req else "dept_head")):
            # Annotator CAN escalate unknown object
            issue_gate.check_user_can_create_issue(ann_req, job, message="[CLS-UNK][major] Unknown crane")
            # Annotator CANNOT flag missing object or other defect
            with self.assertRaises(PermissionDenied) as ctx:
                issue_gate.check_user_can_create_issue(ann_req, job, message="[EXI-MISS][major] Missing vehicle")
            self.assertIn("Annotators may only escalate unknown objects", str(ctx.exception))
            # L1 QC and Dept Head CAN flag missing object
            issue_gate.check_user_can_create_issue(l1_req, job, message="[EXI-MISS][major] Missing vehicle")
            issue_gate.check_user_can_create_issue(dh_req, job, message="[EXI-MISS][major] Missing vehicle")

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_issue_creation_is_gated_by_pipeline_step(self):
        from cvat_ext import job_roster

        req = SimpleNamespace(user=SimpleNamespace(id=1, is_superuser=False))
        job = SimpleNamespace(id=90, stage="annotation", assignee_id=10)
        cases = [
            # (role, step, allowed)
            ("l1_qc", "annotator", True),
            ("l1_qc", "l1_qc", True),
            ("l1_qc", "l2_qc", False),
            ("l1_qc", "dept_head", False),
            ("l2_qc", "l1_qc", True),
            ("l2_qc", "l2_qc", True),
            ("l2_qc", "dept_head", False),
            ("dept_head", "dept_head", True),
            ("dept_head", "completed", False),
            ("annotator", "annotator", True),
            ("annotator", "l1_qc", False),
            (None, "l1_qc", False),
        ]
        for role, step, allowed in cases:
            with self.subTest(role=role, step=step), \
                 mock.patch.object(issue_gate, "resolve_user_qc_role", return_value=role), \
                 mock.patch.object(job_roster, "get_job_pipeline_step", return_value=step):
                msg = "[CLS-UNK][major] Unknown crane"
                if allowed:
                    issue_gate.check_user_can_create_issue(req, job, message=msg)
                else:
                    with self.assertRaises(PermissionDenied):
                        issue_gate.check_user_can_create_issue(req, job, message=msg)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_qc_issue_mutations_are_gated_by_pipeline_step(self):
        from cvat_ext import job_roster

        req = SimpleNamespace(user=SimpleNamespace(id=1, is_superuser=False))
        job = SimpleNamespace(id=91, stage="l2_qc", assignee_id=10)
        cases = [
            ("l1_qc", "l1_qc", True),
            ("l1_qc", "l2_qc", False),   # L1 cannot resolve/reopen once the job is with L2
            ("l2_qc", "l2_qc", True),
            ("l2_qc", "dept_head", False),
            ("dept_head", "dept_head", True),
            ("dept_head", "completed", False),
            ("annotator", "l1_qc", True),  # not a QC role: left to role-specific checks
        ]
        for role, step, allowed in cases:
            with self.subTest(role=role, step=step), \
                 mock.patch.object(issue_gate, "resolve_user_qc_role", return_value=role), \
                 mock.patch.object(job_roster, "get_job_pipeline_step", return_value=step):
                if allowed:
                    issue_gate.check_qc_step_authority(req, job, "resolve issues")
                else:
                    with self.assertRaises(PermissionDenied):
                        issue_gate.check_qc_step_authority(req, job, "resolve issues")

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_capabilities_follow_pipeline_step(self):
        from cvat_ext import job_roster

        req = SimpleNamespace(user=SimpleNamespace(id=1, is_superuser=False))
        job = SimpleNamespace(id=92, stage="l2_qc", assignee_id=10)
        with mock.patch.object(job_roster, "get_job_pipeline_step", return_value="l2_qc"), \
             mock.patch.object(issue_gate, "user_can_mutate_annotations", return_value=False):
            l1 = issue_gate.get_user_qc_capabilities(req, job, role="l1_qc")
            l2 = issue_gate.get_user_qc_capabilities(req, job, role="l2_qc")
        self.assertFalse(l1["can_flag_defects"])
        self.assertFalse(l1["can_resolve"])
        self.assertTrue(l2["can_flag_defects"])
        self.assertTrue(l2["can_resolve"])
        self.assertEqual(l2["pipeline_step"], "l2_qc")

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_review_roles_active_step_annotation_mutation_permissions(self):
        job = SimpleNamespace(id=89, stage="annotation", assignee_id=10, segment=SimpleNamespace(task=SimpleNamespace(dimension="3d")))
        ann_req = SimpleNamespace(user=SimpleNamespace(id=10, is_superuser=False))
        l1_req = SimpleNamespace(user=SimpleNamespace(id=20, is_superuser=False))
        l2_req = SimpleNamespace(user=SimpleNamespace(id=40, is_superuser=False))
        dh_req = SimpleNamespace(user=SimpleNamespace(id=50, is_superuser=False))

        roles = {10: "annotator", 20: "l1_qc", 40: "l2_qc", 50: "dept_head"}
        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value={"group_name": "user", "org_role": None}), \
             mock.patch.object(issue_gate, "resolve_user_qc_role", side_effect=lambda r, j: roles[r.user.id]):
            # At annotator step: only annotator can mutate; review roles denied
            with mock.patch("cvat_ext.job_roster.get_job_pipeline_step", return_value="annotator"):
                issue_gate.check_user_can_mutate_annotations(ann_req, job)
                for req in (l1_req, l2_req, dh_req):
                    with self.assertRaises(PermissionDenied):
                        issue_gate.check_user_can_mutate_annotations(req, job)

            # At pre_qc / l1_qc step: L1 QC, L2 QC, Dept Head can mutate; annotator denied
            for step in ("pre_qc", "l1_qc"):
                with mock.patch("cvat_ext.job_roster.get_job_pipeline_step", return_value=step):
                    for req in (l1_req, l2_req, dh_req):
                        issue_gate.check_user_can_mutate_annotations(req, job)
                    with self.assertRaises(PermissionDenied):
                        issue_gate.check_user_can_mutate_annotations(ann_req, job)

            # At l2_qc step: L2 QC and Dept Head can mutate; annotator and L1 QC denied
            with mock.patch("cvat_ext.job_roster.get_job_pipeline_step", return_value="l2_qc"):
                for req in (l2_req, dh_req):
                    issue_gate.check_user_can_mutate_annotations(req, job)
                for req in (ann_req, l1_req):
                    with self.assertRaises(PermissionDenied):
                        issue_gate.check_user_can_mutate_annotations(req, job)

            # At dept_head step: Dept Head can mutate; others denied
            with mock.patch("cvat_ext.job_roster.get_job_pipeline_step", return_value="dept_head"):
                issue_gate.check_user_can_mutate_annotations(dh_req, job)
                for req in (ann_req, l1_req, l2_req):
                    with self.assertRaises(PermissionDenied):
                        issue_gate.check_user_can_mutate_annotations(req, job)

            # At completed step: strictly read-only for all roles
            with mock.patch("cvat_ext.job_roster.get_job_pipeline_step", return_value="completed"):
                for req in (ann_req, l1_req, l2_req, dh_req):
                    with self.assertRaises(PermissionDenied):
                        issue_gate.check_user_can_mutate_annotations(req, job)

    def test_five_tier_pipeline_advance_and_rejection_step_machine(self):
        from cvat_ext.views import JobQcStageTransitionView
        from cvat_ext.job_roster import clear_roster_cache, save_job_roster

        clear_roster_cache()
        job = SimpleNamespace(
            id=99,
            stage="annotation",
            state="in progress",
            status="annotation",
            assignee_id=10,
            segment=SimpleNamespace(task_id=11, task=SimpleNamespace(id=11, dimension="3d")),
            save=mock.Mock(),
            issues=SimpleNamespace(select_related=lambda *_: SimpleNamespace(prefetch_related=lambda *_: SimpleNamespace(all=lambda: []))),
        )
        roster_data = {
            "annotator_id": 10,
            "l1_qc_id": 20,
            "l2_qc_id": 40,
            "dept_head_id": 50,
        }
        with tempfile.TemporaryDirectory() as tmp:
            roster_path = Path(tmp) / "roster.json"
            with override_settings(QC_ROLE_ROSTER_FILE=str(roster_path), ISSUE_GATE_ENABLED=True):
                save_job_roster(99, roster_data)

                view = JobQcStageTransitionView()
                req_ann = SimpleNamespace(user=SimpleNamespace(id=10, username="ann_user"), data={"action": "advance"})
                req_l1 = SimpleNamespace(user=SimpleNamespace(id=20, username="l1_user"), data={"action": "advance"})
                req_l2 = SimpleNamespace(user=SimpleNamespace(id=40, username="l2_user"), data={"action": "advance"})
                req_dh = SimpleNamespace(user=SimpleNamespace(id=50, username="dh_user"), data={"action": "advance"})

                roles_by_uid = {10: "annotator", 20: "l1_qc", 40: "l2_qc", 50: "dept_head"}
                import contextlib
                with mock.patch("cvat_ext.views.transaction.atomic", contextlib.nullcontext), \
                     mock.patch("cvat_ext.views._get_authorized_job", return_value=job), \
                     mock.patch("cvat_ext.views.resolve_user_qc_role", side_effect=lambda r, j: roles_by_uid[r.user.id]), \
                     mock.patch("cvat_ext.views.check_user_can_submit_job"), \
                     mock.patch("cvat_ext.views.check_job_can_be_accepted"), \
                     mock.patch("cvat_ext.views.user_is_senior_qc", return_value=True):

                    # 1. Annotator -> L1 QC (stage="validation")
                    resp = view.post(req_ann, 99)
                    self.assertEqual(resp.data["pipeline_step"], "l1_qc")
                    self.assertEqual(resp.data["stage"], "validation")
                    self.assertEqual(job.assignee_id, 20)

                    # 2. L1 QC -> L2 QC (stage="l2_qc")
                    resp = view.post(req_l1, 99)
                    self.assertEqual(resp.data["pipeline_step"], "l2_qc")
                    self.assertEqual(resp.data["stage"], "l2_qc")
                    self.assertEqual(job.assignee_id, 40)

                    # 3. L2 QC -> Dept Head (stage="acceptance")
                    resp = view.post(req_l2, 99)
                    self.assertEqual(resp.data["pipeline_step"], "dept_head")
                    self.assertEqual(resp.data["stage"], "acceptance")
                    self.assertEqual(job.assignee_id, 50)

                    # 4. Dept Head Rejects back to L2 QC (-1 tier, stage="l2_qc")
                    req_reject_dh = SimpleNamespace(
                        user=SimpleNamespace(id=50, username="dh_user"),
                        data={"action": "reject", "reason": "L2 missed loose cuboid on F4"},
                    )
                    resp = view.post(req_reject_dh, 99)
                    self.assertEqual(resp.data["pipeline_step"], "l2_qc")
                    self.assertEqual(resp.data["stage"], "l2_qc")
                    self.assertEqual(job.assignee_id, 40)
                    note = resp.data["rejection_note"]
                    self.assertIsNotNone(note)
                    self.assertEqual(note["note"], "L2 missed loose cuboid on F4")
                    self.assertEqual(note["author"], "dh_user")
                    self.assertEqual(note["from_step"], "dept_head")

                    # 5. L2 QC Rejects back to L1 QC (-1 tier, stage="validation")
                    req_reject_l2 = SimpleNamespace(
                        user=SimpleNamespace(id=40, username="l2_user"),
                        data={"action": "reject", "reason": "Check track alignment"},
                    )
                    resp = view.post(req_reject_l2, 99)
                    self.assertEqual(resp.data["pipeline_step"], "l1_qc")
                    self.assertEqual(resp.data["stage"], "validation")
                    self.assertEqual(job.assignee_id, 20)

                    # 6. L1 QC Rejects back to Annotator (-1 tier, stage="annotation")
                    req_reject_l1 = SimpleNamespace(
                        user=SimpleNamespace(id=20, username="l1_user"),
                        data={"action": "reject", "reason": "Refit bounding box on car 3"},
                    )
                    resp = view.post(req_reject_l1, 99)
                    self.assertEqual(resp.data["pipeline_step"], "annotator")
                    self.assertEqual(resp.data["stage"], "annotation")
                    self.assertEqual(job.assignee_id, 10)
                    self.assertEqual(resp.data["rejection_note"]["note"], "Refit bounding box on car 3")

                    # Re-advance all the way to Dept Head -> Completed
                    view.post(req_ann, 99)
                    view.post(req_l1, 99)
                    view.post(req_l2, 99)
                    resp_done = view.post(req_dh, 99)
                    self.assertEqual(resp_done.data["pipeline_step"], "completed")
                    self.assertEqual(resp_done.data["stage"], "acceptance")
                    self.assertEqual(resp_done.data["state"], "completed")

    def test_orthogonal_work_state_and_start_work_transitions(self):
        from cvat_ext.views import JobQcStageTransitionView
        from cvat_ext.job_roster import (
            clear_roster_cache,
            get_job_pipeline_step,
            get_job_work_state,
            save_job_roster,
            set_job_pipeline_step,
        )

        clear_roster_cache()
        job = SimpleNamespace(
            id=199,
            stage="annotation",
            state="new",
            status="annotation",
            assignee_id=10,
            segment=SimpleNamespace(task_id=21, task=SimpleNamespace(id=21, dimension="3d")),
            save=mock.Mock(),
            issues=SimpleNamespace(
                select_related=lambda *_: SimpleNamespace(
                    prefetch_related=lambda *_: SimpleNamespace(all=lambda: [])
                )
            ),
        )
        roster_data = {
            "annotator_id": 10,
            "l1_qc_id": 20,
            "l2_qc_id": 40,
            "dept_head_id": 50,
        }
        roles_by_uid = {10: "annotator", 19: "annotator", 20: "l1_qc", 40: "l2_qc", 50: "dept_head"}
        with tempfile.TemporaryDirectory() as tmp:
            roster_path = Path(tmp) / "roster.json"
            with override_settings(QC_ROLE_ROSTER_FILE=str(roster_path), ISSUE_GATE_ENABLED=True):
                save_job_roster(199, roster_data)
                set_job_pipeline_step(199, "pre_qc", work_state="new")

                view = JobQcStageTransitionView()
                import contextlib
                with mock.patch("cvat_ext.views.transaction.atomic", contextlib.nullcontext), \
                     mock.patch("cvat_ext.views._get_authorized_job", return_value=job), \
                     mock.patch("cvat_ext.views.resolve_user_qc_role", side_effect=lambda r, j: roles_by_uid[r.user.id]), \
                     mock.patch("cvat_ext.views.check_user_can_submit_job"), \
                     mock.patch("cvat_ext.views.check_job_can_be_accepted"), \
                     mock.patch("cvat_ext.views.user_is_senior_qc", return_value=True):

                    # Pre-QC -> Annotator starts with work_state='new'
                    resp = view.post(SimpleNamespace(user=SimpleNamespace(id=20, username="l1"), data={"action": "advance"}), 199)
                    self.assertEqual(resp.data["pipeline_step"], "annotator")
                    self.assertEqual(resp.data["work_state"], "new")

                    # Non-assignee annotator cannot start_work at annotator step
                    with self.assertRaises(PermissionDenied):
                        view.post(SimpleNamespace(user=SimpleNamespace(id=19, username="other_ann"), data={"action": "start_work"}), 199)

                    # Assigned Annotator starts work -> work_state='in progress', step stays 'annotator'
                    resp = view.post(SimpleNamespace(user=SimpleNamespace(id=10, username="ann"), data={"action": "start_work"}), 199)
                    self.assertEqual(resp.data["pipeline_step"], "annotator")
                    self.assertEqual(resp.data["work_state"], "in progress")
                    self.assertEqual(get_job_work_state(job), "in progress")

                    # QC can never "submit on behalf" of the annotator (that bypassed the
                    # open-defect gate); it must recall the job explicitly instead.
                    for qc_uid in (20, 40):
                        with self.assertRaises(PermissionDenied):
                            view.post(SimpleNamespace(user=SimpleNamespace(id=qc_uid, username="qc"), data={"action": "advance"}), 199)
                        with self.assertRaises(PermissionDenied):
                            view.post(SimpleNamespace(user=SimpleNamespace(id=qc_uid, username="qc"), data={"action": "submit_for_review"}), 199)
                    self.assertEqual(get_job_pipeline_step(job), "annotator")

                    # Advance Annotator -> L1 QC resets work_state='new'
                    resp = view.post(SimpleNamespace(user=SimpleNamespace(id=10, username="ann"), data={"action": "advance"}), 199)
                    self.assertEqual(resp.data["pipeline_step"], "l1_qc")
                    self.assertEqual(resp.data["stage"], "validation")
                    self.assertEqual(resp.data["work_state"], "new")

                    # Advance L1 QC -> L2 QC transitions to stage='l2_qc' and sets work_state='new'
                    resp = view.post(SimpleNamespace(user=SimpleNamespace(id=20, username="l1"), data={"action": "advance"}), 199)
                    self.assertEqual(resp.data["pipeline_step"], "l2_qc")
                    self.assertEqual(resp.data["stage"], "l2_qc")
                    self.assertEqual(resp.data["work_state"], "new")

                    # L1 QC cannot start_work once job is at l2_qc step
                    with self.assertRaises(PermissionDenied):
                        view.post(SimpleNamespace(user=SimpleNamespace(id=20, username="l1"), data={"action": "start_work"}), 199)

                    # L2 QC starts work -> work_state='in progress', step stays 'l2_qc'
                    resp = view.post(SimpleNamespace(user=SimpleNamespace(id=40, username="l2"), data={"action": "start_work"}), 199)
                    self.assertEqual(get_job_pipeline_step(job), "l2_qc")
                    self.assertEqual(resp.data["stage"], "l2_qc")
                    self.assertEqual(resp.data["work_state"], "in progress")

                    # Reject L2 QC -> L1 QC sets stage='validation' and work_state='rejected'
                    resp = view.post(
                        SimpleNamespace(user=SimpleNamespace(id=40, username="l2"), data={"action": "reject", "reason": "Recheck F2"}),
                        199,
                    )
                    self.assertEqual(resp.data["pipeline_step"], "l1_qc")
                    self.assertEqual(resp.data["stage"], "validation")
                    self.assertEqual(resp.data["work_state"], "rejected")
                    self.assertEqual(get_job_work_state(job), "rejected")

    def test_direct_3d_job_stage_patch_locked_while_work_state_allowed(self):
        from cvat.apps.engine import models as engine_models
        from cvat.apps.engine.views import JobViewSet
        from cvat_ext.permissions import IssueGateEnforcer

        enforcer = IssueGateEnforcer()
        task_3d = engine_models.Task(dimension="3d")
        seg_3d = engine_models.Segment()
        seg_3d._state.fields_cache["task"] = task_3d
        job_3d = engine_models.Job(id=201, stage="annotation", state="new", assignee_id=10)
        job_3d._state.fields_cache["segment"] = seg_3d

        view = JobViewSet()
        view.action = "partial_update"

        with override_settings(ISSUE_GATE_ENABLED=True):
            # Unassigned user (no role -> None) is blocked with 403 PermissionDenied
            req_unassigned = SimpleNamespace(
                method="PATCH", data={"state": "in progress"}, user=SimpleNamespace(id=999, is_superuser=False)
            )
            with self.assertRaises(PermissionDenied):
                enforcer.has_object_permission(req_unassigned, view, job_3d)

            # Assigned annotator updating state from 'new' to 'in progress' at same stage is allowed
            req_state_only = SimpleNamespace(
                method="PATCH", data={"state": "in progress"}, user=SimpleNamespace(id=10, is_superuser=False)
            )
            self.assertTrue(enforcer.has_object_permission(req_state_only, view, job_3d))

            # Direct stage jump on 3D job is blocked with ValidationError
            req_stage_jump = SimpleNamespace(
                method="PATCH", data={"stage": "acceptance"}, user=SimpleNamespace(id=10, is_superuser=False)
            )
            with self.assertRaises(ValidationError) as ctx:
                enforcer.has_object_permission(req_stage_jump, view, job_3d)
            self.assertIn("Direct stage transitions or job completion on 3D QC jobs are disabled", str(ctx.exception))

            # Direct state='completed' on 3D job is blocked with ValidationError
            req_direct_complete = SimpleNamespace(
                method="PATCH", data={"state": "completed"}, user=SimpleNamespace(id=10, is_superuser=False)
            )
            with self.assertRaises(ValidationError):
                enforcer.has_object_permission(req_direct_complete, view, job_3d)

    def test_prelabel_fp_dismissal_annotator_gate_and_qc_reopen_promotion(self):
        from cvat_ext.defect_matrix import plan_auto_issue_sync
        from cvat_ext.issue_category import (
            clear_issue_category_cache,
            ensure_issue_category_meta,
            get_issue_category_info,
            mark_issue_dismissed_fp,
            revoke_issue_dismissed_fp_and_promote,
        )
        from cvat_ext.job_roster import clear_roster_cache, set_job_pipeline_step

        clear_issue_category_cache()
        clear_roster_cache()

        with tempfile.TemporaryDirectory() as tmp:
            roster_path = Path(tmp) / "roster.json"
            with override_settings(QC_ROLE_ROSTER_FILE=str(roster_path), ISSUE_GATE_ENABLED=True):
                set_job_pipeline_step(301, "annotator", work_state="in progress")
                job = SimpleNamespace(
                    id=301,
                    stage="annotation",
                    state="in progress",
                    assignee_id=10,
                    segment=SimpleNamespace(
                        task=SimpleNamespace(
                            id=31,
                            dimension="3d",
                            owner_id=99,
                            assignee_id=None,
                            project=None,
                            organization_id=None,
                        )
                    ),
                )
                ann_user = SimpleNamespace(id=10, username="ann_1", is_superuser=False)
                ann_req = SimpleNamespace(user=ann_user)

                prelabel_comment = SimpleNamespace(
                    id=1,
                    message="[EXI-EXTRA][major][REF:preqc:0:track_4:ghost] Ghost box on rain spray",
                    owner=SimpleNamespace(username="system"),
                )
                prelabel_issue = SimpleNamespace(
                    id=501,
                    job=job,
                    owner_id=99,
                    resolved=False,
                    position=[0.0] * 16,
                    comments=[prelabel_comment],
                )
                ensure_issue_category_meta(prelabel_issue)

                human_comment = SimpleNamespace(
                    id=2,
                    message="[GEO-SIZE][major] Cuboid undersized on rear bumper",
                    owner=SimpleNamespace(username="l1_qc"),
                )
                human_issue = SimpleNamespace(
                    id=502,
                    job=job,
                    owner_id=20,
                    resolved=False,
                    position=[0.0] * 16,
                    comments=[human_comment],
                )
                ensure_issue_category_meta(human_issue)

                hold_issue = SimpleNamespace(
                    id=503,
                    job=job,
                    owner_id=99,
                    resolved=False,
                    position=[0.0] * 16,
                    comments=[SimpleNamespace(id=3, message="[FMT-ROT][critical][REF:preqc:0:job:rot] Bad rotation")],
                )
                ensure_issue_category_meta(hold_issue)

                with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value={"group_name": "worker", "org_role": None}):
                    # Annotator CAN dismiss prelabel issue as FP
                    issue_gate.check_user_can_dismiss_prelabel_fp(ann_req, prelabel_issue)

                    # Annotator CANNOT dismiss human_qc issue as FP
                    with self.assertRaises(PermissionDenied):
                        issue_gate.check_user_can_dismiss_prelabel_fp(ann_req, human_issue)

                    # Annotator CANNOT dismiss pipeline FMT-* hold issue as FP
                    with self.assertRaises(PermissionDenied):
                        issue_gate.check_user_can_dismiss_prelabel_fp(ann_req, hold_issue)

                # Apply FP dismissal on prelabel_issue
                prelabel_issue.comments.append(
                    SimpleNamespace(id=4, message="[PRELABEL-FP] Rain spray reflection", owner=ann_user)
                )
                prelabel_issue.resolved = True
                fp_meta = mark_issue_dismissed_fp(prelabel_issue, user=ann_user, reason="Rain spray reflection")
                self.assertTrue(fp_meta["is_dismissed_fp"])
                self.assertEqual(fp_meta["dismissed_by"], "ann_1")
                self.assertEqual(fp_meta["dismiss_reason"], "Rain spray reflection")
                self.assertEqual(
                    issue_gate.get_issue_resolution_status(resolved=True, comments=prelabel_issue.comments),
                    "prelabel-fp",
                )

                # Auto-sync must not recreate a dismissed prelabel-fp issue
                plan = plan_auto_issue_sync(
                    [{"ref_key": "preqc:0:track_4:ghost", "code": "EXI-EXTRA", "severity": "major", "frame": 0}],
                    [(prelabel_issue, "preqc:0:track_4:ghost", "prelabel-fp", "major", "EXI-EXTRA", (0, 0))],
                    ["ghost"],
                    is_qc=True,
                )
                self.assertEqual(len(plan["create"]), 0)
                self.assertEqual(len(plan["reopen"]), 0)

                # Dismissed prelabel FP does NOT block annotator job submission
                prelabel_issue.frame = 0
                job.issues = SimpleNamespace(
                    filter=lambda **kw: SimpleNamespace(
                        prefetch_related=lambda *_: [
                            i for i in [prelabel_issue] if i.resolved == kw.get("resolved", False)
                        ]
                    )
                )
                with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value={"group_name": "worker", "org_role": None}):
                    issue_gate.check_user_can_submit_job(ann_req, job)

                # QC audits and reopens the dismissed prelabel issue -> promoted to human_qc, preserving audit trail
                prelabel_issue.resolved = False
                prelabel_issue.comments.append(SimpleNamespace(id=5, message="[REOPENED] Real vehicle", owner=SimpleNamespace(username="l1_qc")))
                promoted = revoke_issue_dismissed_fp_and_promote(prelabel_issue)
                self.assertIsNotNone(promoted)
                self.assertFalse(promoted["is_dismissed_fp"])
                self.assertEqual(promoted["category"], "human_qc")
                self.assertEqual(promoted["dismissed_by"], "ann_1")
                self.assertEqual(promoted["dismiss_reason"], "Rain spray reflection")

                # Reopened promoted issue NOW blocks annotator submission until fixed/disputed, and CANNOT be dismissed as FP again
                with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value={"group_name": "worker", "org_role": None}):
                    with self.assertRaises(ValidationError):
                        issue_gate.check_user_can_submit_job(ann_req, job)
                    with self.assertRaises(PermissionDenied):
                        issue_gate.check_user_can_dismiss_prelabel_fp(ann_req, prelabel_issue)


class FiveTierRbacReworkAndReturnToAnnotatorTest(unittest.TestCase):
    def setUp(self):
        clear_taxonomy_cache()

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_e2_create_permission_bypass_closed_while_cls_unk_preserved(self):
        job = SimpleNamespace(
            id=401,
            stage="annotation",
            assignee_id=10,
            segment=SimpleNamespace(task=SimpleNamespace(dimension="3d")),
        )
        ann_req = SimpleNamespace(user=SimpleNamespace(id=10, is_superuser=False))
        l1_req = SimpleNamespace(user=SimpleNamespace(id=20, is_superuser=False))
        l2_req = SimpleNamespace(user=SimpleNamespace(id=40, is_superuser=False))
        dh_req = SimpleNamespace(user=SimpleNamespace(id=50, is_superuser=False))
        unassigned_req = SimpleNamespace(user=SimpleNamespace(id=60, is_superuser=False))

        roles_by_uid: dict[int, str | None] = {
            10: "annotator",
            20: "l1_qc",
            40: "l2_qc",
            50: "dept_head",
            60: None,
        }
        with mock.patch.object(
            issue_gate, "resolve_user_qc_role", side_effect=lambda r, _j: roles_by_uid[r.user.id]
        ):
            # Annotator blocked from all [E2] Wrong Class variants
            for blocked_msg in (
                "[E2]",
                "[E2] Wrong class",
                "[E2][major] Wrong class",
                "[E2][major] Wrong class [PARAMS:sub_code=CLS-LABEL]",
                "[E2][major] Wrong class mentioning CLS-UNK in comment body",
            ):
                with self.subTest(blocked_msg=blocked_msg), self.assertRaises(PermissionDenied):
                    check_user_can_create_issue(ann_req, job, message=blocked_msg)

            # Annotator allowed ONLY on [CLS-UNK] or [E2] with [PARAMS:sub_code=CLS-UNK]
            for allowed_msg in (
                "[CLS-UNK]",
                "[CLS-UNK] Unknown object",
                "[CLS-UNK][major] Unknown crane",
                "[E2] Unknown [PARAMS:sub_code=CLS-UNK]",
                "[E2][major] Unknown [PARAMS:sub_code=CLS-UNK]",
            ):
                with self.subTest(allowed_msg=allowed_msg):
                    check_user_can_create_issue(ann_req, job, message=allowed_msg)

            # L1 QC, L2 QC, and Dept Head can create [E2] Wrong Class; unassigned (None) cannot create issues
            check_user_can_create_issue(
                l1_req, job, message="[E2][major] Wrong class [PARAMS:sub_code=CLS-LABEL]"
            )
            check_user_can_create_issue(l2_req, job, message="[E2][major] Wrong class")
            check_user_can_create_issue(dh_req, job, message="[E2][major] Wrong class")
            with self.subTest(role=None), self.assertRaises(PermissionDenied):
                check_user_can_create_issue(unassigned_req, job, message="[CLS-UNK][major] Unknown")

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_e2_wrong_class_blocks_submission_while_cls_unk_exempted(self):
        tax = {
            **TAXONOMY,
            "CLS-LABEL": TaxonomyCode(owner="annotator", severity="major", category="CLS"),
            "CLS-UNK": TaxonomyCode(owner="escalation", severity="major", category="CLS"),
        }
        req_ann = SimpleNamespace(user=SimpleNamespace(id=ANNOTATOR))
        iam_worker = {"group_name": "user", "org_role": "worker"}

        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value=iam_worker), \
                mock.patch.object(issue_gate, "_load_configured_taxonomy", return_value=tax), \
                override_settings(ISSUE_GATE_TAXONOMY_PATH="taxonomy.json"):
            # Plain [E2] Wrong Class blocks submission
            e2_plain_job = _submittable_job((11, ["[E2][major] Wrong class"]))
            with self.assertRaisesRegex(ValidationError, "#11 on frame 0 \\(E2\\)"):
                check_user_can_submit_job(req_ann, e2_plain_job)

            # [E2] with sub_code=CLS-LABEL blocks submission
            e2_label_job = _submittable_job(
                (12, ["[E2][major] Wrong class [PARAMS:sub_code=CLS-LABEL]"])
            )
            with self.assertRaisesRegex(ValidationError, "#12 on frame 0 \\(CLS-LABEL\\)"):
                check_user_can_submit_job(req_ann, e2_label_job)

            # [E2] Wrong Class marked [ADDRESSED] passes submission (but still blocks acceptance)
            e2_addressed_job = _submittable_job(
                (13, ["[E2][major] Wrong class [PARAMS:sub_code=CLS-LABEL]", "[ADDRESSED]"])
            )
            check_user_can_submit_job(req_ann, e2_addressed_job)
            with self.assertRaises(ValidationError):
                check_job_can_be_accepted(e2_addressed_job)

            # [CLS-UNK] and [E2] with sub_code=CLS-UNK do NOT block submission
            unk_direct_job = _submittable_job((14, ["[CLS-UNK][major] Unknown crane"]))
            check_user_can_submit_job(req_ann, unk_direct_job)

            unk_subcode_job = _submittable_job(
                (15, ["[E2][major] Unknown [PARAMS:sub_code=CLS-UNK]"])
            )
            check_user_can_submit_job(req_ann, unk_subcode_job)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_capabilities_and_taxonomy_view_across_closed_four_roles_and_unassigned_denial(self):
        from cvat_ext import views as ext_views
        from cvat_ext.job_roster import clear_roster_cache

        clear_roster_cache()
        self.assertEqual(
            issue_gate.VALID_QC_ROLES,
            ("annotator", "l1_qc", "l2_qc", "dept_head"),
        )
        job = SimpleNamespace(
            id=402,
            stage="annotation",
            state="in progress",
            assignee_id=10,
            segment=SimpleNamespace(task_id=41, task=SimpleNamespace(id=41, dimension="3d")),
        )
        expected_by_role = {
            "annotator": {
                "uid": 10,
                "can_flag": True,
                "can_flag_defects": False,
                "can_resolve": False,
                "can_adjudicate_escalation": False,
                "can_review_workspace": False,
                "can_mutate_annotations": True,
                "can_manage_roster": False,
                "can_manage_senior_roster": False,
            },
            "l1_qc": {
                "uid": 20,
                "can_flag": True,
                "can_flag_defects": True,
                "can_resolve": True,
                "can_adjudicate_escalation": True,
                "can_review_workspace": True,
                "can_mutate_annotations": False,
                "can_manage_roster": True,
                "can_manage_senior_roster": False,
            },
            "l2_qc": {
                "uid": 40,
                "can_flag": True,
                "can_flag_defects": True,
                "can_resolve": True,
                "can_adjudicate_escalation": True,
                "can_review_workspace": True,
                "can_mutate_annotations": False,
                "can_manage_roster": True,
                "can_manage_senior_roster": False,
            },
            "dept_head": {
                "uid": 50,
                "can_flag": True,
                "can_flag_defects": True,
                "can_resolve": True,
                "can_adjudicate_escalation": True,
                "can_review_workspace": True,
                "can_mutate_annotations": False,
                "can_manage_roster": True,
                "can_manage_senior_roster": True,
            },
        }
        roles_by_uid: dict[int, str | None] = {
            cfg["uid"]: role for role, cfg in expected_by_role.items()
        }
        roles_by_uid[60] = None

        tax_view = ext_views.IssueTaxonomyView()
        fake_qs = mock.MagicMock()
        fake_qs.filter.return_value.first.return_value = job

        with mock.patch.object(
            issue_gate, "resolve_user_qc_role", side_effect=lambda r, _j, **_: roles_by_uid[r.user.id]
        ), mock.patch.object(
            ext_views.models.Job.objects, "select_related", return_value=fake_qs
        ), mock.patch.object(
            ext_views.JobPermission,
            "create_scope_view",
            return_value=SimpleNamespace(check_access=lambda: SimpleNamespace(allow=True)),
        ), mock.patch.object(
            ext_views, "get_configured_taxonomy", return_value=TAXONOMY
        ):
            for role, exp in expected_by_role.items():
                req = SimpleNamespace(
                    user=SimpleNamespace(id=exp["uid"], is_superuser=False),
                    query_params={"job_id": "402"},
                    data={},
                )
                with self.subTest(role=role):
                    self.assertEqual(issue_gate.check_user_has_job_role(req, job), role)
                    self.assertEqual(issue_gate.user_can_flag_defects(req, job), exp["can_flag_defects"])
                    self.assertEqual(issue_gate.user_can_resolve_issues(req, job), exp["can_resolve"])
                    self.assertEqual(issue_gate.user_can_review_workspace(req, job), exp["can_review_workspace"])
                    self.assertEqual(issue_gate.user_can_mutate_annotations(req, job), exp["can_mutate_annotations"])

                    caps = issue_gate.get_user_qc_capabilities(req, job)
                    self.assertEqual(caps["user_role"], role)
                    for key in (
                        "can_flag",
                        "can_flag_defects",
                        "can_resolve",
                        "can_adjudicate_escalation",
                        "can_review_workspace",
                        "can_mutate_annotations",
                        "can_manage_roster",
                        "can_manage_senior_roster",
                    ):
                        self.assertEqual(caps[key], exp[key], f"{role}.{key}")

                    resp = tax_view.get(req)
                    self.assertEqual(resp.data["user_role"], role)
                    for key in (
                        "can_flag",
                        "can_flag_defects",
                        "can_resolve",
                        "can_adjudicate_escalation",
                        "can_review_workspace",
                        "can_mutate_annotations",
                    ):
                        self.assertEqual(resp.data[key], exp[key], f"taxonomy_view.{role}.{key}")

            # Unassigned user resolves to None, has all capabilities False, and gets 403 on IssueTaxonomyView.get
            unassigned_req = SimpleNamespace(
                user=SimpleNamespace(id=60, is_superuser=False),
                query_params={"job_id": "402"},
                data={},
            )
            self.assertIsNone(ext_views.resolve_user_qc_role(unassigned_req, job))
            none_caps = issue_gate.get_user_qc_capabilities(unassigned_req, job)
            self.assertIsNone(none_caps["user_role"])
            for key in (
                "can_flag",
                "can_flag_defects",
                "can_resolve",
                "can_adjudicate_escalation",
                "can_review_workspace",
                "can_mutate_annotations",
                "can_manage_roster",
                "can_manage_senior_roster",
            ):
                self.assertFalse(none_caps[key], f"unassigned.{key}")
            with self.assertRaises(PermissionDenied):
                issue_gate.check_user_has_job_role(unassigned_req, job)
            with self.assertRaises(PermissionDenied):
                tax_view.get(unassigned_req)

            # Unassigned annotator or annotator when job is in validation has can_mutate_annotations=False
            unassigned_ann_req = SimpleNamespace(user=SimpleNamespace(id=999, is_superuser=False))
            with mock.patch.object(issue_gate, "resolve_user_qc_role", return_value="annotator"):
                self.assertFalse(issue_gate.user_can_mutate_annotations(unassigned_ann_req, job))

            # IssueTaxonomyView.put also returns capability flags
            put_req = SimpleNamespace(
                user=SimpleNamespace(id=50, is_superuser=True),
                query_params={"job_id": "402"},
                data={"reset": True},
            )
            with mock.patch.object(ext_views, "_get_authorized_job", return_value=job), \
                    mock.patch.object(ext_views, "save_job_taxonomy_overrides", return_value=TAXONOMY):
                put_resp = tax_view.put(put_req)
            self.assertEqual(put_resp.data["user_role"], "dept_head")
            self.assertTrue(put_resp.data["can_flag_defects"])
            self.assertTrue(put_resp.data["can_resolve"])
            self.assertTrue(put_resp.data["can_adjudicate_escalation"])
            self.assertTrue(put_resp.data["can_review_workspace"])
            self.assertFalse(put_resp.data["can_mutate_annotations"])

    def test_roster_view_senior_roster_flag_candidate_users_and_l1_qc_unchanged_senior_slots(self):
        from cvat_ext import views as ext_views
        from cvat_ext.job_roster import clear_roster_cache, save_job_roster

        clear_roster_cache()
        roster_view = ext_views.JobQcRosterView()
        mock_job = SimpleNamespace(
            id=403,
            stage="validation",
            state="in progress",
            assignee_id=20,
            segment=SimpleNamespace(task_id=42, task=SimpleNamespace(id=42, dimension="3d")),
            save=mock.Mock(),
        )
        with tempfile.TemporaryDirectory() as tmp:
            roster_path = Path(tmp) / "roster.json"
            with override_settings(QC_ROLE_ROSTER_FILE=str(roster_path), ISSUE_GATE_ENABLED=True):
                save_job_roster(
                    403,
                    {
                        "annotator_id": 10,
                        "l1_qc_id": 20,
                        "l2_qc_id": 40,
                        "dept_head_id": 50,
                    },
                )
                l1_req = SimpleNamespace(
                    user=SimpleNamespace(id=20, username="l1_user"),
                    data={
                        "annotator_id": 11,
                        "l1_qc_id": 21,
                        "l2_qc_id": 40,
                        "dept_head_id": 50,
                    },
                )
                with mock.patch.object(ext_views.transaction, "atomic", return_value=mock.MagicMock()), \
                        mock.patch.object(ext_views, "_get_authorized_job", return_value=mock_job), \
                        mock.patch.object(ext_views, "resolve_user_qc_role", return_value="l1_qc"), \
                        mock.patch.object(ext_views, "append_qc_event"):
                    # Non-ORM mock returns candidate_users == [] and can_manage_senior_roster == False for l1_qc
                    get_resp = roster_view.get(l1_req, 403)
                    self.assertEqual(get_resp.data["candidate_users"], [])
                    self.assertTrue(get_resp.data["can_manage_roster"])
                    self.assertFalse(get_resp.data["can_manage_senior_roster"])
                    self.assertTrue(get_resp.data["can_adjudicate_escalation"])
                    self.assertTrue(get_resp.data["can_resolve"])

                    # L1 QC saving full rosterDraft with UNCHANGED l2_qc_id & dept_head_id succeeds
                    save_resp = roster_view.post(l1_req, 403)
                    self.assertEqual(save_resp.data["roster"]["annotator_id"], 11)
                    self.assertEqual(save_resp.data["roster"]["l1_qc_id"], 21)
                    self.assertEqual(save_resp.data["roster"]["l2_qc_id"], 40)
                    self.assertEqual(save_resp.data["roster"]["dept_head_id"], 50)

                    # L1 QC modifying or clearing l2_qc_id / dept_head_id or resetting is rejected (403)
                    for bad_data in (
                        {"l2_qc_id": 41},
                        {"l2_qc_id": None},
                        {"dept_head_id": 51},
                        {"reset": True},
                    ):
                        with self.subTest(bad_data=bad_data), self.assertRaises(PermissionDenied):
                            roster_view.post(
                                SimpleNamespace(user=SimpleNamespace(id=20, username="l1"), data=bad_data),
                                403,
                            )

                # ORM Job candidate_users scoping (with organization_id + pinned rostered/staff IDs)
                from cvat.apps.engine import models as engine_models

                orm_task = engine_models.Task(id=42, owner_id=40, assignee_id=20, organization_id=7)
                orm_seg = engine_models.Segment(task_id=42)
                orm_seg._state.fields_cache["task"] = orm_task
                orm_job = engine_models.Job(id=403, stage="validation", state="in progress", assignee_id=20)
                orm_job._state.fields_cache["segment"] = orm_seg

                fake_user_qs = mock.MagicMock()
                fake_user_qs.values_list.return_value = [(11, "ann_11"), (21, "l1_21"), (40, "l2_40"), (50, "dh_50")]
                fake_user_qs.distinct.return_value.order_by.return_value.values_list.return_value = [
                    (11, "ann_11"),
                    (50, "dh_50"),
                    (21, "l1_21"),
                    (40, "l2_40"),
                ]
                fake_user_model = mock.MagicMock()
                fake_user_model.objects.filter.return_value = fake_user_qs

                with mock.patch("django.contrib.auth.get_user_model", return_value=fake_user_model), \
                        mock.patch("cvat.apps.organizations.models.Organization.objects.filter") as org_flt, \
                        mock.patch.object(ext_views, "get_job_issue_categories_map", return_value={}), \
                        mock.patch.object(ext_views, "resolve_user_qc_role", return_value="dept_head"):
                    org_flt.return_value.values_list.return_value.first.return_value = 50
                    orm_payload = roster_view._build_payload(
                        SimpleNamespace(user=SimpleNamespace(id=50, is_superuser=True)),
                        orm_job,
                        {"annotator_id": 11, "l1_qc_id": 21, "l2_qc_id": 40, "dept_head_id": 50},
                    )
                    self.assertTrue(orm_payload["can_manage_senior_roster"])
                    self.assertEqual(
                        orm_payload["candidate_users"],
                        [
                            {"id": 11, "username": "ann_11"},
                            {"id": 50, "username": "dh_50"},
                            {"id": 21, "username": "l1_21"},
                            {"id": 40, "username": "l2_40"},
                        ],
                    )

    @override_settings(ISSUE_GATE_ENABLED=True, QC_MAX_REWORK_COUNT=10)
    def test_return_to_annotator_rbac_and_direct_handoff_from_review_tiers(self):
        from cvat_ext.views import JobQcStageTransitionView
        from cvat_ext.job_roster import (
            clear_roster_cache,
            get_job_pipeline_step,
            get_job_work_state,
            save_job_roster,
            set_job_pipeline_step,
        )

        clear_roster_cache()
        job = SimpleNamespace(
            id=404,
            stage="validation",
            state="in progress",
            status="validation",
            assignee_id=20,
            segment=SimpleNamespace(task_id=44, task=SimpleNamespace(id=44, dimension="3d")),
            save=mock.Mock(),
            issues=SimpleNamespace(
                select_related=lambda *_: SimpleNamespace(
                    prefetch_related=lambda *_: SimpleNamespace(all=lambda: [])
                )
            ),
        )
        roster_data = {
            "annotator_id": 10,
            "l1_qc_id": 20,
            "l2_qc_id": 40,
            "dept_head_id": 50,
        }
        roles_by_uid: dict[int, str | None] = {
            10: "annotator",
            20: "l1_qc",
            40: "l2_qc",
            50: "dept_head",
            60: None,
        }
        view = JobQcStageTransitionView()

        with tempfile.TemporaryDirectory() as tmp:
            roster_path = Path(tmp) / "roster.json"
            import contextlib
            with override_settings(QC_ROLE_ROSTER_FILE=str(roster_path), ISSUE_GATE_ENABLED=True), \
                    mock.patch("cvat_ext.views.transaction.atomic", contextlib.nullcontext), \
                    mock.patch("cvat_ext.views._get_authorized_job", return_value=job), \
                    mock.patch(
                        "cvat_ext.views.resolve_user_qc_role",
                        side_effect=lambda r, _j: roles_by_uid[r.user.id],
                    ):
                save_job_roster(404, roster_data)

                step_cases = [
                    # (step, stage, allowed_uids, denied_uids)
                    ("l1_qc", "validation", (20, 40, 50), (10, 60)),
                    ("l2_qc", "l2_qc", (40, 50), (10, 20, 60)),
                    ("dept_head", "acceptance", (50,), (10, 20, 40, 60)),
                ]

                for step_name, stg, allowed_uids, denied_uids in step_cases:
                    for bad_uid in denied_uids:
                        job.stage = stg
                        job.state = "in progress"
                        job.assignee_id = 20
                        set_job_pipeline_step(404, step_name, work_state="in progress")
                        bad_req = SimpleNamespace(
                            user=SimpleNamespace(id=bad_uid, username=f"u_{bad_uid}"),
                            data={"action": "return_to_annotator", "reason": "Unauthorized attempt"},
                        )
                        with self.subTest(step=step_name, denied_role=roles_by_uid[bad_uid]):
                            with self.assertRaises(PermissionDenied):
                                view.post(bad_req, 404)

                    for ok_uid in allowed_uids:
                        job.stage = stg
                        job.state = "in progress"
                        job.status = "validation"
                        job.assignee_id = ok_uid
                        set_job_pipeline_step(404, step_name, work_state="in progress")
                        ok_req = SimpleNamespace(
                            user=SimpleNamespace(id=ok_uid, username=f"u_{ok_uid}"),
                            data={
                                "action": "return_to_annotator",
                                "reason": f"Direct rework from {step_name}",
                            },
                        )
                        with self.subTest(step=step_name, allowed_role=roles_by_uid[ok_uid]):
                            resp = view.post(ok_req, 404)
                            self.assertEqual(resp.data["action"], "return_to_annotator")
                            self.assertEqual(resp.data["pipeline_step"], "annotator")
                            self.assertEqual(resp.data["stage"], "annotation")
                            self.assertEqual(resp.data["state"], "rejected")
                            self.assertEqual(resp.data["work_state"], "rejected")
                            self.assertEqual(resp.data["status"], "annotation")
                            self.assertEqual(resp.data["assignee_id"], 10)
                            self.assertEqual(get_job_pipeline_step(job), "annotator")
                            self.assertEqual(get_job_work_state(job), "rejected")
                            note = resp.data["rejection_note"]
                            self.assertIsNotNone(note)
                            self.assertEqual(note["from_step"], step_name)
                            self.assertEqual(note["note"], f"Direct rework from {step_name}")
                            self.assertEqual(note["author"], f"u_{ok_uid}")

    @override_settings(ISSUE_GATE_ENABLED=True, QC_MAX_REWORK_COUNT=1)
    def test_rework_cap_1_blocks_further_annotator_returns_while_allowing_l2_to_l1(self):
        from cvat_ext.views import JobQcStageTransitionView
        from cvat_ext.job_roster import (
            clear_roster_cache,
            get_job_annotator_rework_count,
            get_job_rejection_note,
            save_job_roster,
            set_job_pipeline_step,
        )

        clear_roster_cache()
        job = SimpleNamespace(
            id=405,
            stage="validation",
            state="in progress",
            status="validation",
            assignee_id=20,
            segment=SimpleNamespace(task_id=45, task=SimpleNamespace(id=45, dimension="3d")),
            save=mock.Mock(),
            issues=SimpleNamespace(
                select_related=lambda *_: SimpleNamespace(
                    prefetch_related=lambda *_: SimpleNamespace(all=lambda: [])
                )
            ),
        )
        roster_data = {
            "annotator_id": 10,
            "l1_qc_id": 20,
            "l2_qc_id": 40,
            "dept_head_id": 50,
        }
        roles_by_uid = {10: "annotator", 20: "l1_qc", 40: "l2_qc", 50: "dept_head"}

        def _fake_resolve(req, _job):
            return roles_by_uid.get(getattr(getattr(req, "user", None), "id", None))

        with tempfile.TemporaryDirectory() as tmp:
            roster_file = str(Path(tmp) / "roster_cap.json")
            with override_settings(QC_ROLE_ROSTER_FILE=roster_file):
                save_job_roster(405, roster_data, task_id=45, apply_to_task=True)
                set_job_pipeline_step(405, "l1_qc", work_state="in progress")
                view = JobQcStageTransitionView()

                with mock.patch("cvat_ext.views._get_authorized_job", return_value=job), \
                     mock.patch("cvat_ext.views.resolve_user_qc_role", side_effect=_fake_resolve), \
                     mock.patch("cvat_ext.views.transaction.atomic"):
                    self.assertEqual(get_job_annotator_rework_count(job), 0)

                    # 1st return to annotator succeeds (rework_count: 0 -> 1)
                    r1 = view.post(
                        SimpleNamespace(
                            user=SimpleNamespace(id=20, username="l1_20"),
                            data={"action": "reject", "reason": "Fix loose cuboids"},
                        ),
                        405,
                    )
                    self.assertEqual(r1.data["pipeline_step"], "annotator")
                    self.assertEqual(get_job_annotator_rework_count(job), 1)

                    # Annotator resubmits -> L1 QC
                    set_job_pipeline_step(405, "l1_qc", work_state="in progress", clear_rejection_note=True)
                    job.stage = "validation"
                    job.state = "in progress"

                    # 2nd return to annotator from L1 QC is BLOCKED (1 >= max_rework_count=1)
                    with self.assertRaises(ValidationError):
                        view.post(
                            SimpleNamespace(
                                user=SimpleNamespace(id=20, username="l1_20"),
                                data={"action": "reject", "reason": "Second rework blocked"},
                            ),
                            405,
                        )

                    # Direct return_to_annotator from L2 QC is ALSO blocked after rework_count=1
                    set_job_pipeline_step(405, "l2_qc", work_state="in progress")
                    job.stage = "l2_qc"
                    with self.assertRaises(ValidationError):
                        view.post(
                            SimpleNamespace(
                                user=SimpleNamespace(id=40, username="l2_40"),
                                data={"action": "return_to_annotator", "reason": "Direct rework blocked"},
                            ),
                            405,
                        )

                    # Internal QC tier return (l2_qc -> l1_qc) remains allowed and does NOT increment annotator rework count
                    r_l2_to_l1 = view.post(
                        SimpleNamespace(
                            user=SimpleNamespace(id=40, username="l2_40"),
                            data={"action": "reject", "reason": "L1 please QC-fix ground Z"},
                        ),
                        405,
                    )
                    self.assertEqual(r_l2_to_l1.data["pipeline_step"], "l1_qc")
                    self.assertEqual(get_job_annotator_rework_count(job), 1)

                    # Once job is completed, get_job_rejection_note returns None
                    set_job_pipeline_step(405, "completed", work_state="completed")
                    job.stage = "acceptance"
                    job.state = "completed"
                    self.assertIsNone(get_job_rejection_note(job))

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_unassigned_user_denied_403_across_job_taxonomy_roster_issues_and_transitions(self):
        from cvat.apps.engine import models as engine_models
        from cvat.apps.engine.views import (
            CommentViewSet,
            IssueViewSet,
            JobViewSet,
            TaskViewSet,
        )
        from cvat_ext import apps as ext_apps
        from cvat_ext import views as ext_views
        from cvat_ext.job_roster import clear_roster_cache
        from cvat_ext.permissions import IssueGateEnforcer

        clear_roster_cache()
        task_3d = engine_models.Task(id=88, dimension="3d", owner_id=40, assignee_id=20)
        seg_3d = engine_models.Segment(task_id=88)
        seg_3d._state.fields_cache["task"] = task_3d
        job_3d = engine_models.Job(id=808, stage="annotation", state="in progress", assignee_id=10)
        job_3d._state.fields_cache["segment"] = seg_3d

        issue_obj = engine_models.Issue(id=901, job_id=808, frame=0, resolved=False)
        issue_obj._state.fields_cache["job"] = job_3d
        comment_obj = engine_models.Comment(id=902, issue_id=901, message="note")
        comment_obj._state.fields_cache["issue"] = issue_obj

        unassigned_req = SimpleNamespace(
            method="GET",
            user=SimpleNamespace(id=999, username="outsider", is_superuser=False),
            query_params={"job_id": "808"},
            data={},
        )
        assigned_req = SimpleNamespace(
            method="GET",
            user=SimpleNamespace(id=10, username="ann_10", is_superuser=False),
            query_params={"job_id": "808"},
            data={},
        )

        iam_worker = {"group_name": "user", "org_role": "worker"}
        with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value=iam_worker):
            self.assertIsNone(issue_gate.resolve_user_qc_role(unassigned_req, job_3d))
            self.assertEqual(issue_gate.resolve_user_qc_role(assigned_req, job_3d), "annotator")

            # apps._resolve_signal_actor_role does not turn None into "None"
            self.assertEqual(
                ext_apps._resolve_signal_actor_role(
                    unassigned_req.user, job_3d, old_stage="annotation", default_role="l1_qc"
                ),
                "l1_qc",
            )

            enforcer = IssueGateEnforcer()

            # 1) Collection listings (JobViewSet.list, TaskViewSet.list) are NOT blocked
            job_list_view = JobViewSet()
            job_list_view.action = "list"
            self.assertTrue(enforcer.has_permission(unassigned_req, job_list_view))
            task_list_view = TaskViewSet()
            task_list_view.action = "list"
            self.assertTrue(enforcer.has_permission(unassigned_req, task_list_view))

            # 2) JobViewSet object actions (retrieve, annotations, data, partial_update, exports) deny unassigned with 403
            for job_action in (
                "retrieve",
                "annotations",
                "data",
                "partial_update",
                "initiate_dataset_export",
            ):
                jv = JobViewSet()
                jv.action = job_action
                with self.subTest(job_action=job_action), self.assertRaises(PermissionDenied):
                    enforcer.has_object_permission(unassigned_req, jv, job_3d)
            jv_retrieve = JobViewSet()
            jv_retrieve.action = "retrieve"
            self.assertTrue(enforcer.has_object_permission(assigned_req, jv_retrieve, job_3d))

            # 3) _get_authorized_job -> blocks JobQcRosterView, JobQcStageTransitionView, IssueTaxonomyView.get
            fake_job_qs = mock.MagicMock()
            fake_job_qs.filter.return_value.first.return_value = job_3d
            with mock.patch.object(
                ext_views.models.Job.objects, "select_related", return_value=fake_job_qs
            ), mock.patch.object(
                ext_views.JobPermission,
                "create_scope_view",
                return_value=SimpleNamespace(check_access=lambda: SimpleNamespace(allow=True)),
            ):
                with self.assertRaises(PermissionDenied):
                    ext_views._get_authorized_job(unassigned_req, 808)
                with self.assertRaises(PermissionDenied):
                    ext_views.IssueTaxonomyView().get(unassigned_req)
                with self.assertRaises(PermissionDenied):
                    ext_views.JobQcRosterView().get(unassigned_req, 808)
                with mock.patch.object(ext_views.transaction, "atomic", return_value=mock.MagicMock()):
                    with self.assertRaises(PermissionDenied):
                        ext_views.JobQcStageTransitionView().post(
                            SimpleNamespace(
                                method="POST",
                                user=unassigned_req.user,
                                data={"action": "start_work"},
                            ),
                            808,
                        )

                # 4) IssueViewSet (list with job_id, create, retrieve, partial_update, destroy)
                iv_list = IssueViewSet()
                iv_list.action = "list"
                with self.assertRaises(PermissionDenied):
                    enforcer.has_permission(unassigned_req, iv_list)
                self.assertTrue(enforcer.has_permission(assigned_req, iv_list))

                iv_create = IssueViewSet()
                iv_create.action = "create"
                with self.assertRaises(PermissionDenied):
                    enforcer.has_permission(
                        SimpleNamespace(
                            method="POST",
                            user=unassigned_req.user,
                            data={"job": 808, "message": "[CLS-UNK][major] Unknown"},
                        ),
                        iv_create,
                    )

                for issue_action in ("retrieve", "partial_update", "destroy"):
                    iv_obj = IssueViewSet()
                    iv_obj.action = issue_action
                    with self.subTest(issue_action=issue_action), self.assertRaises(PermissionDenied):
                        enforcer.has_object_permission(unassigned_req, iv_obj, issue_obj)

                # 5) CommentViewSet (create, retrieve, partial_update, destroy)
                fake_issue_qs = mock.MagicMock()
                fake_issue_qs.filter.return_value.first.return_value = issue_obj
                with mock.patch.object(
                    engine_models.Issue.objects, "select_related", return_value=fake_issue_qs
                ):
                    cv_create = CommentViewSet()
                    cv_create.action = "create"
                    with self.assertRaises(PermissionDenied):
                        enforcer.has_permission(
                            SimpleNamespace(
                                method="POST",
                                user=unassigned_req.user,
                                data={"issue": 901, "message": "hello"},
                            ),
                            cv_create,
                        )

                for comment_action in ("retrieve", "partial_update", "destroy"):
                    cv_obj = CommentViewSet()
                    cv_obj.action = comment_action
                    with self.subTest(comment_action=comment_action), self.assertRaises(
                        PermissionDenied
                    ):
                        enforcer.has_object_permission(unassigned_req, cv_obj, comment_obj)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_per_round_qc_cuboid_threshold_schedule_and_policies(self):
        from cvat_ext import views as ext_views
        from cvat_ext.defect_matrix import save_job_defect_thresholds
        from cvat_ext.job_roster import clear_roster_cache, set_job_pipeline_step
        from cvat_ext.qc_event_log import append_qc_event

        issue_gate.clear_recent_qc_client_events()

        with tempfile.TemporaryDirectory() as tmp:
            thresh_file = str(Path(tmp) / "thresholds.json")
            roster_file = str(Path(tmp) / "roster.json")
            with override_settings(
                DATA_ROOT=tmp,
                DEFECT_MATRIX_THRESHOLDS_FILE=thresh_file,
                QC_ROLE_ROSTER_FILE=roster_file,
                QC_L1_THRESHOLD_CONFIGURABLE=True,
            ):
                clear_roster_cache()
                # S0 snapshot with 5 prelabeled cuboids (tracks 1..5 on frames 0..4)
                s0_rows = [
                    {
                        "kind": "track",
                        "id": tid,
                        "shapes": [
                            {
                                "frame": tid - 1,
                                "outside": False,
                                "points": [float(tid * 10), 0.0, 0.8, 0.0, 0.0, 0.0, 4.2, 1.8, 1.5],
                            },
                            {
                                "frame": tid,
                                "outside": True,
                                "points": [float(tid * 10), 0.0, 0.8, 0.0, 0.0, 0.0, 4.2, 1.8, 1.5],
                            },
                        ],
                    }
                    for tid in range(1, 6)
                ]
                s0_snap_payload = {
                    "stage": "S0",
                    "captured_at": "2026-11-12T00:00:00Z",
                    "rows": s0_rows,
                }

                # Live job has 8 cuboids (5 prelabeled + 3 newly drawn by annotator on frames 5..7)
                live_tracks = [
                    {
                        "id": tid,
                        "shapes": [
                            {
                                "frame": tid - 1,
                                "outside": False,
                                "points": [float(tid * 10), 0.0, 0.8, 0.0, 0.0, 0.0, 4.2, 1.8, 1.5],
                            },
                            {
                                "frame": tid,
                                "outside": True,
                                "points": [float(tid * 10), 0.0, 0.8, 0.0, 0.0, 0.0, 4.2, 1.8, 1.5],
                            },
                        ],
                    }
                    for tid in range(1, 9)
                ]
                job = SimpleNamespace(
                    id=909,
                    stage="validation",
                    state="in progress",
                    assignee_id=21,
                    tracks=live_tracks,
                    issues=SimpleNamespace(
                        filter=lambda **_: SimpleNamespace(prefetch_related=lambda *_: []),
                        prefetch_related=lambda *_: SimpleNamespace(all=lambda: []),
                    ),
                    segment=SimpleNamespace(
                        task_id=99,
                        frame_count=10,
                        start_frame=0,
                        stop_frame=9,
                        task=SimpleNamespace(
                            id=99,
                            dimension="3d",
                            owner_id=31,
                            assignee_id=21,
                            project=SimpleNamespace(owner_id=1, assignee_id=None),
                        ),
                    ),
                )
                set_job_pipeline_step(909, "l1_qc", work_state="in progress")

                l1_req = SimpleNamespace(
                    user=SimpleNamespace(id=21, username="l1_user", is_superuser=False),
                    query_params={"job_id": "909"},
                    data={},
                )
                outsider_req = SimpleNamespace(
                    user=SimpleNamespace(id=999, username="outsider", is_superuser=False),
                    query_params={"job_id": "909"},
                    data={},
                )

                with mock.patch(
                    "cvat.apps.iam.permissions.get_iam_context",
                    return_value={"group_name": "user", "org_role": "worker"},
                ), mock.patch(
                    "cvat_ext.snapshots.read_snapshot",
                    side_effect=lambda jid, stg: s0_snap_payload if (jid == 909 and stg == "S0") else None,
                ):
                    # When QC_L1_THRESHOLD_CONFIGURABLE=True and l1_qc_policy is unset, Q1 inherits qc_round_policy ('warn')
                    st_default = compute_qc_sampling_status(job, request=l1_req)
                    self.assertEqual(st_default["policy"], "warn")
                    self.assertEqual(st_default["target_cuboid_rate"], 1.0)
                    self.assertEqual(st_default["annotator_cuboid_rate"], 1.0)
                    self.assertEqual(st_default["dept_head_cuboid_rate"], 1.0)
                    self.assertEqual(st_default["cuboid_pool_scope"], "all_cuboids")
                    self.assertEqual(st_default["required_cuboids"], 8)

                    # Configure custom Round 1->20% prelabeled, Round 2->50% all, Round 3->100% all under warn policy
                    save_job_defect_thresholds(
                        909,
                        {"l1_qc_policy": None, "qc_round_policy": "warn", "qc_round_cuboid_rates": [0.20, 0.50, 1.00]},
                        task_id=99,
                    )

                    # Round 1 ("warn"): 20% of 5 S0 prelabels -> required_cuboids = 1
                    st_r1 = compute_qc_sampling_status(job, request=l1_req)
                    self.assertEqual(st_r1["policy"], "warn")
                    self.assertEqual(st_r1["review_round"], 1)
                    self.assertEqual(st_r1["cuboid_pool_scope"], "prelabeled")
                    self.assertEqual(st_r1["total_cuboids"], 5)
                    self.assertEqual(st_r1["target_cuboid_rate"], 0.2)
                    self.assertEqual(st_r1["required_cuboids"], 1)
                    self.assertEqual(st_r1["inspected_cuboids"], 0)
                    self.assertFalse(st_r1["threshold_met"])
                    self.assertTrue(st_r1["warning_active"])
                    self.assertTrue(st_r1["passed"])
                    # Warn policy does NOT block approval
                    check_job_can_be_accepted(job, request=l1_req)

                    # Switch to "block" policy -> blocks approval until >= 1 prelabeled cuboid inspected
                    save_job_defect_thresholds(909, {"qc_round_policy": "block"}, task_id=99)
                    st_r1_block = compute_qc_sampling_status(job, request=l1_req)
                    self.assertEqual(st_r1_block["policy"], "block")
                    self.assertFalse(st_r1_block["passed"])
                    with self.assertRaises(ValidationError) as ctx_block:
                        check_job_can_be_accepted(job, request=l1_req)
                    self.assertIn("Round 1", str(ctx_block.exception))
                    self.assertIn("0/5", str(ctx_block.exception))

                    # Record dwell via JobQcEventsView batch payload (frame 0 has prelabeled track 1)
                    with mock.patch.object(ext_views, "_get_authorized_job", return_value=job):
                        ev_resp = ext_views.JobQcEventsView().post(
                            SimpleNamespace(
                                user=l1_req.user,
                                data={
                                    "events": [
                                        {
                                            "event_type": "qc_frame_dwell",
                                            "frame": 0,
                                            "dwell_ms": 750,
                                        }
                                    ]
                                },
                            ),
                            909,
                        )
                        self.assertEqual(ev_resp.data["written_count"], 1)
                        status_resp = ext_views.QcSamplingStatusView().get(l1_req, job_id=909)
                        self.assertTrue(status_resp.data["threshold_met"])
                        self.assertEqual(status_resp.data["inspected_cuboids"], 1)
                        self.assertTrue(status_resp.data["passed"])

                    check_job_can_be_accepted(job, request=l1_req)
                    issue_gate.clear_recent_qc_client_events()

                    # Simulate Round 1 rejection + Round 2 resubmission -> 50% of ALL 8 cuboids (= 4)
                    append_qc_event(
                        909,
                        event_type="job_stage_transition",
                        actor_role="l1_qc",
                        params={
                            "action": "return_for_rework",
                            "from_step": "l1_qc",
                            "to_step": "annotator",
                        },
                    )
                    append_qc_event(
                        909,
                        event_type="job_stage_transition",
                        actor_role="annotator",
                        params={
                            "action": "submit_for_review",
                            "from_step": "annotator",
                            "to_step": "l1_qc",
                        },
                    )
                    st_r2 = compute_qc_sampling_status(job, request=l1_req)
                    self.assertEqual(st_r2["review_round"], 2)
                    self.assertEqual(st_r2["cuboid_pool_scope"], "all_cuboids")
                    self.assertEqual(st_r2["total_cuboids"], 8)
                    self.assertEqual(st_r2["target_cuboid_rate"], 0.5)
                    self.assertEqual(st_r2["required_cuboids"], 4)
                    self.assertEqual(st_r2["inspected_cuboids"], 0)
                    self.assertFalse(st_r2["threshold_met"])

                    # Simulate Round 2 rejection + Round 3 resubmission -> 100% of ALL 8 cuboids (= 8)
                    append_qc_event(
                        909,
                        event_type="job_stage_transition",
                        actor_role="l1_qc",
                        params={
                            "action": "return_for_rework",
                            "from_step": "l1_qc",
                            "to_step": "annotator",
                        },
                    )
                    append_qc_event(
                        909,
                        event_type="job_stage_transition",
                        actor_role="annotator",
                        params={
                            "action": "submit_for_review",
                            "from_step": "annotator",
                            "to_step": "l1_qc",
                        },
                    )
                    st_r3 = compute_qc_sampling_status(job, request=l1_req)
                    self.assertEqual(st_r3["review_round"], 3)
                    self.assertEqual(st_r3["cuboid_pool_scope"], "all_cuboids")
                    self.assertEqual(st_r3["target_cuboid_rate"], 1.0)
                    self.assertEqual(st_r3["required_cuboids"], 8)

                    # Policy "off" short-circuits cleanly
                    save_job_defect_thresholds(909, {"qc_round_policy": "off"}, task_id=99)
                    st_off = compute_qc_sampling_status(job, request=l1_req)
                    self.assertEqual(st_off["policy"], "off")
                    self.assertEqual(st_off["required_cuboids"], 0)
                    self.assertTrue(st_off["threshold_met"])
                    self.assertTrue(st_off["passed"])
                    check_job_can_be_accepted(job, request=l1_req)

                    # Unassigned user gets 403 PermissionDenied on QcSamplingStatusView
                    fake_qs = mock.MagicMock()
                    fake_qs.filter.return_value.first.return_value = job
                    with mock.patch.object(
                        ext_views.models.Job.objects, "select_related", return_value=fake_qs
                    ), mock.patch.object(
                        ext_views.JobPermission,
                        "create_scope_view",
                        return_value=SimpleNamespace(check_access=lambda: SimpleNamespace(allow=True)),
                    ):
                        with self.assertRaises(PermissionDenied):
                            ext_views.QcSamplingStatusView().get(outsider_req, job_id=909)
                        with self.assertRaises(PermissionDenied):
                            ext_views.QcSamplingStatusView().get(outsider_req)

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_annotator_and_dept_head_configurable_label_check_gates(self):
        import contextlib
        from cvat_ext import views as ext_views
        from cvat_ext.defect_matrix import save_job_defect_thresholds
        from cvat_ext.issue_gate import (
            check_job_can_be_accepted,
            check_user_can_submit_job,
            compute_qc_sampling_status,
        )
        from cvat_ext.job_roster import clear_roster_cache, record_db_cuboid_inspection, save_job_roster, set_job_pipeline_step

        clear_roster_cache()

        live_tracks = [
            SimpleNamespace(
                id=i,
                label=SimpleNamespace(name="Car"),
                shapes=[SimpleNamespace(frame=0, type="cuboid", outside=False, points=[float(i * 10), 0.0] + [1.0] * 7)],
            )
            for i in range(1, 5)
        ]
        job = SimpleNamespace(
            id=919,
            stage="annotation",
            state="in progress",
            assignee_id=10,
            tracks=live_tracks,
            issues=SimpleNamespace(
                filter=lambda **_: SimpleNamespace(prefetch_related=lambda *_: []),
                prefetch_related=lambda *_: SimpleNamespace(all=lambda: []),
            ),
            segment=SimpleNamespace(
                task_id=199,
                frame_count=1,
                start_frame=0,
                stop_frame=0,
                task=SimpleNamespace(
                    id=199,
                    dimension="3d",
                    owner_id=50,
                    assignee_id=None,
                    project=SimpleNamespace(owner_id=1, assignee_id=None),
                ),
            ),
            save=lambda **kw: None,
        )
        ann_req = SimpleNamespace(user=SimpleNamespace(id=10, username="ann", is_superuser=False), data={"action": "advance"})
        dh_req = SimpleNamespace(user=SimpleNamespace(id=50, username="dh", is_superuser=False), data={"action": "advance"})

        with tempfile.TemporaryDirectory() as tmp:
            roster_file = str(Path(tmp) / "roster.json")
            thresh_file = str(Path(tmp) / "thresholds.json")
            with override_settings(
                QC_ROLE_ROSTER_FILE=roster_file,
                DEFECT_MATRIX_THRESHOLDS_FILE=thresh_file,
                QC_L1_THRESHOLD_CONFIGURABLE=True,
            ):
                save_job_roster(919, {"annotator_id": 10, "l1_qc_id": 20, "l2_qc_id": 40, "dept_head_id": 50})
                set_job_pipeline_step(919, "annotator", work_state="in progress")

                with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value={"group_name": "user", "org_role": "worker"}), \
                     mock.patch("cvat_ext.snapshots.read_snapshot", return_value=None):
                    # 1. With QC_L1_THRESHOLD_CONFIGURABLE=True, Annotator defaults to 100% (block)
                    # and can be configured to warn + custom rate
                    save_job_defect_thresholds(919, {"annotator_policy": "warn"}, task_id=199)
                    st_ann = compute_qc_sampling_status(job, request=ann_req)
                    self.assertEqual(st_ann["qc_tier"], "annotator")
                    self.assertEqual(st_ann["annotator_cuboid_rate"], 1.0)
                    self.assertEqual(st_ann["required_cuboids"], 4)
                    self.assertFalse(st_ann["annotator_threshold_met"])
                    check_user_can_submit_job(ann_req, job)

                    # Switch to block -> blocks annotator submit when < 100%
                    save_job_defect_thresholds(919, {"annotator_policy": "block", "qc_round_policy": "block"}, task_id=199)
                    with self.assertRaises(ValidationError) as ctx_ann:
                        check_user_can_submit_job(ann_req, job)
                    self.assertIn("Annotator cuboid check", str(ctx_ann.exception))

                    # Configure annotator_cuboid_rate=50% (2/4 cuboids) and record 2 annotator inspections -> unblocks
                    save_job_defect_thresholds(919, {"annotator_cuboid_rate": 0.50}, task_id=199)
                    record_db_cuboid_inspection(919, 1, "annotator", cuboid_keys=["t:1", "t:2"])
                    st_ann_half = compute_qc_sampling_status(job, request=ann_req)
                    self.assertEqual(st_ann_half["annotator_required_cuboids"], 2)
                    self.assertTrue(st_ann_half["annotator_threshold_met"])
                    check_user_can_submit_job(ann_req, job)

                    # 2. Dept Head defaults to 100% (4/4 cuboids) and rejects uninspected under block policy
                    job.stage = "acceptance"
                    set_job_pipeline_step(919, "dept_head", work_state="in progress")
                    st_dh = compute_qc_sampling_status(job, request=dh_req)
                    self.assertEqual(st_dh["qc_tier"], "dept_head")
                    self.assertEqual(st_dh["dept_head_cuboid_rate"], 1.0)
                    self.assertEqual(st_dh["required_cuboids"], 4)
                    self.assertEqual(st_dh["inspected_cuboids"], 0)
                    with self.assertRaises(ValidationError) as ctx_dh:
                        check_job_can_be_accepted(job, request=dh_req, final_acceptance=True)
                    self.assertIn("Dept Head", str(ctx_dh.exception))

                    # Warn policy lets JobQcStageTransitionView advance dept_head -> completed with warning note
                    save_job_defect_thresholds(919, {"qc_round_policy": "warn"}, task_id=199)
                    with mock.patch.object(ext_views, "_get_authorized_job", return_value=job), \
                         mock.patch.object(ext_views, "resolve_user_qc_role", return_value="dept_head"), \
                         mock.patch.object(ext_views.transaction, "atomic", contextlib.nullcontext), \
                         mock.patch.object(ext_views, "_set_job_assignee_id"), \
                         mock.patch.object(issue_gate, "_is_qc", return_value=True):
                        resp = ext_views.JobQcStageTransitionView().post(dh_req, 919)
                        self.assertEqual(resp.data["pipeline_step"], "completed")
                        self.assertTrue(resp.data.get("warnings"))
                        self.assertIn("Dept Head", resp.data["warnings"][0])

    def test_forced_100_annotator_and_l1_qc_gates_whilst_l2_and_dept_head_configurable(self):
        from cvat_ext.defect_matrix import save_job_defect_thresholds
        from cvat_ext.issue_gate import (
            check_job_can_be_accepted,
            check_user_can_submit_job,
            compute_qc_sampling_status,
        )
        from cvat_ext.job_roster import clear_roster_cache, record_db_cuboid_inspection, save_job_roster, set_job_pipeline_step

        clear_roster_cache()
        live_tracks = [
            SimpleNamespace(
                id=i,
                label=SimpleNamespace(name="Car"),
                shapes=[
                    SimpleNamespace(
                        frame=i - 1,
                        type="cuboid",
                        outside=False,
                        points=[float(i * 10), 0.0, 0.8] + [0.0, 0.0, 0.0, 4.2, 1.8, 1.5],
                    )
                ],
            )
            for i in range(1, 5)
        ]  # 4 tracks on frames 0, 1, 2, 3
        job = SimpleNamespace(
            id=929,
            stage="annotation",
            state="in progress",
            assignee_id=10,
            tracks=live_tracks,
            issues=SimpleNamespace(
                filter=lambda **_: SimpleNamespace(prefetch_related=lambda *_: []),
                prefetch_related=lambda *_: SimpleNamespace(all=lambda: []),
            ),
            segment=SimpleNamespace(
                task_id=299,
                frame_count=4,
                start_frame=0,
                stop_frame=3,
                task=SimpleNamespace(
                    id=299,
                    dimension="3d",
                    owner_id=50,
                    assignee_id=None,
                    project=SimpleNamespace(owner_id=1, assignee_id=None),
                ),
            ),
            save=lambda **kw: None,
        )
        ann_req = SimpleNamespace(user=SimpleNamespace(id=10, username="ann", is_superuser=False), data={})
        l1_req = SimpleNamespace(user=SimpleNamespace(id=20, username="l1", is_superuser=False), data={})
        l2_req = SimpleNamespace(user=SimpleNamespace(id=40, username="l2", is_superuser=False), data={})
        dh_req = SimpleNamespace(user=SimpleNamespace(id=50, username="dh", is_superuser=False), data={})

        with tempfile.TemporaryDirectory() as tmp:
            roster_file = str(Path(tmp) / "roster.json")
            thresh_file = str(Path(tmp) / "thresholds.json")
            with override_settings(
                QC_ROLE_ROSTER_FILE=roster_file,
                DEFECT_MATRIX_THRESHOLDS_FILE=thresh_file,
                QC_L1_THRESHOLD_CONFIGURABLE=False,
            ):
                save_job_roster(929, {"annotator_id": 10, "l1_qc_id": 20, "l2_qc_id": 40, "dept_head_id": 50})
                save_job_defect_thresholds(
                    929,
                    {
                        "qc_round_policy": "warn",
                        "annotator_policy": "off",
                        "l1_qc_policy": "warn",
                        "annotator_cuboid_rate": 0.25,
                        "qc_round_cuboid_rates": [0.25, 0.50, 0.50],
                        "annotator_require_all_track_frames": False,
                        "l1_qc_require_all_track_frames": False,
                        "l1_qc_require_all_job_frames": False,
                        "l2_qc_round_cuboid_rates": [0.25, 0.50],
                        "l2_qc_policy": "warn",
                        "dept_head_cuboid_rate": 0.50,
                        "dept_head_policy": "warn",
                    },
                    task_id=299,
                )

                with mock.patch("cvat.apps.iam.permissions.get_iam_context", return_value={"group_name": "user", "org_role": "worker"}), \
                     mock.patch("cvat_ext.snapshots.read_snapshot", return_value=None):
                    # 1. Annotator MUST stay locked at 100% cuboids & track frames with block policy
                    set_job_pipeline_step(929, "annotator", work_state="in progress")
                    st_ann = compute_qc_sampling_status(job, request=ann_req)
                    self.assertFalse(st_ann["l1_configurable"])
                    self.assertEqual(st_ann["policy"], "block")
                    self.assertEqual(st_ann["target_cuboid_rate"], 1.0)
                    self.assertEqual(st_ann["required_cuboids"], 4)
                    self.assertTrue(st_ann["require_all_track_frames"])
                    with self.assertRaises(ValidationError):
                        check_user_can_submit_job(ann_req, job)
                    record_db_cuboid_inspection(929, 1, "annotator", cuboid_keys=["t:1", "t:2", "t:3", "t:4"], frames=[0, 1, 2, 3])
                    check_user_can_submit_job(ann_req, job)

                    # 2. L1 QC (Q1) MUST stay locked at 100% cuboids + 100% job frames with block policy
                    job.stage = "validation"
                    set_job_pipeline_step(929, "l1_qc", work_state="in progress")
                    st_l1 = compute_qc_sampling_status(job, request=l1_req)
                    self.assertFalse(st_l1["l1_configurable"])
                    self.assertEqual(st_l1["policy"], "block")
                    self.assertEqual(st_l1["target_cuboid_rate"], 1.0)
                    self.assertEqual(st_l1["required_cuboids"], 4)
                    self.assertEqual(st_l1["total_frames"], 4)
                    self.assertTrue(st_l1["require_all_job_frames"])
                    with self.assertRaises(ValidationError):
                        check_job_can_be_accepted(job, request=l1_req)

                    # Inspect 4/4 cuboids on only 3/4 frames -> STILL blocked until frame 3 checked!
                    record_db_cuboid_inspection(929, 1, "l1_qc", cuboid_keys=["t:1", "t:2", "t:3", "t:4"], frames=[0, 1, 2])
                    st_l1_partial = compute_qc_sampling_status(job, request=l1_req)
                    self.assertFalse(st_l1_partial["frame_threshold_met"])
                    self.assertFalse(st_l1_partial["threshold_met"])
                    with self.assertRaises(ValidationError):
                        check_job_can_be_accepted(job, request=l1_req)

                    record_db_cuboid_inspection(929, 1, "l1_qc", cuboid_keys=[], frames=[3])
                    check_job_can_be_accepted(job, request=l1_req)

                    # 3. L2 QC and Dept Head remain configurable right now even while QC_L1_THRESHOLD_CONFIGURABLE=False
                    job.stage = "l2_qc"
                    set_job_pipeline_step(929, "l2_qc", work_state="in progress")
                    st_l2 = compute_qc_sampling_status(job, request=l2_req)
                    self.assertEqual(st_l2["policy"], "warn")
                    self.assertEqual(st_l2["target_cuboid_rate"], 0.25)
                    self.assertEqual(st_l2["required_cuboids"], 1)

                    job.stage = "acceptance"
                    set_job_pipeline_step(929, "dept_head", work_state="in progress")
                    st_dh = compute_qc_sampling_status(job, request=dh_req)
                    self.assertEqual(st_dh["policy"], "warn")
                    self.assertEqual(st_dh["target_cuboid_rate"], 0.5)
                    self.assertEqual(st_dh["required_cuboids"], 2)

                    # 4. Future switch: flipping QC_L1_THRESHOLD_CONFIGURABLE=True unlocks Q1 threshold cleanly
                    job.stage = "validation"
                    set_job_pipeline_step(929, "l1_qc", work_state="in progress")
                    with override_settings(QC_L1_THRESHOLD_CONFIGURABLE=True):
                        st_l1_future = compute_qc_sampling_status(job, request=l1_req)
                        self.assertTrue(st_l1_future["l1_configurable"])
                        self.assertEqual(st_l1_future["policy"], "warn")
                        self.assertEqual(st_l1_future["target_cuboid_rate"], 0.25)
                        self.assertEqual(st_l1_future["required_cuboids"], 1)

                    # 5. Global policy='off' (via settings or CVAT_QC_SAMPLING_GATE_POLICY='off')
                    #    short-circuits uninspected annotator & L1 QC even while QC_L1_THRESHOLD_CONFIGURABLE=False
                    uninspected_job = SimpleNamespace(
                        **{**job.__dict__, "id": 930, "stage": "annotation", "state": "in progress"}
                    )
                    save_job_roster(930, {"annotator_id": 10, "l1_qc_id": 20, "l2_qc_id": 40, "dept_head_id": 50})
                    save_job_defect_thresholds(930, {"reset": True}, task_id=299)
                    set_job_pipeline_step(930, "annotator", work_state="in progress")
                    with mock.patch.dict(os.environ, {"CVAT_QC_SAMPLING_GATE_POLICY": "off"}):
                        st_ann_off = compute_qc_sampling_status(uninspected_job, request=ann_req)
                        self.assertEqual(st_ann_off["policy"], "off")
                        self.assertEqual(st_ann_off["required_cuboids"], 0)
                        self.assertFalse(st_ann_off["require_all_track_frames"])
                        self.assertTrue(st_ann_off["passed"])
                        check_user_can_submit_job(ann_req, uninspected_job)

                    uninspected_job.stage = "validation"
                    set_job_pipeline_step(930, "l1_qc", work_state="in progress")
                    with override_settings(QC_SAMPLING_GATE_POLICY="off"):
                        st_l1_off = compute_qc_sampling_status(uninspected_job, request=l1_req)
                        self.assertEqual(st_l1_off["policy"], "off")
                        self.assertEqual(st_l1_off["required_cuboids"], 0)
                        self.assertFalse(st_l1_off["require_all_job_frames"])
                        self.assertTrue(st_l1_off["passed"])
                        check_job_can_be_accepted(uninspected_job, request=l1_req)

                    # 6. VanoHub roster aliases (anno, qc1, qc2, pm / project_manager) normalize cleanly
                    aliased_roster = save_job_roster(
                        931,
                        {"anno": 10, "qc1": 20, "qc2": 40, "pm": 50},
                    )
                    self.assertEqual(
                        aliased_roster,
                        {"annotator_id": 10, "l1_qc_id": 20, "l2_qc_id": 40, "dept_head_id": 50},
                    )

    @override_settings(ISSUE_GATE_ENABLED=True)
    def test_phase4_unclear_visibility_dispute_and_consensus_customer_ruling(self):
        from cvat_ext import views as ext_views
        from cvat_ext.issue_gate import (
            is_issue_disputed_comments,
            validate_issue_params_tags,
        )

        # 1. CLS-UNCL is in SIMPLIFIED_PRIMARY_CODES & configured taxonomy with escalation owner
        self.assertIn("CLS-UNCL", issue_gate.SIMPLIFIED_PRIMARY_CODES)
        cls_uncl = issue_gate.SIMPLIFIED_PRIMARY_CODES["CLS-UNCL"]
        self.assertEqual(cls_uncl.owner, "escalation")
        self.assertEqual(cls_uncl.short_code, "Q")
        self.assertEqual(cls_uncl.target_scope, "point_cloud")
        self.assertEqual(issue_gate.map_code_to_primary_category("CLS-UNCL"), "E2")

        # 2. Visibility & unclear_aspect [PARAMS:...] validation
        for vis in ("context_image", "lidar", "both"):
            validate_issue_params_tags(f"[EXI-MISS][major] Missing car [PARAMS:visibility={vis}]")
        for aspect in ("class", "attribute", "both"):
            validate_issue_params_tags(
                f"[CLS-UNCL][major] Unclear [PARAMS:sub_code=CLS-UNCL;unclear_aspect={aspect}]"
            )
        with self.assertRaises(ValidationError):
            validate_issue_params_tags("[EXI-MISS][major] Missing [PARAMS:visibility=radar]")
        with self.assertRaises(ValidationError):
            validate_issue_params_tags("[CLS-UNCL][major] Unclear [PARAMS:unclear_aspect=pose]")

        # 3. Annotator may create CLS-UNCL & CLS-UNK (direct or E2/E4 sub_code), NOT EXI-MISS
        job = SimpleNamespace(
            id=515,
            stage="annotation",
            state="in progress",
            assignee_id=10,
            segment=SimpleNamespace(
                task_id=51,
                task=SimpleNamespace(
                    id=51,
                    dimension="3d",
                    owner_id=31,
                    assignee_id=21,
                    project=SimpleNamespace(owner_id=1, assignee_id=None),
                ),
            ),
        )
        ann_req = SimpleNamespace(user=SimpleNamespace(id=10, username="ann", is_superuser=False))
        l1_req = SimpleNamespace(user=SimpleNamespace(id=21, username="l1", is_superuser=False))
        tl_req = SimpleNamespace(user=SimpleNamespace(id=50, username="tl", is_superuser=False))
        l2_req = SimpleNamespace(user=SimpleNamespace(id=31, username="l2", is_superuser=False))

        def _fake_iam(req, _obj):
            if req.user.id == 50:
                return {"group_name": "user", "org_role": "supervisor"}
            return {"group_name": "user", "org_role": "worker"}

        with mock.patch("cvat.apps.iam.permissions.get_iam_context", side_effect=_fake_iam):
            for allowed_msg in (
                "[CLS-UNCL][major] Unclear [PARAMS:unclear_aspect=both]",
                "[E2][major] Unclear class [PARAMS:sub_code=CLS-UNCL;unclear_aspect=class]",
                "[E4][major] Unclear attr [PARAMS:sub_code=CLS-UNCL;unclear_aspect=attribute]",
            ):
                check_user_can_create_issue(ann_req, job, message=allowed_msg)

            with self.assertRaises(PermissionDenied):
                check_user_can_create_issue(
                    ann_req,
                    job,
                    message="[EXI-MISS][major] Missing [PARAMS:sub_code=EXI-MISS;visibility=both]",
                )
            check_user_can_create_issue(
                l1_req,
                job,
                message="[EXI-MISS][major] Missing [PARAMS:sub_code=EXI-MISS;visibility=context_image]",
            )

            # 4. CLS-UNCL does NOT block annotator submission, DOES hold acceptance until TL/L2/DH adjudicates
            tax = {**TAXONOMY, **issue_gate.SIMPLIFIED_PRIMARY_CODES}
            uncl_open = OpenIssue(
                id=71,
                frame=2,
                message="[CLS-UNCL][major] Unclear [PARAMS:unclear_aspect=both]",
                addressed=False,
            )
            blocking = find_blocking_issues([uncl_open], tax)
            self.assertEqual(
                [(b.issue.id, b.reason, b.code) for b in blocking],
                [(71, BlockReason.HOLD, "CLS-UNCL")],
            )

            uncl_issue_obj = SimpleNamespace(
                id=71,
                job_id=515,
                job=job,
                frame=2,
                owner_id=10,
                assignee_id=None,
                resolved=False,
                position=None,
                comments=SimpleNamespace(
                    order_by=lambda *_: SimpleNamespace(
                        first=lambda: SimpleNamespace(
                            id=1, message="[CLS-UNCL][major] Unclear [PARAMS:unclear_aspect=both]"
                        ),
                        all=lambda: [
                            SimpleNamespace(
                                id=1, message="[CLS-UNCL][major] Unclear [PARAMS:unclear_aspect=both]"
                            )
                        ],
                    ),
                    all=lambda: [
                        SimpleNamespace(
                            id=1, message="[CLS-UNCL][major] Unclear [PARAMS:unclear_aspect=both]"
                        )
                    ],
                ),
            )
            job_with_uncl = SimpleNamespace(
                **{
                    **job.__dict__,
                    "issues": SimpleNamespace(
                        filter=lambda **_: SimpleNamespace(
                            prefetch_related=lambda *_: [uncl_issue_obj]
                        )
                    ),
                }
            )
            with mock.patch.object(issue_gate, "get_configured_taxonomy", return_value=tax):
                check_user_can_submit_job(ann_req, job_with_uncl)
                with self.assertRaises(ValidationError):
                    check_job_can_be_accepted(job_with_uncl, request=l2_req)
                with self.assertRaises(PermissionDenied):
                    check_user_can_change_issue_resolution(ann_req, uncl_issue_obj)
                check_user_can_change_issue_resolution(l1_req, uncl_issue_obj)
                check_user_can_change_issue_resolution(tl_req, uncl_issue_obj)
                check_user_can_change_issue_resolution(l2_req, uncl_issue_obj)

            # 5. Dispute preserved across [UNCLEAR] and cleared by [REOPENED]
            dispute_then_unclear = [
                SimpleNamespace(id=1, message="[E2][major] Wrong class"),
                SimpleNamespace(id=2, message="[ADDRESSED] Dispute: clearly a van in image"),
                SimpleNamespace(id=3, message="[UNCLEAR] Escalated to TL for consensus"),
            ]
            self.assertTrue(is_issue_disputed_comments(dispute_then_unclear))
            self.assertFalse(
                is_issue_disputed_comments(
                    dispute_then_unclear + [SimpleNamespace(id=4, message="[REOPENED] Still wrong")]
                )
            )

            # 6. Empty dispute reason rejected; resolve_consensus & resolve_customer gated to TL/L2/DH
            stored_comments = [
                SimpleNamespace(id=1, message="[E2][major] Wrong class"),
            ]

            class _FakeIssueObj:
                id = 88
                job_id = 515
                frame = 0
                owner_id = 21
                assignee_id = None
                position = None
                resolved = False

                def save(self, update_fields=None):
                    pass

            fake_issue = _FakeIssueObj()
            fake_issue.job = job
            fake_issue.comments = SimpleNamespace(
                order_by=lambda *_: SimpleNamespace(
                    first=lambda: stored_comments[0],
                    all=lambda: list(stored_comments),
                ),
                all=lambda: list(stored_comments),
            )

            def _create_comment(issue, owner, message):
                c = SimpleNamespace(
                    id=len(stored_comments) + 1,
                    issue=issue,
                    owner=owner,
                    owner_id=owner.id,
                    message=message,
                )
                stored_comments.append(c)
                return c

            fake_qs = mock.MagicMock()
            fake_qs.select_related.return_value.filter.return_value.first.return_value = fake_issue

            with tempfile.TemporaryDirectory() as tmp_ev, override_settings(DATA_ROOT=tmp_ev), mock.patch.object(
                ext_views.transaction, "atomic", return_value=mock.MagicMock()
            ), mock.patch.object(
                ext_views.models.Issue.objects, "select_for_update", return_value=fake_qs
            ), mock.patch.object(
                ext_views, "_check_issue_update_access"
            ), mock.patch.object(
                ext_views.models.Comment.objects, "create", side_effect=_create_comment
            ), mock.patch.object(
                ext_views, "CommentReadSerializer", side_effect=lambda c, context=None: SimpleNamespace(data={"id": c.id, "message": c.message})
            ), mock.patch.object(
                issue_gate, "get_issue_category_info", return_value={
                    "category": "human_qc",
                    "source": "manual",
                    "is_dismissed_fp": False,
                    "dismissed_by": None,
                    "dismiss_reason": "",
                    "dismissed_at": None,
                }
            ):
                # Empty dispute reason fails with ValidationError
                with self.assertRaises(ValidationError) as ctx_disp:
                    ext_views.IssueQcTransitionView().post(
                        SimpleNamespace(
                            user=ann_req.user,
                            data={"transition": "addressed", "detail": "Dispute:"},
                        ),
                        88,
                    )
                self.assertIn("dispute reason", str(ctx_disp.exception).lower())

                # Non-empty dispute succeeds
                resp_disp = ext_views.IssueQcTransitionView().post(
                    SimpleNamespace(
                        user=ann_req.user,
                        data={"transition": "addressed", "detail": "Dispute: occluded in lidar"},
                    ),
                    88,
                )
                self.assertEqual(resp_disp.data["resolution_status"], "addressed")

                # L1 QC escalates via unclear -> dispute remains active!
                ext_views.IssueQcTransitionView().post(
                    SimpleNamespace(
                        user=l1_req.user,
                        data={"transition": "unclear", "detail": "Escalating dispute to TL"},
                    ),
                    88,
                )
                self.assertTrue(is_issue_disputed_comments(stored_comments))

                # Annotator CANNOT resolve_consensus or resolve_customer
                for tr_name in ("resolve_consensus", "resolve_customer"):
                    with self.assertRaises(PermissionDenied):
                        ext_views.IssueQcTransitionView().post(
                            SimpleNamespace(
                                user=ann_req.user,
                                data={"transition": tr_name, "detail": "attempt"},
                            ),
                            88,
                        )

                # L1 QC (merged Team Lead) CAN resolve_consensus -> writes [RESOLVED][BASIS:consensus], NOT [NOT-AN-ISSUE]
                resp_cons = ext_views.IssueQcTransitionView().post(
                    SimpleNamespace(
                        user=l1_req.user,
                        data={"transition": "resolve_consensus", "detail": "Agreed in calibration sync"},
                    ),
                    88,
                )
                self.assertTrue(fake_issue.resolved)
                self.assertEqual(resp_cons.data["resolution_status"], "resolved")
                self.assertEqual(resp_cons.data["resolution_basis"], "consensus")
                self.assertIn("[RESOLVED][BASIS:consensus]", stored_comments[-1].message)
                self.assertNotIn("[NOT-AN-ISSUE]", stored_comments[-1].message)

                # Reopen then L2 QC resolves via resolve_customer -> [RESOLVED][BASIS:customer]
                fake_issue.resolved = False
                stored_comments.append(
                    SimpleNamespace(id=len(stored_comments) + 1, message="[REOPENED]")
                )
                resp_cust = ext_views.IssueQcTransitionView().post(
                    SimpleNamespace(
                        user=l2_req.user,
                        data={"transition": "resolve_customer", "detail": "Customer spec v2"},
                    ),
                    88,
                )
                self.assertTrue(fake_issue.resolved)
                self.assertEqual(resp_cust.data["resolution_basis"], "customer")
                self.assertIn("[RESOLVED][BASIS:customer]", stored_comments[-1].message)

    def test_ensure_l2_qc_stage_installed_extends_stage_choice_and_acceptance_predicate(self):
        from enum import Enum
        from cvat_ext.apps import L2_QC_STAGE, ensure_l2_qc_stage_installed
        from cvat_ext.issue_gate import is_job_acceptance

        class FakeStageChoice(str, Enum):
            ANNOTATION = "annotation"
            VALIDATION = "validation"
            ACCEPTANCE = "acceptance"

            @classmethod
            def choices(cls):
                return tuple((x.value, x.name) for x in cls)

        fake_stage_field = SimpleNamespace(choices=list(FakeStageChoice.choices()))
        fake_job_cls = SimpleNamespace(
            _meta=SimpleNamespace(get_field=lambda name: fake_stage_field if name == "stage" else None)
        )
        fake_engine_models = SimpleNamespace(StageChoice=FakeStageChoice, Job=fake_job_cls)

        installed_cls = ensure_l2_qc_stage_installed(fake_engine_models)
        # Idempotent second call returns identical enum class without duplicating choices
        self.assertIs(ensure_l2_qc_stage_installed(fake_engine_models), installed_cls)
        self.assertEqual(installed_cls.L2_QC.value, L2_QC_STAGE)
        self.assertEqual(str(installed_cls("l2_qc").value), "l2_qc")
        self.assertIn(("l2_qc", "L2_QC"), installed_cls.choices())
        self.assertEqual(len([c for c in fake_stage_field.choices if c[0] == "l2_qc"]), 1)

        self.assertTrue(
            is_job_acceptance(
                old_stage="validation",
                old_state="in progress",
                new_stage="l2_qc",
                new_state="new",
            )
        )
        self.assertTrue(
            is_job_acceptance(
                old_stage="l2_qc",
                old_state="in progress",
                new_stage="acceptance",
                new_state="new",
            )
        )

    def test_migration_0002_merges_team_lead_into_l1_qc(self):
        import importlib
        import sqlite3
        from django.db import models as dj_models

        mig_mod = importlib.import_module("cvat_ext.migrations.0002_merge_team_lead_into_l1_qc")

        conn = sqlite3.connect(":memory:")
        conn.executescript(
            """
            CREATE TABLE task_roster (id INTEGER PRIMARY KEY, l1_qc_id INTEGER, team_lead_id INTEGER);
            CREATE TABLE job_pipeline (
                id INTEGER PRIMARY KEY,
                l1_qc_id INTEGER,
                team_lead_id INTEGER,
                pipeline_step TEXT,
                rejection_from_step TEXT
            );
            INSERT INTO task_roster VALUES (1, NULL, 101), (2, 102, 101), (3, NULL, NULL);
            INSERT INTO job_pipeline VALUES
                (10, NULL, 201, 'team_lead', 'team_lead'),
                (11, 202, 201, 'l2_qc', 'dept_head');
            """
        )

        class SqliteModelProxy:
            def __init__(self, table: str):
                self._table = table

            def filter(self, **conds):
                table = self._table

                class _QS:
                    def update(self, **updates):
                        where_parts = []
                        params = []
                        for k, v in conds.items():
                            if k.endswith("__isnull"):
                                col = k[: -len("__isnull")]
                                where_parts.append(f"{col} IS {'NULL' if v else 'NOT NULL'}")
                            else:
                                where_parts.append(f"{k} = ?")
                                params.append(v)
                        set_parts = []
                        set_params = []
                        for k, v in updates.items():
                            if isinstance(v, dj_models.F):
                                set_parts.append(f"{k} = {v.name}")
                            else:
                                set_parts.append(f"{k} = ?")
                                set_params.append(v)
                        sql = f"UPDATE {table} SET {', '.join(set_parts)} WHERE {' AND '.join(where_parts)}"
                        conn.execute(sql, [*set_params, *params])

                return _QS()

        fake_apps = SimpleNamespace(
            get_model=lambda _app, model_name: SimpleNamespace(
                objects=SqliteModelProxy("task_roster" if model_name == "TaskRoster" else "job_pipeline")
            )
        )
        mig_mod._migrate_team_lead_into_l1_qc(fake_apps, None)

        rosters = conn.execute("SELECT id, l1_qc_id FROM task_roster ORDER BY id").fetchall()
        self.assertEqual(rosters, [(1, 101), (2, 102), (3, None)])

        jobs = conn.execute(
            "SELECT id, l1_qc_id, pipeline_step, rejection_from_step FROM job_pipeline ORDER BY id"
        ).fetchall()
        self.assertEqual(
            jobs,
            [
                (10, 201, "l1_qc", "l1_qc"),
                (11, 202, "l2_qc", "dept_head"),
            ],
        )
        conn.close()


class HierarchicalAccountabilityAndFullTrackTest(unittest.TestCase):
    def test_minor_defect_requires_annotator_fix_and_allows_addressed_or_disputed_or_dismissed(self):
        from cvat_ext import views as ext_views
        from cvat_ext.job_roster import clear_roster_cache, save_job_roster, set_job_pipeline_step

        class FakeCommentMgr:
            def __init__(self, items):
                self._items = list(items)

            def order_by(self, *_args):
                return self

            def first(self):
                return self._items[0] if self._items else None

            def all(self):
                return list(self._items)

        def _make_minor_issue(comments_list):
            job = SimpleNamespace(
                id=777,
                stage="validation",
                state="in progress",
                status="validation",
                assignee_id=20,
                segment=SimpleNamespace(task_id=77, task=SimpleNamespace(id=77, dimension="3d")),
            )
            return SimpleNamespace(
                id=7771,
                job_id=777,
                job=job,
                owner_id=20,
                assignee_id=10,
                frame=0,
                position=[0.0] * 10 + [101.0] + [0.0] * 5,
                resolved=False,
                comments=FakeCommentMgr(comments_list),
                save=mock.Mock(),
            )

        open_minor = _make_minor_issue([SimpleNamespace(id=1, message="[GEO-SIZE][minor] Small offset")])
        with self.assertRaises(ValidationError):
            issue_gate.check_minor_defect_requires_annotator_fix(open_minor, "qc_fixed")
        with self.assertRaises(ValidationError):
            issue_gate.check_minor_defect_requires_annotator_fix(open_minor, "resolve")

        addressed_minor = _make_minor_issue([
            SimpleNamespace(id=1, message="[GEO-SIZE][minor] Small offset"),
            SimpleNamespace(id=2, message="[ADDRESSED] Fixed across track"),
        ])
        issue_gate.check_minor_defect_requires_annotator_fix(addressed_minor, "resolve")
        with self.assertRaises(ValidationError):
            issue_gate.check_minor_defect_requires_annotator_fix(addressed_minor, "qc_fixed")

        disputed_minor = _make_minor_issue([
            SimpleNamespace(id=1, message="[GEO-SIZE][minor] Small offset"),
            SimpleNamespace(id=2, message="[ADDRESSED] Dispute: Box matches lidar"),
        ])
        issue_gate.check_minor_defect_requires_annotator_fix(disputed_minor, "resolve")

        clear_roster_cache()
        with tempfile.TemporaryDirectory() as tmp:
            roster_file = str(Path(tmp) / "roster.json")
            with override_settings(QC_ROLE_ROSTER_FILE=roster_file, ISSUE_GATE_ENABLED=True):
                save_job_roster(777, {"annotator_id": 10, "l1_qc_id": 20, "l2_qc_id": 40, "dept_head_id": 50})
                set_job_pipeline_step(777, "l1_qc", work_state="in progress")

                class FakeIssueQs:
                    def __init__(self, target):
                        self._target = target

                    def select_related(self, *_a):
                        return self

                    def filter(self, **_kw):
                        return self

                    def first(self):
                        return self._target

                import contextlib
                trans_view = ext_views.IssueQcTransitionView()
                req_l1 = SimpleNamespace(user=SimpleNamespace(id=20, username="l1", is_superuser=False))
                with mock.patch.object(ext_views.transaction, "atomic", contextlib.nullcontext), \
                        mock.patch.object(ext_views.models.Issue.objects, "select_for_update", return_value=FakeIssueQs(open_minor)), \
                        mock.patch.object(ext_views, "_check_issue_update_access"), \
                        mock.patch.object(ext_views.models.Comment.objects, "create", side_effect=lambda **kw: SimpleNamespace(id=99, message=kw["message"])), \
                        mock.patch.object(ext_views, "CommentReadSerializer", side_effect=lambda obj, **_kw: SimpleNamespace(data={"id": obj.id, "message": obj.message})), \
                        mock.patch.object(ext_views, "append_qc_event"):
                    # Open minor rejects qc_fixed and resolve with ValidationError
                    for bad_tr in ("qc_fixed", "resolve"):
                        with self.assertRaises(ValidationError):
                            trans_view.post(
                                SimpleNamespace(user=req_l1.user, data={"transition": bad_tr}),
                                open_minor.id,
                            )
                    # not_an_issue (dismiss) still succeeds on minor
                    resp = trans_view.post(
                        SimpleNamespace(user=req_l1.user, data={"transition": "not_an_issue"}),
                        open_minor.id,
                    )
                    self.assertTrue(resp.data["resolved"])
        clear_roster_cache()

    def test_admin_rostered_as_reviewer_resolves_to_rostered_slot(self):
        # Regression: admins/owners rostered as L1/L2 QC were silently promoted to dept_head,
        # so the UI hid reviewer actions and QC could not open issues.
        roster = {"annotator_id": 10, "l1_qc_id": 1, "l2_qc_id": 2, "dept_head_id": 3}
        for uid, expected in ((1, "l1_qc"), (2, "l2_qc"), (3, "dept_head"), (99, "dept_head")):
            with self.subTest(uid=uid):
                role = issue_gate._resolve_qc_role_from_parts(
                    user_id=uid,
                    privilege="admin",
                    org_role=None,
                    roles=_roles("validation", job_assignee=1),
                    roster=roster,
                )
                self.assertEqual(role, expected)

    def test_annotator_id_precedence_when_supervisor_rostered_on_job(self):
        # User 20 has org_role='supervisor' (default L1 QC), but is explicitly rostered as annotator_id
        # on a job that already has another explicit supervisor (l1_qc_id=30).
        role = issue_gate._resolve_qc_role_from_parts(
            user_id=20,
            privilege="user",
            org_role="supervisor",
            roles=_roles("annotation", job_assignee=20),
            roster={"annotator_id": 20, "l1_qc_id": 30, "l2_qc_id": None, "dept_head_id": None},
        )
        self.assertEqual(role, "annotator")

    def test_recall_from_annotator_transitions_to_reviewer_tier_and_captures_s1(self):
        from cvat_ext.views import JobQcStageTransitionView
        from cvat_ext.apps import _OLD_JOB_STAGE_STATE_ATTR, _capture_job_lifecycle_snapshot
        from cvat_ext.job_roster import clear_roster_cache, get_job_pipeline_step, save_job_roster, set_job_pipeline_step
        import contextlib

        clear_roster_cache()
        job = SimpleNamespace(
            id=888,
            stage="annotation",
            state="in progress",
            status="annotation",
            assignee_id=10,
            segment=SimpleNamespace(task_id=88, task=SimpleNamespace(id=88, dimension="3d")),
            save=mock.Mock(),
            issues=SimpleNamespace(
                select_related=lambda *_: SimpleNamespace(
                    prefetch_related=lambda *_: SimpleNamespace(all=lambda: [])
                )
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            roster_file = str(Path(tmp) / "roster.json")
            with override_settings(QC_ROLE_ROSTER_FILE=roster_file, ISSUE_GATE_ENABLED=True):
                save_job_roster(888, {"annotator_id": 10, "l1_qc_id": 20, "l2_qc_id": 40, "dept_head_id": 50})
                set_job_pipeline_step(888, "annotator", work_state="in progress")
                view = JobQcStageTransitionView()

                # L2 QC pulls job from Annotator -> goes to l2_qc step in progress
                with mock.patch("cvat_ext.views.transaction.atomic", contextlib.nullcontext), \
                        mock.patch("cvat_ext.views._get_authorized_job", return_value=job), \
                        mock.patch("cvat_ext.views.resolve_user_qc_role", return_value="l2_qc"), \
                        mock.patch("cvat_ext.views.append_qc_event"):
                    resp = view.post(
                        SimpleNamespace(user=SimpleNamespace(id=40, username="l2"), data={"action": "recall_from_annotator"}),
                        888,
                    )
                self.assertEqual(resp.data["pipeline_step"], "l2_qc")
                self.assertEqual(get_job_pipeline_step(job), "l2_qc")
                self.assertEqual(job.assignee_id, 40)

                # Verify _capture_job_lifecycle_snapshot captures S1 on recall_from_annotator
                setattr(job, _OLD_JOB_STAGE_STATE_ATTR, ("annotation", "in progress"))
                with mock.patch("cvat_ext.snapshots.capture_safely") as snap_mock, \
                        mock.patch("cvat_ext.snapshots.read_snapshot", return_value=None):
                    _capture_job_lifecycle_snapshot(sender=None, instance=job)
                    snap_mock.assert_called_once()
                    self.assertEqual(snap_mock.call_args.args[:2], (job, "S1"))
                    self.assertEqual(snap_mock.call_args.kwargs.get("trigger"), "recall_from_annotator")
        clear_roster_cache()

    def test_compute_defect_analytics_full_track_propagation(self):
        # 1 track (id=501) spanning 10 frames has 1 defect at frame 3 -> defective_tracks=1, defective_cuboid_frames=10
        fake_job = SimpleNamespace(
            id=901,
            segment=SimpleNamespace(start_frame=0, stop_frame=9, frame_count=10, task=SimpleNamespace(data=None)),
        )
        pos_501 = [1.0, 2.0, 0.5, 0, 0, 0, 4.0, 2.0, 1.5, 0.0, 502.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        fake_issue = SimpleNamespace(
            id=1,
            job_id=901,
            frame=3,
            resolved=False,
            position=pos_501,
            comments=SimpleNamespace(
                all=lambda: [SimpleNamespace(id=1, message="[GEO-SIZE][minor] Box offset [FRAMES:3-3] [PARAMS:sub_code=GEO-SIZE]")]
            ),
        )
        fake_issue_qs = mock.MagicMock()
        fake_issue_qs.aggregate.return_value = {"total": 1, "latest": None}
        fake_issue_qs.prefetch_related.return_value = [fake_issue]

        with mock.patch("cvat.apps.engine.models.Issue.objects.filter", return_value=fake_issue_qs), \
             mock.patch("cvat.apps.engine.models.Comment.objects.filter") as c_flt, \
             mock.patch("cvat.apps.engine.models.Job.objects.filter") as j_flt, \
             mock.patch("cvat.apps.engine.models.LabeledTrack.objects.filter") as t_flt, \
             mock.patch("cvat.apps.engine.models.LabeledShape.objects.filter") as s_flt, \
             mock.patch("cvat.apps.engine.models.TrackedShape.objects.filter") as ts_flt, \
             mock.patch("django.core.cache.cache", SimpleNamespace(get=lambda *_: None, set=lambda *a, **kw: None)):
            c_flt.return_value.aggregate.return_value = {"total": 1, "latest": None}
            j_flt.return_value.select_related.return_value = [fake_job]
            t_flt.return_value.values_list.return_value = [501]
            s_flt.return_value.count.return_value = 0
            ts_flt.return_value.values_list.return_value.order_by.return_value = [(501, 901, 0, False)]

            analytics = issue_gate.compute_defect_analytics(job_ids=[901], scope={"job_id": 901}, taxonomy=TAXONOMY)

        self.assertEqual(analytics["total_tracks"], 1)
        self.assertEqual(analytics["total_cuboid_frames"], 10)
        self.assertEqual(analytics["rates"]["defective_tracks"], 1)
        self.assertEqual(analytics["rates"]["defective_cuboid_frames"], 10)
        self.assertEqual(analytics["rates"]["cuboid_frame_defect_rate"], 1.0)


