from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, viewsets
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.datetime_utils import format_rfc3339_utc, parse_int_param, parse_query_date_range
from accounts.models import RoleAssignment, expand_roles
from accounts.pagination import StandardPagination
from accounts.permissions import Cap, ProjectScopedViewMixin
from jobs.models import ACTIVE_ANNOTATOR_STATUSES, OPEN_STATUSES, Job, JobStatus
from quality.models import Audit, AuditSample
from teams.models import Team, TeamMember

from ..models import (
    ActivityLog,
    Announcement,
    AnnouncementRead,
    Guideline,
    Project,
    UserNotification,
)
from ..serializers import (
    ActivityLogSerializer,
    AnnouncementSerializer,
    GuidelineSerializer,
)


class ActivityLogViewSet(ProjectScopedViewMixin, viewsets.ReadOnlyModelViewSet):
    serializer_class = ActivityLogSerializer
    pagination_class = StandardPagination
    required_capabilities = {"*": Cap.VIEW_ACTIVITY}

    def get_object(self) -> Any:
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        try:
            parse_int_param(self.kwargs.get(lookup_url_kwarg), "pk")
        except ValidationError as exc:
            raise NotFound("Không tìm thấy nhật ký hoạt động.") from exc
        return super().get_object()

    def get_queryset(self) -> Any:
        queryset = ActivityLog.objects.filter(project=self.project).select_related("actor")
        params = self.request.query_params
        if params.get("actor"):
            queryset = queryset.filter(actor_id=parse_int_param(params["actor"], "actor"))
        if params.get("action"):
            queryset = queryset.filter(action__startswith=params["action"])
        date_from, date_to = parse_query_date_range(
            params,
            from_key="date_from",
            to_key="date_to",
            allow_datetime=True,
        )
        if date_from is not None:
            queryset = queryset.filter(created_at__gte=date_from)
        if date_to is not None:
            queryset = queryset.filter(created_at__lte=date_to)
        return queryset


def _visible_announcements(project, user, *, can_see_all: bool) -> list[Announcement]:
    """Lọc thông báo organization phù hợp vai trò & team của user trước khi phân trang/cắt giới hạn."""
    queryset = Announcement.objects.filter(project=project).select_related("sender", "target_team")
    if can_see_all:
        return list(queryset)
    my_roles = {
        r.value
        for r in expand_roles(
            RoleAssignment.objects.filter(user=user, project=project).values_list("role", flat=True)
        )
    }
    my_team_ids = set(
        TeamMember.objects.filter(user=user, team__project=project).values_list("team_id", flat=True)
    )
    return [
        a
        for a in queryset
        if (not a.target_roles or set(a.target_roles) & my_roles)
        and (a.target_team_id is None or a.target_team_id in my_team_ids)
    ]


class AnnouncementViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    viewsets.GenericViewSet,
):
    """PM gửi thông báo; mọi người trong organization đọc thông báo dành cho vai trò/team của mình."""

    serializer_class = AnnouncementSerializer
    required_capabilities = {"list": Cap.VIEW_PROJECT, "*": Cap.SEND_ANNOUNCEMENT}

    def get_queryset(self) -> Any:
        return _visible_announcements(
            self.project, self.request.user, can_see_all=self.has_cap(Cap.SEND_ANNOUNCEMENT)
        )

    def perform_create(self, serializer):
        with transaction.atomic():
            target_team = serializer.validated_data.get("target_team")
            if target_team is not None:
                locked_team = (
                    Team.objects.select_for_update(of=("self",))
                    .filter(pk=target_team.pk, project=self.project)
                    .first()
                )
                if locked_team is None:
                    raise ValidationError({"target_team": "Team không tồn tại trong organization."})
            announcement = serializer.save(project=self.project, sender=self.request.user)
            ActivityLog.record(
                project=self.project,
                actor=self.request.user,
                action="announcement.send",
                target=announcement,
                after={"roles": announcement.target_roles},
            )


