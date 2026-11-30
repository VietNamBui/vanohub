"""Automated URL-tree API boundary and cross-domain collision tests.

Walks Django's live URLResolver so every newly added or refactored endpoint under /api/
is automatically checked for:
  1. Zero cross-domain route/method collisions and zero duplicate URL names.
  2. Project-scoped isolation: every /api/projects/<project_id>/... view inherits
     ProjectScopedViewMixin, uses HasProjectCapability, declares valid Cap constants,
     and does not allow write methods to fall back to VIEW_PROJECT unless allowlisted.
  3. Global route allowlist: every non-project-scoped /api/... route is explicitly
     reviewed and enforces authentication unless allowlisted as public.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.core.mail import get_connection
from django.db import connection
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import URLPattern, URLResolver, get_resolver
from drf_spectacular.generators import SchemaGenerator
from drf_spectacular.renderers import OpenApiYamlRenderer
from rest_framework.permissions import AllowAny, IsAuthenticated

from accounts.models import Role
from accounts.permissions import CAPABILITY_ROLES, Cap, HasProjectCapability, ProjectScopedViewMixin
from config.schema import DOMAIN_TAG_MAP
from projects.models import ActivityAction
from projects.views.members import GRANTABLE_ROLES

VALID_CAPS = set(CAPABILITY_ROLES.keys())
WRITE_METHODS = {"post", "put", "patch", "delete"}

# Project-scoped write endpoints intentionally allowed for any project member (VIEW_PROJECT).
VIEW_PROJECT_WRITE_ALLOWLIST = {
    ("api/projects/<project_id>/notifications/mark-read/", "post"),
}

# Explicitly reviewed non-project-scoped /api/... routes (normalized pattern -> allow_public).
GLOBAL_API_ROUTES: dict[str, bool] = {
    "api/health/": True,
    "api/auth/token/": True,
    "api/auth/token/refresh/": True,
    "api/auth/logout/": False,
    "api/auth/me/": False,
    "api/auth/me/password/": False,
    "api/cvat/status/": False,
    "api/cvat/link/": False,
    "api/cvat/sync-organizations/": False,
    "api/cvat/organizations/": False,
    "api/projects/": False,
    "api/projects/<pk>/": False,
}


@dataclass(frozen=True)
class DiscoveredRoute:
    pattern: str
    normalized: str
    name: str | None
    callback: Any
    view_cls: type[Any] | None
    actions: dict[str, str]


def _normalize_pattern(raw: str) -> str:
    """Normalize regex and path-converter patterns to a comparable canonical form."""
    s = raw.replace("^", "").replace("$", "")
    # Replace (?P<name>...) with <name>
    s = re.sub(r"\(\?P<([^>]+)>[^)]+\)", r"<\1>", s)
    # Replace <type:name> with <name>
    s = re.sub(r"<[a-zA-Z0-9_]+:([^>]+)>", r"<\1>", s)
    # Collapse double slashes
    s = re.sub(r"//+", "/", s)
    return s


def _walk_patterns(patterns: list[Any], prefix: str = "") -> list[DiscoveredRoute]:
    routes: list[DiscoveredRoute] = []
    for entry in patterns:
        if isinstance(entry, URLResolver):
            sub_prefix = prefix + str(entry.pattern)
            routes.extend(_walk_patterns(entry.url_patterns, sub_prefix))
        elif isinstance(entry, URLPattern):
            full = prefix + str(entry.pattern)
            normalized = _normalize_pattern(full)
            if not normalized.startswith("api/"):
                continue
            cb = entry.callback
            view_cls = getattr(cb, "cls", None) or getattr(cb, "view_class", None)
            actions = dict(getattr(cb, "actions", {}) or {})
            routes.append(
                DiscoveredRoute(
                    pattern=full,
                    normalized=normalized,
                    name=entry.name,
                    callback=cb,
                    view_cls=view_cls,
                    actions=actions,
                )
            )
    return routes


def _exposed_methods(route: DiscoveredRoute) -> list[tuple[str, str | None]]:
    """Return list of (http_method_lower, action_name_or_None) exposed by a route."""
    if route.actions:
        return [(m.lower(), action) for m, action in route.actions.items() if m.lower() != "head"]
    view_cls = route.view_cls
    if view_cls is not None:
        methods: list[tuple[str, str | None]] = []
        for method in ("get", "post", "put", "patch", "delete"):
            if hasattr(view_cls, method):
                methods.append((method, None))
        if methods:
            return methods
    # Plain Django view (e.g. @require_GET)
    return [("get", None)]


def _normalize_caps(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


class ApiBoundaryEnforcementTests(SimpleTestCase):
    def setUp(self) -> None:
        self.routes = _walk_patterns(get_resolver().url_patterns)

    def test_no_cross_domain_route_or_name_collisions(self) -> None:
        seen_route_methods: dict[tuple[str, str], str] = {}
        seen_names: dict[str, str] = {}

        for route in self.routes:
            if route.name:
                self.assertNotIn(
                    route.name,
                    seen_names,
                    f"Duplicate URL name {route.name!r}: {seen_names.get(route.name)!r} vs {route.normalized!r}",
                )
                seen_names[route.name] = route.normalized

            for method, _ in _exposed_methods(route):
                key = (route.normalized, method)
                self.assertNotIn(
                    key,
                    seen_route_methods,
                    f"Duplicate route+method {key}: {seen_route_methods.get(key)!r} vs {route.name!r}",
                )
                seen_route_methods[key] = route.name or route.pattern

    def test_all_project_scoped_routes_enforce_mixin_and_capabilities(self) -> None:
        project_routes = [r for r in self.routes if r.normalized.startswith("api/projects/<project_id>/")]
        self.assertGreater(len(project_routes), 30, "Expected project-scoped routes to be discovered.")

        for route in project_routes:
            view_cls = route.view_cls
            self.assertIsNotNone(view_cls, f"Project route {route.normalized} has no DRF view class.")
            assert view_cls is not None
            self.assertTrue(
                issubclass(view_cls, ProjectScopedViewMixin),
                f"{route.normalized} ({view_cls.__name__}) must inherit ProjectScopedViewMixin.",
            )
            perm_classes = getattr(view_cls, "permission_classes", [])
            self.assertIn(
                HasProjectCapability,
                perm_classes,
                f"{route.normalized} ({view_cls.__name__}) must include HasProjectCapability.",
            )

            req_caps: dict[str, Any] = getattr(view_cls, "required_capabilities", {})
            self.assertTrue(req_caps, f"{route.normalized} ({view_cls.__name__}) must declare required_capabilities.")

            for key, cap_val in req_caps.items():
                caps = _normalize_caps(cap_val)
                self.assertTrue(caps, f"{route.normalized} ({view_cls.__name__}) has empty capability for {key!r}.")
                for cap in caps:
                    self.assertIn(
                        cap,
                        VALID_CAPS,
                        f"{route.normalized} ({view_cls.__name__}) uses unknown capability {cap!r}.",
                    )

            for method, action in _exposed_methods(route):
                lookup_key = action or method
                effective_cap = req_caps.get(lookup_key, req_caps.get("*"))
                caps = _normalize_caps(effective_cap)
                self.assertTrue(
                    caps,
                    f"{route.normalized} [{method.upper()} / {action}] resolves to no capability.",
                )
                if (
                    method in WRITE_METHODS
                    and caps == [Cap.VIEW_PROJECT]
                    and (route.normalized, method) not in VIEW_PROJECT_WRITE_ALLOWLIST
                ):
                    self.fail(
                        f"Write endpoint {route.normalized} [{method.upper()} / {action}] on {view_cls.__name__} "
                        "resolves only to Cap.VIEW_PROJECT; declare an explicit write capability or allowlist it."
                    )

    def test_global_api_routes_are_allowlisted_and_authenticated(self) -> None:
        global_routes = [r for r in self.routes if not r.normalized.startswith("api/projects/<project_id>/")]
        discovered_paths = {r.normalized for r in global_routes}
        self.assertEqual(
            discovered_paths,
            set(GLOBAL_API_ROUTES.keys()),
            "Global /api/ routes diverged from GLOBAL_API_ROUTES allowlist; review auth/isolation before adding.",
        )

        for route in global_routes:
            allow_public = GLOBAL_API_ROUTES[route.normalized]
            view_cls = route.view_cls
            if allow_public:
                continue
            self.assertIsNotNone(view_cls, f"Protected global route {route.normalized} must use a DRF view.")
            assert view_cls is not None
            perm_classes = list(getattr(view_cls, "permission_classes", []))
            self.assertNotIn(
                AllowAny,
                perm_classes,
                f"Protected global route {route.normalized} must not allow AllowAny.",
            )
            self.assertIn(
                IsAuthenticated,
                perm_classes,
                f"Protected global route {route.normalized} must require IsAuthenticated.",
            )

    def test_openapi_schema_has_unique_domain_scoped_operations_and_zero_drift(self) -> None:
        generator = SchemaGenerator()
        schema = generator.get_schema(request=None, public=True)
        self.assertIsNotNone(schema)
        assert schema is not None

        valid_tags = set(DOMAIN_TAG_MAP.values())
        seen_op_ids: set[str] = set()
        for path_str, path_item in schema["paths"].items():
            for method, operation in path_item.items():
                if method.lower() not in {"get", "post", "put", "patch", "delete"}:
                    continue
                op_id = operation["operationId"]
                tags = operation.get("tags", [])
                self.assertEqual(len(tags), 1, f"{method.upper()} {path_str} must have exactly one domain tag.")
                self.assertIn(tags[0], valid_tags, f"{method.upper()} {path_str} has unknown tag {tags[0]!r}.")
                self.assertTrue(
                    op_id.startswith(f"{tags[0]}_"),
                    f"operationId {op_id!r} must be prefixed with domain tag '{tags[0]}_'.",
                )
                self.assertNotIn(op_id, seen_op_ids, f"Duplicate OpenAPI operationId: {op_id!r}.")
                seen_op_ids.add(op_id)

        openapi_path = Path(settings.BASE_DIR).parent / "docs" / "api" / "openapi.yaml"
        self.assertTrue(openapi_path.exists(), f"Committed OpenAPI artifact missing: {openapi_path}")
        rendered = OpenApiYamlRenderer().render(schema, renderer_context={}).decode("utf-8")
        self.assertEqual(
            openapi_path.read_text(encoding="utf-8"),
            rendered,
            "docs/api/openapi.yaml drifted from live Django routes/serializers. "
            "Regenerate with: python manage.py spectacular --validate --fail-on-warn --file ../docs/api/openapi.yaml",
        )

    def test_frontend_capabilities_and_roles_match_backend(self) -> None:
        repo_root = Path(settings.BASE_DIR).parent
        caps_ts = (repo_root / "frontend" / "src" / "shared" / "types" / "capabilities.ts").read_text(encoding="utf-8")
        roles_ts = (repo_root / "frontend" / "src" / "shared" / "types" / "roles.ts").read_text(encoding="utf-8")

        cap_block = re.search(r"export type Capability\s*=\s*(.*?)\n\n", caps_ts, flags=re.DOTALL)
        self.assertIsNotNone(cap_block, "Could not parse Capability union in capabilities.ts")
        assert cap_block is not None
        fe_caps = set(re.findall(r"'([a-z0-9_]+)'", cap_block.group(1)))
        self.assertEqual(
            fe_caps,
            VALID_CAPS,
            f"Frontend Capability union drifted from backend CAPABILITY_ROLES: "
            f"only_fe={sorted(fe_caps - VALID_CAPS)}, only_be={sorted(VALID_CAPS - fe_caps)}",
        )

        role_match = re.search(r"export type Role\s*=\s*([^\n]+)", roles_ts)
        self.assertIsNotNone(role_match, "Could not parse Role union in roles.ts")
        assert role_match is not None
        fe_roles = set(re.findall(r"'([a-z0-9_]+)'", role_match.group(1)))
        self.assertEqual(fe_roles, set(Role.values), "Frontend Role union drifted from backend Role.")

        grant_match = re.search(r"export const GRANTABLE_ROLES\s*:\s*Role\[\]\s*=\s*\[([^\]]+)\]", roles_ts)
        self.assertIsNotNone(grant_match, "Could not parse GRANTABLE_ROLES in roles.ts")
        assert grant_match is not None
        fe_grantable = re.findall(r"'([a-z0-9_]+)'", grant_match.group(1))
        self.assertEqual(
            fe_grantable,
            [str(r) for r in GRANTABLE_ROLES],
            "Frontend GRANTABLE_ROLES drifted from backend GRANTABLE_ROLES.",
        )

    def test_frontend_activity_actions_match_backend(self) -> None:
        repo_root = Path(settings.BASE_DIR).parent
        helpers_ts = (repo_root / "frontend" / "src" / "features" / "projects" / "projectHelpers.ts").read_text(
            encoding="utf-8"
        )
        jobs_const_ts = (repo_root / "frontend" / "src" / "features" / "jobs" / "constants.ts").read_text(
            encoding="utf-8"
        )

        valid_actions = set(ActivityAction.values)

        labels_block = re.search(
            r"export const ACTIVITY_ACTION_LABELS:\s*Record<string,\s*string>\s*=\s*\{(.*?)\n\}",
            helpers_ts,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(labels_block, "Could not parse ACTIVITY_ACTION_LABELS in projectHelpers.ts")
        assert labels_block is not None
        fe_activity_actions = set(re.findall(r"'([a-z0-9_]+\.[a-z0-9_]+)':", labels_block.group(1)))
        self.assertEqual(
            fe_activity_actions,
            valid_actions,
            f"Frontend ACTIVITY_ACTION_LABELS drifted from backend ActivityAction: "
            f"only_fe={sorted(fe_activity_actions - valid_actions)}, "
            f"only_be={sorted(valid_actions - fe_activity_actions)}",
        )

        prefix_block = re.search(
            r"export const ACTIVITY_ACTION_PREFIX_OPTIONS\s*=\s*\[(.*?)\n\]",
            helpers_ts,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(prefix_block, "Could not parse ACTIVITY_ACTION_PREFIX_OPTIONS in projectHelpers.ts")
        assert prefix_block is not None
        for prefix in re.findall(r"id:\s*'([a-z0-9_]+\.)'", prefix_block.group(1)):
            self.assertTrue(
                any(action.startswith(prefix) for action in valid_actions),
                f"ACTIVITY_ACTION_PREFIX_OPTIONS contains dead prefix {prefix!r}.",
            )

        job_labels_block = re.search(
            r"export const ACTION_LABELS:\s*Record<string,\s*string>\s*=\s*\{(.*?)\n\}",
            jobs_const_ts,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(job_labels_block, "Could not parse ACTION_LABELS in jobs/constants.ts")
        assert job_labels_block is not None
        fe_job_actions = set(re.findall(r"'([a-z0-9_]+\.[a-z0-9_]+)':", job_labels_block.group(1)))
        self.assertTrue(
            fe_job_actions.issubset(valid_actions),
            f"Frontend jobs/constants.ts ACTION_LABELS has unregistered actions: "
            f"{sorted(fe_job_actions - valid_actions)}",
        )


class SecurityAndEmailSettingsTests(TestCase):
    def test_email_backend_configured_and_mailers_absent(self) -> None:
        self.assertFalse(hasattr(settings, "MAILERS"))
        self.assertTrue(settings.EMAIL_BACKEND)
        connection = get_connection()
        self.assertIsNotNone(connection)

    @override_settings(SECURE_SSL_REDIRECT=True, ALLOWED_HOSTS=["testserver", "localhost"])
    def test_health_endpoint_exempt_from_ssl_redirect(self) -> None:
        self.assertIn(r"^api/health/$", settings.SECURE_REDIRECT_EXEMPT)
        client = Client()
        non_exempt = client.get("/api/projects/")
        self.assertEqual(non_exempt.status_code, 301)

        health_resp = client.get("/api/health/")
        self.assertEqual(health_resp.status_code, 200)

    def test_hsts_subdomains_and_preload_match_debug_default(self) -> None:
        from config.settings import DEBUG as IMPORT_DEBUG
        from config.settings import _env_bool

        self.assertTrue(hasattr(settings, "SECURE_HSTS_INCLUDE_SUBDOMAINS"))
        self.assertTrue(hasattr(settings, "SECURE_HSTS_PRELOAD"))
        if "DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS" not in os.environ:
            self.assertEqual(settings.SECURE_HSTS_INCLUDE_SUBDOMAINS, not IMPORT_DEBUG)
        if "DJANGO_SECURE_HSTS_PRELOAD" not in os.environ:
            self.assertEqual(settings.SECURE_HSTS_PRELOAD, not IMPORT_DEBUG)
        self.assertTrue(_env_bool("__UNSET_HSTS_TEST_VAR__", True))
        self.assertFalse(_env_bool("__UNSET_HSTS_TEST_VAR__", False))

    def test_database_cache_backend_and_table_exist_for_multiworker_throttling(self) -> None:
        if os.getenv("DJANGO_CACHE_BACKEND", "db").strip().lower() in ("", "db"):
            self.assertEqual(
                settings.CACHES["default"]["BACKEND"],
                "django.core.cache.backends.db.DatabaseCache",
            )
            self.assertEqual(
                settings.CACHES["default"]["LOCATION"],
                os.getenv("DJANGO_CACHE_LOCATION", "django_cache").strip() or "django_cache",
            )
        self.assertIn("django_cache", connection.introspection.table_names())
        probe_key = "vanohub:test:db-cache-roundtrip"
        cache.set(probe_key, "ok", timeout=60)
        self.assertEqual(cache.get(probe_key), "ok")
        cache.delete(probe_key)
