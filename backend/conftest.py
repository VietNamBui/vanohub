"""Pytest configuration for VanoHub backend tests."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from django.core.cache import cache
from django.test.utils import override_settings


@pytest.fixture(scope="session", autouse=True)
def _fast_password_hashers() -> Iterator[None]:
    """Use fast MD5 hashing and disable SSL redirects during pytest runs."""
    with override_settings(
        PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
        SECURE_SSL_REDIRECT=False,
        CACHES={
            "default": {
                "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                "LOCATION": "vanohub-pytest",
            }
        },
    ):
        yield


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    """Clear Django cache before and after every test to isolate throttle and cache state."""
    cache.clear()
    try:
        yield
    finally:
        cache.clear()
