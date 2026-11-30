from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from django.db import transaction
from django.db.models import Count, Max, Q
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
from ..notifications import batch_deadline_impact_map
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


def build_dynamic_deadline_items(
    project: Project,
    user: Any,
    *,
    has_cap: Any,
    now: Any,
    exclude_job_ids: set[int] | None = None,
) -> list[dict[str, Any]]:
    """Tính danh sách cảnh báo hạn động (<= 24h hoặc quá hạn) theo vai trò, kèm mức độ ảnh hưởng task/dự án."""
    if not getattr(user, "notify_deadline", True):
        return []
    cutoff = now + timedelta(hours=24)
    seen_deadline_jobs: set[int] = set(exclude_job_ids or ())
    collected: list[tuple[Job, str, str, str]] = []

    def _collect(job: Job, action_url: str, suffix: str, role_key: str) -> None:
        if job.id in seen_deadline_jobs or job.deadline is None:
            return
        seen_deadline_jobs.add(job.id)
        collected.append((job, action_url, suffix, role_key))

    if has_cap(Cap.ANNOTATE_JOBS):
        for j in (
            Job.objects.select_related("batch")
            .filter(
                project=project,
                annotator=user,
                status__in=ACTIVE_ANNOTATOR_STATUSES,
                deadline__isnull=False,
                deadline__lte=cutoff,
            )
            .order_by("deadline", "id")[:8]
        ):
            _collect(j, f"/projects/{project.id}/annotator/jobs/{j.id}", "ưu tiên xử lý ngay.", "annotator")

    if has_cap(Cap.PERFORM_QC1):
        for j in (
            Job.objects.select_related("batch")
            .filter(
                project=project,
                qc1_reviewer=user,
                status__in=[JobStatus.PENDING_QC1, JobStatus.QC1_REVIEWING],
                deadline__isnull=False,
                deadline__lte=cutoff,
            )
            .order_by("deadline", "id")[:8]
        ):
            _collect(j, f"/projects/{project.id}/qc1/work", "cần kiểm tra QC1 trước hạn.", "qc1")

    if has_cap(Cap.PERFORM_AUDIT):
        qc2_job_ids = list(
            AuditSample.objects.filter(
                audit__project=project,
                audit__status=Audit.Status.IN_PROGRESS,
                auditor=user,
                result=AuditSample.Result.PENDING,
            ).values_list("job_id", flat=True)
        )
        if qc2_job_ids:
            for j in (
                Job.objects.select_related("batch")
                .filter(pk__in=qc2_job_ids, deadline__isnull=False, deadline__lte=cutoff)
                .order_by("deadline", "id")[:8]
            ):
                _collect(j, f"/projects/{project.id}/qc2/work", "mẫu QC2 sắp/quá hạn.", "qc2")

    if has_cap(Cap.MANAGE_JOBS):
        for j in (
            Job.objects.select_related("batch")
            .filter(
                project=project,
                status__in=OPEN_STATUSES,
                deadline__isnull=False,
                deadline__lte=cutoff,
            )
            .order_by("deadline", "id")[:6]
        ):
            url = (
                f"/projects/{project.id}/jobs?"
                f"{'overdue=1' if (j.deadline is not None and j.deadline < now) else 'due_soon=1'}"
            )
            _collect(j, url, "job sắp/quá hạn.", "pm")

    if not collected:
        return []

    impacts = batch_deadline_impact_map(project, [j for j, _, _, _ in collected], now)
    items: list[dict[str, Any]] = []
    for job, action_url, suffix, role_key in collected:
        assert job.deadline is not None
        overdue = job.deadline < now
        hours = max(1, round(abs((job.deadline - now).total_seconds()) / 3600))
        impact_txt = impacts.get(job.batch_id, "")
        base_body = f"Quá hạn {hours} giờ — {suffix}" if overdue else f"Còn {hours} giờ — {suffix}"
        body = f"{base_body} {impact_txt}".strip()
        items.append({
            "id": f"due-{project.id}-{job.id}",
            "notification_id": None,
            "source": "deadline",
            "category": UserNotification.Category.DEADLINE,
            "title": f"{job.name} đã quá hạn" if overdue else f"{job.name} sắp đến hạn",
            "body": body,
            "job_id": job.id,
            "batch_id": job.batch_id,
            "overdue": overdue,
            "role_key": role_key,
            "action_url": action_url,
            "is_read": False,
            "is_pinned_pending": True,
            "created_at": format_rfc3339_utc(job.updated_at),
            "at": job.deadline if overdue else job.updated_at,
        })
    return items


