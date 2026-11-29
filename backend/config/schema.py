"""Domain-scoped OpenAPI schema generator preventing cross-domain collisions."""

from __future__ import annotations

from typing import Any

from drf_spectacular.extensions import OpenApiAuthenticationExtension
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.plumbing import build_basic_type
from drf_spectacular.types import OpenApiTypes

DOMAIN_TAG_MAP: dict[str, str] = {
    "accounts": "accounts",
    "analytics": "analytics",
    "config": "system",
    "cvat_integration": "cvat",
    "jobs": "jobs",
    "projects": "projects",
    "quality": "quality",
    "rest_framework_simplejwt": "accounts",
    "teams": "teams",
}

INTEGER_PATH_PARAMS = {"id", "pk", "project_id", "user_id"}


class VanoHubJWTAuthenticationScheme(OpenApiAuthenticationExtension):
    target_class = "accounts.authentication.VanoHubJWTAuthentication"
    name = "jwtAuth"

    def get_security_definition(self, auto_schema: Any) -> dict[str, Any]:
        return {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
        }


class DomainScopedAutoSchema(AutoSchema):
    """Assigns deterministic domain tags, domain-prefixed operationIds, and typed integer PK params."""

    def _domain_tag(self) -> str:
        module = getattr(self.view.__class__, "__module__", "")
        root = module.split(".", 1)[0]
        return DOMAIN_TAG_MAP.get(root, root or "api")

    def get_tags(self) -> list[str]:
        return [self._domain_tag()]

    def get_operation_id(self) -> str:
        base_id = super().get_operation_id()
        domain = self._domain_tag()
        prefix = f"{domain}_"
        if base_id.startswith(prefix):
            return base_id
        return f"{prefix}{base_id}"

    def _resolve_path_parameters(self, variables: list[str]) -> list[dict[str, Any]]:
        params: list[dict[str, Any]] = []
        unresolved: list[str] = []
        for var in variables:
            if var in INTEGER_PATH_PARAMS:
                params.append(
                    {
                        "name": var,
                        "in": "path",
                        "required": True,
                        "schema": build_basic_type(OpenApiTypes.INT),
                    }
                )
            else:
                unresolved.append(var)
        if unresolved:
            params.extend(super()._resolve_path_parameters(unresolved))
        return params
