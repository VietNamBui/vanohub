"""Security hardening tests for configuration, log redaction, cache backend, and deploy checks."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.cache.backends.db import DatabaseCache
from django.db import connection
from django.test import SimpleTestCase, TestCase

from config import settings as config_settings
from config.settings import RedactingFormatter, SecretRedactionFilter, redact_secrets

_PROD_TEST_SECRET_KEY = "prod-deploy-check-key-0123456789abcdefghijklmnopqrstuvwxyz"


def _production_subprocess_env() -> dict[str, str]:
    """Build a deterministic production-like environment for subprocess checks."""
    env = os.environ.copy()
    env.pop("PYTEST_CURRENT_TEST", None)
    for key in (
        "DJANGO_CACHE_BACKEND",
        "DJANGO_CACHE_LOCATION",
        "DJANGO_SECURE_PROXY_SSL_HEADER",
        "DJANGO_SECURE_SSL_REDIRECT",
        "DJANGO_SECURE_HSTS_SECONDS",
        "DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS",
        "DJANGO_SECURE_HSTS_PRELOAD",
    ):
        env.pop(key, None)
    env["DJANGO_SETTINGS_MODULE"] = "config.settings"
    env["DJANGO_DEBUG"] = "False"
    env["DJANGO_ALLOWED_HOSTS"] = "example.com"
    env["DJANGO_SECRET_KEY"] = _PROD_TEST_SECRET_KEY
    env["CORS_ALLOWED_ORIGINS"] = "https://app.example.com"
    env["EMAIL_HOST"] = ""
    env["DJANGO_EMAIL_BACKEND"] = ""
    return env


class SecretRedactionTests(SimpleTestCase):
    """Verify log filters, formatters, and helpers redact credentials and tokens."""

    def test_redact_secrets_scrubs_headers_tokens_jwts_and_kv_pairs(self) -> None:
        jwt_sample = "eyJhbGciOiJIUzI1NiJ9.eyJ1c2VyX2lkIjoxfQ.signature12345678"
        raw = (
            "Authorization: Bearer header_secret_12345 "
            "authorization=Basic dXNlcjpzZWNyZXQ= "
            "Bearer standalone_bearer_9988 "
            "token opaque_token_7766 "
            f"jwt={jwt_sample} "
            "password=pw_one passwd:pw_two secret='sec_three' "
            'api_key="key_four" apikey=key_five '
            "access_token=acc_six refresh_token=ref_seven "
            "cvat_access_token=cvat_eight webhook_secret=hook_nine "
            "job=42 status=ok"
        )
        cleaned = redact_secrets(raw)

        for leaked in (
            "header_secret_12345",
            "dXNlcjpzZWNyZXQ=",
            "standalone_bearer_9988",
            "opaque_token_7766",
            jwt_sample,
            "pw_one",
            "pw_two",
            "sec_three",
            "key_four",
            "key_five",
            "acc_six",
            "ref_seven",
            "cvat_eight",
            "hook_nine",
        ):
            self.assertNotIn(leaked, cleaned)
        self.assertIn("[REDACTED_JWT]", cleaned)
        self.assertIn("job=42 status=ok", cleaned)

    def test_redact_secrets_scrubs_configured_secret_literals(self) -> None:
        secret_values = {
            "SECRET_KEY": "django-secret-literal-value-99",
            "CVAT_ACCESS_TOKEN": "cvat-pat-literal-value-88",
            "CVAT_PASSWORD": "cvat-pass-literal-value-77",
            "AUTO_QC_SECRET": "autoqc-literal-value-66",
            "CLICKHOUSE_PASSWORD": "clickhouse-literal-value-55",
        }
        env_values = {
            "POSTGRES_PASSWORD": "postgres-literal-value-44",
            "EMAIL_HOST_PASSWORD": "smtp-literal-value-33",
        }
        with (
            patch.object(config_settings, "SECRET_KEY", secret_values["SECRET_KEY"]),
            patch.object(config_settings, "CVAT_ACCESS_TOKEN", secret_values["CVAT_ACCESS_TOKEN"]),
            patch.object(config_settings, "CVAT_PASSWORD", secret_values["CVAT_PASSWORD"]),
            patch.object(config_settings, "AUTO_QC_SECRET", secret_values["AUTO_QC_SECRET"]),
            patch.object(config_settings, "CLICKHOUSE_PASSWORD", secret_values["CLICKHOUSE_PASSWORD"]),
            patch.dict(os.environ, env_values),
        ):
            message = "Leaked values: " + " ".join([*secret_values.values(), *env_values.values()])
            cleaned = redact_secrets(message)

        for secret in (*secret_values.values(), *env_values.values()):
            self.assertNotIn(secret, cleaned)
        self.assertEqual(cleaned.count("[REDACTED]"), len(secret_values) + len(env_values))

        with patch.object(
            config_settings,
            "CREDENTIAL_ENCRYPTION_KEYS",
            ["fernet-rotation-key-literal-01", "fernet-rotation-key-literal-02"],
        ):
            key_cleaned = redact_secrets("leaked fernet-rotation-key-literal-01 and fernet-rotation-key-literal-02")
        self.assertEqual(key_cleaned, "leaked [REDACTED] and [REDACTED]")

    def test_secret_redaction_filter_and_formatter(self) -> None:
        sec_filter = SecretRedactionFilter()

        formatted_record = logging.LogRecord(
            "test",
            logging.WARNING,
            __file__,
            1,
            "header=%s",
            ("Bearer formatted_token_12345",),
            None,
        )
        self.assertTrue(sec_filter.filter(formatted_record))
        self.assertIsNone(formatted_record.args)
        self.assertNotIn("formatted_token_12345", str(formatted_record.msg))

        fallback_record = logging.LogRecord(
            "test",
            logging.WARNING,
            __file__,
            1,
            "bad %s format %s",
            ("password=unformatted_pw_99",),
            None,
        )
        self.assertTrue(sec_filter.filter(fallback_record))
        self.assertIsNotNone(fallback_record.args)
        self.assertNotIn("unformatted_pw_99", repr(fallback_record.args))

        dict_record = logging.LogRecord(
            "test",
            logging.WARNING,
            __file__,
            1,
            {"auth": "Bearer dict_token_54321", "nested": ["secret=list_secret_11"]},
            (),
            None,
        )
        dict_record.exc_text = "Traceback: Authorization: Bearer exc_token_99999"
        self.assertTrue(sec_filter.filter(dict_record))
        self.assertNotIn("dict_token_54321", repr(dict_record.msg))
        self.assertNotIn("list_secret_11", repr(dict_record.msg))
        self.assertNotIn("exc_token_99999", dict_record.exc_text)

        formatter = RedactingFormatter("%(levelname)s %(message)s")
        raw_record = logging.LogRecord("test", logging.ERROR, __file__, 1, "Bearer formatter_token_77777", (), None)
        rendered = formatter.format(raw_record)
        self.assertNotIn("formatter_token_77777", rendered)
        self.assertIn("[REDACTED]", rendered)


class DatabaseCacheSecurityTests(TestCase):
    """Verify PostgreSQL cache table migration and DatabaseCache operations."""

    def test_django_cache_table_exists_and_database_cache_roundtrip(self) -> None:
        self.assertIn("django_cache", connection.introspection.table_names())
        db_cache = DatabaseCache("django_cache", {})
        key = "test_security:db_cache_roundtrip"
        db_cache.delete(key)
        try:
            db_cache.set(key, {"count": 3, "ok": True}, timeout=60)
            self.assertEqual(db_cache.get(key), {"count": 3, "ok": True})
            db_cache.delete(key)
            self.assertIsNone(db_cache.get(key))
        finally:
            db_cache.delete(key)


class DeploySecurityCheckTests(SimpleTestCase):
    """Verify production settings pass Django deployment checks and harden defaults."""

    def test_manage_py_check_deploy_passes_with_zero_warnings_and_errors(self) -> None:
        base_dir = Path(settings.BASE_DIR)
        result = subprocess.run(
            [sys.executable, str(base_dir / "manage.py"), "check", "--deploy", "--fail-level", "WARNING"],
            cwd=str(base_dir),
            env=_production_subprocess_env(),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            msg=f"check --deploy failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        self.assertIn("System check identified no issues (0 silenced).", result.stdout)

    def test_production_settings_defaults_and_invalid_cache_backend(self) -> None:
        base_dir = Path(settings.BASE_DIR)
        env = _production_subprocess_env()
        pythonpath = os.pathsep.join([str(base_dir), env["PYTHONPATH"]]) if env.get("PYTHONPATH") else str(base_dir)
        env["PYTHONPATH"] = pythonpath

        probe_script = (
            "import json; "
            "from django.conf import settings; "
            "print(json.dumps({"
            "'debug': settings.DEBUG, "
            "'allowed_hosts': settings.ALLOWED_HOSTS, "
            "'cache_backend': settings.CACHES['default']['BACKEND'], "
            "'mailer_backend': settings.MAILERS['default']['BACKEND'], "
            "'auth_classes': settings.REST_FRAMEWORK['DEFAULT_AUTHENTICATION_CLASSES'], "
            "'renderers': settings.REST_FRAMEWORK['DEFAULT_RENDERER_CLASSES'], "
            "'ssl_redirect': settings.SECURE_SSL_REDIRECT, "
            "'session_secure': settings.SESSION_COOKIE_SECURE, "
            "'csrf_secure': settings.CSRF_COOKIE_SECURE"
            "}))"
        )
        probe = subprocess.run(
            [sys.executable, "-c", probe_script],
            cwd=str(base_dir),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(probe.returncode, 0, msg=probe.stderr)
        data = json.loads(probe.stdout)
        self.assertFalse(data["debug"])
        self.assertEqual(data["allowed_hosts"], ["example.com"])
        self.assertEqual(data["cache_backend"], "django.core.cache.backends.db.DatabaseCache")
        self.assertEqual(data["mailer_backend"], "django.core.mail.backends.smtp.EmailBackend")
        self.assertEqual(
            data["auth_classes"],
            ["accounts.authentication.JWTAuthenticationWithLastSeen"],
        )
        self.assertEqual(data["renderers"], ["rest_framework.renderers.JSONRenderer"])
        self.assertTrue(data["ssl_redirect"])
        self.assertTrue(data["session_secure"])
        self.assertTrue(data["csrf_secure"])

        bad_env = env.copy()
        bad_env["DJANGO_CACHE_BACKEND"] = "redis"
        invalid = subprocess.run(
            [sys.executable, "-c", "import config.settings"],
            cwd=str(base_dir),
            env=bad_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(invalid.returncode, 0)
        self.assertIn("Unsupported DJANGO_CACHE_BACKEND", invalid.stderr)