class GuidelineViewSet(
    ProjectScopedViewMixin,
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    viewsets.GenericViewSet,
):
    """Mỗi lần lưu tạo phiên bản mới; không sửa phiên bản cũ → giữ được lịch sử."""

    serializer_class = GuidelineSerializer
    required_capabilities = {"list": Cap.VIEW_GUIDELINES, "*": Cap.MANAGE_QUALITY_CATALOG}

    def get_queryset(self) -> Any:
        return Guideline.objects.filter(project=self.project).select_related("created_by")

    def perform_create(self, serializer):
        with transaction.atomic():
            # Khoá dòng Project để hai người lưu cùng lúc không tạo trùng số phiên bản.
            Project.objects.select_for_update().get(pk=self.project.pk)
            last = Guideline.objects.filter(project=self.project).aggregate(v=Max("version"))["v"]
            guideline = serializer.save(project=self.project, created_by=self.request.user, version=(last or 0) + 1)
        ActivityLog.record(
            project=self.project,
            actor=self.request.user,
            action="guideline.publish",
            target=guideline,
            after={"version": guideline.version},
        )


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class ProjectNotificationsView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/notifications/ — Thông báo hợp nhất (sự kiện cá nhân, cảnh báo hạn, thông báo chung)."""

    required_capabilities = {"*": Cap.VIEW_PROJECT}

    def get(self, request, project_id):
        user = request.user
        now = timezone.now()
        items: list[dict[str, Any]] = []
        can_annotate = self.has_cap(Cap.ANNOTATE_JOBS)

        # 1. Thông báo cá nhân đã lưu trong DB (giữ các mục ghim chờ xử lý kể cả > 50, chặn giới hạn an toàn 200 mục + 40 mục thường)
        base_persisted_qs = UserNotification.objects.filter(recipient=user, project=self.project).select_related("job")
        pinned_persisted = list(base_persisted_qs.filter(is_pinned_pending=True)[:200])
        other_persisted = list(base_persisted_qs.filter(is_pinned_pending=False)[:40])
        persisted = [*pinned_persisted, *other_persisted]
        notified_deadline_job_ids = {
            n.job_id for n in persisted if n.category == UserNotification.Category.DEADLINE and n.job_id
        }
        for n in persisted:
            if n.action_url:
                action_url = n.action_url
            elif n.job_id:
                action_url = (
                    f"/projects/{self.project.pk}/annotator/jobs/{n.job_id}"
                    if can_annotate
                    else f"/projects/{self.project.pk}/jobs"
                )
            else:
                action_url = f"/projects/{self.project.pk}"
            items.append({
                "id": f"sys-{n.id}",
                "notification_id": n.id,
                "source": "system",
                "category": n.category,
                "title": n.title,
                "body": n.body,
                "job_id": n.job_id,
                "action_url": action_url,
                "is_read": n.is_read,
                "is_pinned_pending": n.is_pinned_pending,
                "created_at": format_rfc3339_utc(n.created_at),
            })

        # 2. Cảnh báo job sắp / quá hạn (<= 24h) theo phạm vi từng vai trò
        if user.notify_deadline:
            cutoff = now + timedelta(hours=24)
            seen_deadline_jobs: set[int] = set(notified_deadline_job_ids)

            def _append_deadline(job: Job, action_url: str, suffix: str) -> None:
                if job.id in seen_deadline_jobs or job.deadline is None:
                    return
                seen_deadline_jobs.add(job.id)
                overdue = job.deadline < now
                hours = max(1, round(abs((job.deadline - now).total_seconds()) / 3600))
                items.append({
                    "id": f"due-{self.project.id}-{job.id}",
                    "notification_id": None,
                    "source": "deadline",
                    "category": UserNotification.Category.DEADLINE,
                    "title": f"{job.name} đã quá hạn" if overdue else f"{job.name} sắp đến hạn",
                    "body": (
                        f"Quá hạn {hours} giờ — {suffix}" if overdue else f"Còn {hours} giờ — {suffix}"
                    ),
                    "job_id": job.id,
                    "action_url": action_url,
                    "is_read": False,
                    "is_pinned_pending": True,
                    "created_at": format_rfc3339_utc(job.updated_at),
                })

            if can_annotate:
                for j in Job.objects.filter(
                    project=self.project,
                    annotator=user,
                    status__in=ACTIVE_ANNOTATOR_STATUSES,
                    deadline__isnull=False,
                    deadline__lte=cutoff,
                ).order_by("deadline", "id")[:8]:
                    _append_deadline(j, f"/projects/{self.project.id}/annotator/jobs/{j.id}", "ưu tiên xử lý ngay.")

            if self.has_cap(Cap.PERFORM_QC1):
                for j in Job.objects.filter(
                    project=self.project,
                    qc1_reviewer=user,
                    status__in=[JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING],
                    deadline__isnull=False,
                    deadline__lte=cutoff,
                ).order_by("deadline", "id")[:8]:
                    _append_deadline(j, f"/projects/{self.project.id}/qc1/work", "cần kiểm tra QC1 trước hạn.")

            if self.has_cap(Cap.PERFORM_AUDIT):
                qc2_job_ids = list(
                    AuditSample.objects.filter(
                        audit__project=self.project,
                        audit__status=Audit.Status.IN_PROGRESS,
                        auditor=user,
                        result=AuditSample.Result.PENDING,
                    ).values_list("job_id", flat=True)
                )
                if qc2_job_ids:
                    for j in Job.objects.filter(
                        pk__in=qc2_job_ids, deadline__isnull=False, deadline__lte=cutoff
                    ).order_by("deadline", "id")[:8]:
                        _append_deadline(j, f"/projects/{self.project.id}/qc2/work", "mẫu QC2 sắp/quá hạn.")

            if self.has_cap(Cap.MANAGE_JOBS):
                for j in Job.objects.filter(
                    project=self.project,
                    status__in=OPEN_STATUSES,
                    deadline__isnull=False,
                    deadline__lte=cutoff,
                ).order_by("deadline", "id")[:6]:
                    url = (
                        f"/projects/{self.project.id}/jobs?"
                        f"{'overdue=1' if (j.deadline is not None and j.deadline < now) else 'due_soon=1'}"
                    )
                    _append_deadline(j, url, "job sắp/quá hạn.")

        # 3. Thông báo organization (Announcement) phù hợp vai trò / team — lọc trước rồi mới cắt 20 mục
        visible_announcements = _visible_announcements(
            self.project, user, can_see_all=self.has_cap(Cap.SEND_ANNOUNCEMENT)
        )[:20]
        read_ann_ids = set(
            AnnouncementRead.objects.filter(
                user=user,
                announcement_id__in=[a.id for a in visible_announcements],
            ).values_list("announcement_id", flat=True)
        )
        for a in visible_announcements:
            sender_name = a.sender.get_full_name() or a.sender.username if a.sender else "Hệ thống"
            items.append({
                "id": f"ann-{a.id}",
                "notification_id": None,
                "source": "announcement",
                "category": UserNotification.Category.ANNOUNCEMENT,
                "title": f"Thông báo từ {sender_name}",
                "body": a.content,
                "job_id": None,
                "action_url": f"/projects/{self.project.id}/announcements",
                "is_read": a.sender_id == user.id or a.id in read_ann_ids,
                "is_pinned_pending": False,
                "created_at": format_rfc3339_utc(a.created_at),
            })

        items.sort(key=lambda x: x["created_at"] or "", reverse=True)
        pinned = [x for x in items if not x["is_read"] and x["is_pinned_pending"]]
        rest = [x for x in items if not (not x["is_read"] and x["is_pinned_pending"])]
        visible = pinned + rest[: max(0, 50 - len(pinned))]

        unread_count = sum(1 for item in items if not item["is_read"])
        return Response({
            "all_count": len(items),
            "unread_count": unread_count,
            "items": visible,
        })


@extend_schema(request=OpenApiTypes.OBJECT, responses={200: OpenApiTypes.OBJECT})
class MarkNotificationsReadView(ProjectScopedViewMixin, APIView):
    """POST /api/projects/{id}/notifications/mark-read/ — Đánh dấu đã đọc (một hoặc tất cả)."""

    required_capabilities = {"*": Cap.VIEW_PROJECT}

    def post(self, request, project_id):
        if not isinstance(request.data, Mapping):
            raise ValidationError("Dữ liệu yêu cầu không hợp lệ.")
        notif_id = request.data.get("notification_id")
        if notif_id is not None:
            if isinstance(notif_id, str):
                raw = notif_id.strip()
                if raw.startswith("due-"):
                    return Response({"updated": 0})
                if raw.startswith("ann-"):
                    ann_pk = parse_int_param(raw[4:], "notification_id")
                    visible = _visible_announcements(
                        self.project,
                        request.user,
                        can_see_all=self.has_cap(Cap.SEND_ANNOUNCEMENT),
                    )
                    if not any(a.pk == ann_pk for a in visible):
                        return Response({"updated": 0})
                    _, created = AnnouncementRead.objects.get_or_create(
                        announcement_id=ann_pk, user=request.user
                    )
                    return Response({"updated": 1 if created else 0})
                sys_pk = parse_int_param(raw[4:] if raw.startswith("sys-") else raw, "notification_id")
            else:
                sys_pk = parse_int_param(notif_id, "notification_id")

            updated = UserNotification.objects.filter(
                pk=sys_pk,
                recipient=request.user,
                project=self.project,
                is_read=False,
            ).update(is_read=True)
            return Response({"updated": updated})

        # Đánh dấu đọc tất cả: giữ nguyên thông báo đang ghim chờ xử lý (is_pinned_pending=True)
        updated = UserNotification.objects.filter(
            recipient=request.user,
            project=self.project,
            is_read=False,
            is_pinned_pending=False,
        ).update(is_read=True)

        visible_announcements = _visible_announcements(
            self.project, request.user, can_see_all=self.has_cap(Cap.SEND_ANNOUNCEMENT)
        )
        candidate_ann_ids = [a.id for a in visible_announcements if a.sender_id != request.user.id]
        if candidate_ann_ids:
            already_read = set(
                AnnouncementRead.objects.filter(
                    user=request.user, announcement_id__in=candidate_ann_ids
                ).values_list("announcement_id", flat=True)
            )
            to_create = [
                AnnouncementRead(announcement_id=aid, user=request.user)
                for aid in candidate_ann_ids
                if aid not in already_read
            ]
            if to_create:
                AnnouncementRead.objects.bulk_create(to_create, ignore_conflicts=True)
                updated += len(to_create)
        return Response({"updated": updated})
