from typing import Any

from django.apps import AppConfig
from django.conf import settings
from django.core import checks


@checks.register(checks.Tags.security, deploy=True)
def check_cvat_https_enforcement(app_configs: Any, **kwargs: Any) -> list[checks.CheckMessage]:
    if (
        not settings.DEBUG
        and getattr(settings, "CVAT_URL", "")
        and not getattr(settings, "CVAT_REQUIRE_HTTPS", False)
    ):
        return [
            checks.Warning(
                "CVAT_REQUIRE_HTTPS is disabled while DEBUG=False and CVAT_URL is configured.",
                hint=(
                    "Set CVAT_REQUIRE_HTTPS=True in production so CVAT credentials and personal "
                    "access tokens are never transmitted over plain HTTP."
                ),
                id="cvat_integration.W001",
            )
        ]
    return []


class CvatIntegrationConfig(AppConfig):
    name = "cvat_integration"
