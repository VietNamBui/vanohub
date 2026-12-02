# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""
Test runner that keeps `manage.py test` from writing into the live stack.

`cvat_ext.tests` run inside the production `cvat_server` container, where
`DJANGO_LOG_SERVER_HOST=vector` attaches a real HTTP handler to the `vector` logger.
Django's test database isolates PostgreSQL only. Without this runner, every
`append_qc_event()` and stock `record_server_event()` emitted by a test reaches
ClickHouse, and `qc_events.jsonl` / snapshots land in the real data volume.

For the whole run this runner:
  * detaches every handler from the `vector` logger (counting suppressed records instead);
  * points `CVAT_EXT_LOG_ROOT` / `CVAT_EXT_SNAPSHOT_ROOT` at a throwaway temp directory.
Both are restored afterwards. Tests that patch `vlogger` or these env vars keep working.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import tempfile
from typing import Any

from django.conf import settings
from django.utils.module_loading import import_string

VECTOR_LOGGER_NAME = "vector"
ISOLATED_ENV_KEYS = (
    "CVAT_EXT_LOG_ROOT",
    "CVAT_EXT_SNAPSHOT_ROOT",
    "CVAT_QC_SAMPLING_GATE_POLICY",
    "CVAT_QC_ROUND_POLICY",
)

_BaseRunner: Any = import_string(
    getattr(settings, "CVAT_EXT_BASE_TEST_RUNNER", "django.test.runner.DiscoverRunner")
)


class _CountingHandler(logging.Handler):
    """Swallows `vector` records so suppressed telemetry can be reported."""

    def __init__(self) -> None:
        super().__init__(level=logging.NOTSET)
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        self.count += 1


class IsolatedTelemetryTestRunner(_BaseRunner):
    def setup_test_environment(self, **kwargs: Any) -> None:
        self._isolation_tmp = tempfile.mkdtemp(prefix="cvat_ext_test_")
        self._saved_env = {key: os.environ.get(key) for key in ISOLATED_ENV_KEYS}
        os.environ["CVAT_EXT_LOG_ROOT"] = os.path.join(self._isolation_tmp, "logs")
        os.environ["CVAT_EXT_SNAPSHOT_ROOT"] = os.path.join(self._isolation_tmp, "snapshots")
        os.environ.pop("CVAT_QC_SAMPLING_GATE_POLICY", None)
        os.environ.pop("CVAT_QC_ROUND_POLICY", None)

        vector_logger = logging.getLogger(VECTOR_LOGGER_NAME)
        self._saved_vector_handlers = list(vector_logger.handlers)
        for handler in self._saved_vector_handlers:
            vector_logger.removeHandler(handler)
        self._suppressed = _CountingHandler()
        vector_logger.addHandler(self._suppressed)

        super().setup_test_environment(**kwargs)

    def teardown_test_environment(self, **kwargs: Any) -> None:
        try:
            super().teardown_test_environment(**kwargs)
        finally:
            vector_logger = logging.getLogger(VECTOR_LOGGER_NAME)
            vector_logger.removeHandler(self._suppressed)
            for handler in self._saved_vector_handlers:
                vector_logger.addHandler(handler)

            for key, value in self._saved_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            shutil.rmtree(self._isolation_tmp, ignore_errors=True)

            if self.verbosity >= 1:
                print(
                    f"cvat_ext test isolation: suppressed {self._suppressed.count} "
                    "vector (ClickHouse) events; JSONL/snapshots went to a temp dir",
                    file=sys.stderr,
                )
