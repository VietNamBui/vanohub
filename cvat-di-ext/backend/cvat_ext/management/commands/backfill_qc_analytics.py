# SPDX-License-Identifier: MIT
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Copies historical qc_events.jsonl rows into ClickHouse (idempotent).

Usage: python manage.py backfill_qc_analytics [--dry-run]
"""

from django.core.management.base import BaseCommand

from cvat_ext.qc_analytics import backfill_jsonl


class Command(BaseCommand):
    help = "Backfill historical QC events (qc_events.jsonl) into the ClickHouse events table"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Count rows without inserting")

    def handle(self, *args, **options):
        stats = backfill_jsonl(dry_run=bool(options.get("dry_run")))
        verb = "would insert" if options.get("dry_run") else "inserted"
        self.stdout.write(
            f"jobs={stats['jobs']} read={stats['read']} {verb}={stats['inserted']} "
            f"skipped={stats['skipped']}"
        )
