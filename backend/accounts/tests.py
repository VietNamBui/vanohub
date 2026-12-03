from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient, APITestCase
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from projects.models import Project

from . import credentials
from .models import Role, RoleAssignment, User, expand_roles


class ExpandRolesTests(TestCase):
    def test_pm_implies_qc2(self):
        self.assertEqual(expand_roles([Role.PROJECT_MANAGER]), {Role.PROJECT_MANAGER, Role.QC2})

    def test_qc2_does_not_imply_pm(self):
        self.assertEqual(expand_roles([Role.QC2]), {Role.QC2})

    def test_only_four_roles_remain(self):
        self.assertEqual(set(Role.values), {"project_manager", "qc2", "qc1", "annotator"})


class RoleAssignmentConstraintTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("alice", password="pw")
        self.project = Project.objects.create(name="P1")

    def test_project_role_requires_project(self):
        missing_project: Any = None
        with self.assertRaises(IntegrityError):
            RoleAssignment.objects.create(user=self.user, role=Role.PROJECT_MANAGER, project=missing_project)

    def test_same_role_same_project_is_rejected(self):
        RoleAssignment.objects.create(user=self.user, role=Role.QC2, project=self.project)
        with self.assertRaises(IntegrityError):
            RoleAssignment.objects.create(user=self.user, role=Role.QC2, project=self.project)


