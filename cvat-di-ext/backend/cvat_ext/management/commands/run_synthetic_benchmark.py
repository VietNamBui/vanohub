# SPDX-License-Identifier: MIT

from __future__ import annotations

import json

from django.core.management.base import BaseCommand

from cvat_ext.synthetic_eval import run_all_synthetic_benchmarks


class Command(BaseCommand):
    help = "Runs synthetic 3D detection, precedent top-K matching, and 3-way S0->S1->S2 diff benchmarks."

    def handle(self, *args, **options) -> None:
        report = run_all_synthetic_benchmarks()
        self.stdout.write(json.dumps(report, indent=2))
