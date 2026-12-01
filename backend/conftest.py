"""Pytest configuration for VanoHub backend tests."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from django.test.utils import override_settings


@pytest.fixture(scope="session", autouse=True)
def _fast_password_hashers() -> Iterator[None]:
    """Use fast MD5 hashing during pytest runs instead of production PBKDF2."""
    with override_settings(
        PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"]
    ):
        yield
