from django.test import TestCase

# Create your tests here.


class AnnoSpeedTests(TestCase):
    """Tốc độ object/giờ: chỉ giờ làm của Anno giữ job (ClickHouse giả), object theo cách tính KPI."""

    def test_speed_counts_only_annotator_time(self):
        from unittest import mock

        from django.test import override_settings
        from django.utils import timezone

        from accounts.testing import ProjectFixture
        from analytics.working_time import anno_speed
        from cvat_integration.models import CvatAccount
        from jobs.models import ObjectCountLog

        f = ProjectFixture()
        CvatAccount.objects.create(user=f.ann1, cvat_user_id=11, cvat_username="ann1")
        CvatAccount.objects.create(user=f.qc1, cvat_user_id=12, cvat_username="qc1")
        job = f.job(cvat_job_id=900, annotator=f.ann1)
        now = timezone.now()
        ObjectCountLog.objects.create(job=job, annotator=f.ann1, counted_at=now, object_count=30)
        rows = [{"job_id": 900, "user_id": 11, "ms": 30 * 60 * 1000},   # Anno làm 30 phút
                {"job_id": 900, "user_id": 12, "ms": 60 * 60 * 1000}]   # QC1 mở job 1 giờ → không tính
        response = mock.Mock(raise_for_status=lambda: None, json=lambda: {"data": rows})
        with override_settings(CLICKHOUSE_URL="http://ch"), mock.patch("analytics.working_time.requests.post",
                                                                       return_value=response) as post:
            speed = anno_speed(f.project, now.replace(hour=0, minute=0), now + timezone.timedelta(minutes=1))
        self.assertEqual((speed["objects"], speed["hours"], speed["per_hour"]), (30, 0.5, 60.0))
        self.assertEqual(post.call_args.kwargs["params"]["readonly"], "1")

    def test_no_clickhouse_returns_none(self):
        from accounts.testing import ProjectFixture
        from analytics.working_time import anno_speed
        from django.utils import timezone

        self.assertIsNone(anno_speed(ProjectFixture().project, timezone.now(), timezone.now()))
