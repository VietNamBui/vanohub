"""Tạo bảng django_cache cho DatabaseCache dùng chung giữa nhiều worker Gunicorn (DRF throttling)."""

from django.core.management import call_command
from django.db import migrations

CACHE_TABLE = "django_cache"


def create_cache_table(apps, schema_editor):
    if CACHE_TABLE not in schema_editor.connection.introspection.table_names():
        call_command("createcachetable", CACHE_TABLE, database=schema_editor.connection.alias, verbosity=0)


def drop_cache_table(apps, schema_editor):
    schema_editor.execute('DROP TABLE IF EXISTS "django_cache"')


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0009_user_last_seen_at_user_notify_prefs"),
    ]

    operations = [
        migrations.RunPython(create_cache_table, drop_cache_table),
    ]