@extend_schema(responses={200: OpenApiTypes.OBJECT})
class ProjectNotificationsView(ProjectScopedViewMixin, APIView):
    """GET /api/projects/{id}/notifications/ — Thông báo hợp nhất (sự kiện cá nhân, cảnh báo hạn, thông báo chung)."""

    required_capabilities = {"*": Cap.VIEW_PROJECT}

    def get(self, request, project_id):
        user = request.user
        now = timezone.now()
        items: list[dict[str, Any]] = []
        can_annotate = self.has_cap(Cap.ANNOTATE_JOBS)

        # 1. Thông báo cá nhân đã lưu trong DB (giữ các mục ghim chờ xử lý kể cả > 50, chặn giới hạn hiển thị 200 mục ghim + 40 mục thường;
        # nhưng đếm tổng all_count/unread_count chính xác trên toàn bộ tập bản ghi trong DB)
        base_persisted_qs = UserNotification.objects.filter(recipient=user, project=self.project)
        persisted_counts = base_persisted_qs.aggregate(
            total=Count("id"),
            unread=Count("id", filter=Q(is_read=False)),
        )
        persisted_with_job_qs = base_persisted_qs.select_related("job")
        pinned_persisted = list(persisted_with_job_qs.filter(is_pinned_pending=True)[:200])
        other_persisted = list(persisted_with_job_qs.filter(is_pinned_pending=False)[:40])
        persisted = [*pinned_persisted, *other_persisted]
        # Chỉ ẩn cảnh báo hạn động nếu đã có thông báo hạn đang ghim (không ẩn bởi thông báo đổi deadline không ghim).
        if len(pinned_persisted) == 200:
            notified_deadline_job_ids = set(
                base_persisted_qs.filter(
                    category=UserNotification.Category.DEADLINE,
                    is_pinned_pending=True,
                    job_id__isnull=False,
                ).values_list("job_id", flat=True)
            )
        else:
            notified_deadline_job_ids = {
                n.job_id
                for n in pinned_persisted
                if n.category == UserNotification.Category.DEADLINE and n.job_id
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
        dynamic_deadline_items = build_dynamic_deadline_items(
            self.project,
            user,
            has_cap=self.has_cap,
            now=now,
            exclude_job_ids=notified_deadline_job_ids,
        )
        for due in dynamic_deadline_items:
            items.append({
                "id": due["id"],
                "notification_id": None,
                "source": "deadline",
                "category": UserNotification.Category.DEADLINE,
                "title": due["title"],
                "body": due["body"],
                "job_id": due["job_id"],
                "action_url": due["action_url"],
                "is_read": False,
                "is_pinned_pending": True,
                "created_at": due["created_at"],
            })

        # 3. Thông báo organization (Announcement) phù hợp vai trò / team — đếm đủ trên toàn bộ tập hiển thị, cắt 20 mục mới nhất cho feed
        all_visible_announcements = _visible_announcements(
            self.project, user, can_see_all=self.has_cap(Cap.SEND_ANNOUNCEMENT)
        )
        all_visible_ann_ids = [a.id for a in all_visible_announcements]
        read_ann_ids = (
            set(
                AnnouncementRead.objects.filter(
                    user=user,
                    announcement_id__in=all_visible_ann_ids,
                ).values_list("announcement_id", flat=True)
            )
            if all_visible_ann_ids
            else set()
        )
        total_ann_count = len(all_visible_announcements)
        unread_ann_count = sum(
            1
            for a in all_visible_announcements
            if a.sender_id != user.id and a.id not in read_ann_ids
        )
        visible_announcements = all_visible_announcements[:20]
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

        all_count = (persisted_counts["total"] or 0) + len(dynamic_deadline_items) + total_ann_count
        unread_count = (persisted_counts["unread"] or 0) + len(dynamic_deadline_items) + unread_ann_count
        return Response({
            "all_count": all_count,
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
