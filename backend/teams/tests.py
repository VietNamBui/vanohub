from unittest.mock import patch

from django.db import IntegrityError
from django.test import TestCase

from accounts.models import Role
from accounts.testing import ProjectFixture
from projects.models import Announcement

from .models import Team, TeamMember


class TeamTests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        self.team_a = Team.objects.create(project=self.f.project, name="A")
        self.team_b = Team.objects.create(project=self.f.project, name="B")

    def test_qc2_only_cannot_manage_teams(self):
        self.assertEqual(self.f.client(self.f.qc2).get(self.f.url("teams/")).status_code, 403)


class TeamDeleteTests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.team = Team.objects.create(project=self.f.project, name="T-del")
        TeamMember.objects.create(team=self.team, user=self.f.ann1)
        Announcement.objects.create(project=self.f.project, target_team=self.team, content="chi cho team")

    def test_pm_deletes_team_members_become_unassigned(self):
        response = self.f.client(self.f.pm).delete(self.f.url(f"teams/{self.team.id}/"))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Team.objects.filter(pk=self.team.pk).exists())
        self.assertFalse(TeamMember.objects.filter(user=self.f.ann1).exists())
        self.assertIn("annotator", self.f.ann1.get_project_roles(self.f.project))
        self.assertFalse(Announcement.objects.exists())  # không để thông báo riêng lộ ra cả dự án

    def test_qc2_only_cannot_delete(self):
        response = self.f.client(self.f.qc2).delete(self.f.url(f"teams/{self.team.id}/"))
        self.assertIn(response.status_code, (403, 404))


class TeamRolesInPayloadTests(TestCase):
    def test_team_members_include_project_roles(self):
        f = ProjectFixture()
        team = Team.objects.create(project=f.project, name="R")
        TeamMember.objects.create(team=team, user=f.ann1)
        TeamMember.objects.create(team=team, user=f.qc1)
        data = f.client(f.pm).get(f.url(f"teams/{team.id}/")).data
        roles = {m["user"]["username"]: m["roles"] for m in data["members"]}
        self.assertEqual(roles, {f.ann1.username: [Role.ANNOTATOR], f.qc1.username: [Role.QC1]})


class TeamConcurrencyAndIntegrityTests(TestCase):
    def setUp(self):
        self.f = ProjectFixture()
        self.pm = self.f.client(self.f.pm)
        self.team_a = Team.objects.create(project=self.f.project, name="Team A")
        self.team_b = Team.objects.create(project=self.f.project, name="Team B")

    def test_duplicate_team_integrity_error_returns_400(self):
        with patch.object(Team, "save", side_effect=IntegrityError("unique_team_name_per_project")):
            res = self.pm.post(self.f.url("teams/"), {"name": "Team Race"}, format="json")
            self.assertEqual(res.status_code, 400)

        with patch.object(Team, "save", side_effect=IntegrityError("unique_team_name_per_project")):
            upd = self.pm.patch(self.f.url(f"teams/{self.team_a.id}/"), {"name": "Team Race"}, format="json")
            self.assertEqual(upd.status_code, 400)