class AuthApiTests(APITestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user("bob", password="secret-pw")
        self.project = Project.objects.create(name="P1")
        RoleAssignment.objects.create(user=self.user, role=Role.PROJECT_MANAGER, project=self.project)

    def test_login_returns_tokens_and_me_works_with_bearer(self):
        response = self.client.post(
            reverse("token_obtain_pair"), {"username": "bob", "password": "secret-pw"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.data)
        self.assertIn("refresh", response.data)

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        me = self.client.get(reverse("me"))
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.data["username"], "bob")
        self.assertEqual(me.data["role_assignments"][0]["role"], Role.PROJECT_MANAGER)

    def test_wrong_password_is_rejected(self):
        response = self.client.post(
            reverse("token_obtain_pair"), {"username": "bob", "password": "wrong"}, format="json"
        )
        self.assertEqual(response.status_code, 401)

    def test_me_requires_authentication(self):
        self.assertEqual(self.client.get(reverse("me")).status_code, 401)


class CredentialRotationTests(TestCase):
    def test_legacy_secret_key_fallback_and_key_rotation(self):
        legacy_token = credentials.encrypt("TempPass1")

        with override_settings(
            CREDENTIAL_ENCRYPTION_KEYS=["rotation-key-v2"],
            CREDENTIAL_LEGACY_SECRET_KEY_FALLBACK=True,
        ):
            self.assertEqual(credentials.decrypt(legacy_token), "TempPass1")
            rotated_token = credentials.encrypt("TempPass2")
            self.assertEqual(credentials.decrypt(rotated_token), "TempPass2")

        with override_settings(
            CREDENTIAL_ENCRYPTION_KEYS=["rotation-key-v2"],
            CREDENTIAL_LEGACY_SECRET_KEY_FALLBACK=False,
        ):
            self.assertIsNone(credentials.decrypt(legacy_token))
            self.assertEqual(credentials.decrypt(rotated_token), "TempPass2")

        # Rotating from v1 -> [v2, v1] still decrypts v1 tokens while encrypting with v2.
        with override_settings(CREDENTIAL_ENCRYPTION_KEYS=["key-v1"], CREDENTIAL_LEGACY_SECRET_KEY_FALLBACK=False):
            v1_token = credentials.encrypt("PassV1")
        with override_settings(
            CREDENTIAL_ENCRYPTION_KEYS=["key-v2", "key-v1"],
            CREDENTIAL_LEGACY_SECRET_KEY_FALLBACK=False,
        ):
            self.assertEqual(credentials.decrypt(v1_token), "PassV1")
            v2_token = credentials.encrypt("PassV2")
            self.assertEqual(credentials.decrypt(v2_token), "PassV2")
        with override_settings(CREDENTIAL_ENCRYPTION_KEYS=["key-v1"], CREDENTIAL_LEGACY_SECRET_KEY_FALLBACK=False):
            self.assertIsNone(credentials.decrypt(v2_token))

    def test_decrypt_handles_invalid_and_empty_inputs(self):
        self.assertIsNone(credentials.decrypt("not-a-valid-token"))
        self.assertIsNone(credentials.decrypt(""))
        self.assertIsNone(credentials.decrypt(None))


class TokenRevocationAndThrottlingTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client = APIClient()
        self.user = User.objects.create_user("tokuser", password="OldPassword-2026!")
        self.project = Project.objects.create(name="AuthProj")
        RoleAssignment.objects.create(user=self.user, role=Role.ANNOTATOR, project=self.project)

    def _login(self, password="OldPassword-2026!"):
        res = self.client.post(
            reverse("token_obtain_pair"), {"username": "tokuser", "password": password}, format="json"
        )
        self.assertEqual(res.status_code, 200, res.data)
        return res.data["access"], res.data["refresh"]

    def test_login_embeds_tv_and_logout_revokes_access_and_refresh(self):
        access, refresh = self._login()
        self.assertEqual(AccessToken(access)["tv"], 1)
        self.assertEqual(RefreshToken(refresh)["tv"], 1)

        refresh_res = self.client.post(reverse("token_refresh"), {"refresh": refresh}, format="json")
        self.assertEqual(refresh_res.status_code, 200)
        refreshed_access = refresh_res.data["access"]
        self.assertEqual(AccessToken(refreshed_access)["tv"], 1)

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        self.assertEqual(self.client.get(reverse("me")).status_code, 200)

        logout_res = self.client.post(reverse("logout"))
        self.assertEqual(logout_res.status_code, 204)
        self.user.refresh_from_db()
        self.assertEqual(self.user.token_version, 2)

        # Both original and refreshed access tokens + refresh token are now revoked.
        self.assertEqual(self.client.get(reverse("me")).status_code, 401)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {refreshed_access}")
        self.assertEqual(self.client.get(reverse("me")).status_code, 401)
        self.client.credentials()
        self.assertEqual(
            self.client.post(reverse("token_refresh"), {"refresh": refresh}, format="json").status_code, 401
        )

        new_access, _ = self._login()
        self.assertEqual(AccessToken(new_access)["tv"], 2)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {new_access}")
        self.assertEqual(self.client.get(reverse("me")).status_code, 200)

    def test_tokens_without_tv_claim_are_rejected(self):
        raw_refresh = RefreshToken.for_user(self.user)
        raw_access = AccessToken.for_user(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw_access}")
        self.assertEqual(self.client.get(reverse("me")).status_code, 401)
        self.client.credentials()
        self.assertEqual(
            self.client.post(reverse("token_refresh"), {"refresh": str(raw_refresh)}, format="json").status_code, 401
        )

    def test_change_password_clears_initial_password_and_revokes_tokens(self):
        temp = credentials.set_initial_password(self.user)
        self.user.save()
        access, refresh = self._login(password=temp)

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        res = self.client.post(
            reverse("change-password"),
            {"current_password": temp, "new_password": "BrandNewPassword-2026!"},
            format="json",
        )
        self.assertEqual(res.status_code, 204, res.data)
        self.user.refresh_from_db()
        self.assertEqual(self.user.initial_password_encrypted, "")
        self.assertEqual(self.user.token_version, 2)

        self.assertEqual(self.client.get(reverse("me")).status_code, 401)
        self.client.credentials()
        self.assertEqual(
            self.client.post(reverse("token_refresh"), {"refresh": refresh}, format="json").status_code, 401
        )

        new_access, _ = self._login(password="BrandNewPassword-2026!")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {new_access}")
        self.assertEqual(self.client.get(reverse("me")).status_code, 200)

    def test_login_throttling_returns_429(self):
        with override_settings(
            REST_FRAMEWORK={
                **settings.REST_FRAMEWORK,
                "DEFAULT_THROTTLE_RATES": {
                    **settings.REST_FRAMEWORK.get("DEFAULT_THROTTLE_RATES", {}),
                    "auth_login": "2/minute",
                },
            }
        ):
            for _ in range(2):
                r = self.client.post(
                    reverse("token_obtain_pair"), {"username": "tokuser", "password": "wrong"}, format="json"
                )
                self.assertEqual(r.status_code, 401)
            throttled = self.client.post(
                reverse("token_obtain_pair"), {"username": "tokuser", "password": "wrong"}, format="json"
            )
            self.assertEqual(throttled.status_code, 429)

    def test_password_change_throttling_returns_429(self):
        self.client.force_authenticate(self.user)
        with override_settings(
            REST_FRAMEWORK={
                **settings.REST_FRAMEWORK,
                "DEFAULT_THROTTLE_RATES": {
                    **settings.REST_FRAMEWORK.get("DEFAULT_THROTTLE_RATES", {}),
                    "password_change": "2/minute",
                },
            }
        ):
            for _ in range(2):
                r = self.client.post(
                    reverse("change-password"),
                    {"current_password": "wrong", "new_password": "BrandNewPassword-2026!"},
                    format="json",
                )
                self.assertEqual(r.status_code, 400)
            throttled = self.client.post(
                reverse("change-password"),
                {"current_password": "wrong", "new_password": "BrandNewPassword-2026!"},
                format="json",
            )
            self.assertEqual(throttled.status_code, 429)
