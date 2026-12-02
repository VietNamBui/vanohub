"""API Guideline theo Project (đồng bộ annotation guide của CVAT) — xem guides.py.

GET    /api/projects/{id}/project-guides/                          — project được xem guideline
GET    /api/projects/{id}/project-guides/{dataset}/                — guideline của project (đọc từ CVAT)
POST   /api/projects/{id}/project-guides/{dataset}/files/          — PM tải file lên (multipart "file")
GET    /api/projects/{id}/project-guides/{dataset}/files/{uuid}/   — tải nội dung file (qua VanoHub)
DELETE /api/projects/{id}/project-guides/{dataset}/files/{uuid}/   — PM xoá file
"""

from accounts.permissions import Cap, ProjectScopedViewMixin
from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from projects.models import ActivityLog
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from . import guides
from .client import CvatError, CvatNotFoundError, sanitize_cvat_gateway_error


def _cvat_error(exc):
    return Response({"detail": sanitize_cvat_gateway_error(exc)}, status=status.HTTP_502_BAD_GATEWAY)


class _GuideScope(ProjectScopedViewMixin, APIView):
    required_capabilities = {"*": Cap.VIEW_GUIDELINES}

    def dataset(self, dataset_id):
        """Project (Dataset) mà người gọi được xem; không được xem → 404 (không lộ project của người khác)."""
        return get_object_or_404(
            guides.visible_datasets(self.project, self.request.user, self.has_cap),
            pk=dataset_id,
        )


class ProjectGuideListView(_GuideScope):
    def get(self, request, project_id):
        rows = guides.visible_datasets(self.project, request.user, self.has_cap)
        return Response(
            {
                "can_upload": self.has_cap(Cap.MANAGE_QUALITY_CATALOG),
                "max_mb": guides.MAX_FILE_BYTES // (1024 * 1024),
                "types": sorted(guides.ALLOWED_TYPES),
                "projects": [{"id": d.pk, "name": d.name, "cvat_project_id": d.cvat_project_id} for d in rows],
            }
        )


class ProjectGuideDetailView(_GuideScope):
    def get(self, request, project_id, dataset_id):
        dataset = self.dataset(dataset_id)
        try:
            data = guides.read_guide(dataset)
        except CvatError as exc:
            return _cvat_error(exc)
        public = (settings.CVAT_PUBLIC_URL or "").rstrip("/")
        return Response(
            {
                "id": dataset.pk,
                "name": dataset.name,
                "cvat_url": f"{public}/projects/{dataset.cvat_project_id}/guide" if public else None,
                **data,
            }
        )


class ProjectGuideFilesView(_GuideScope):
    parser_classes = [MultiPartParser]
    required_capabilities = {"*": Cap.MANAGE_QUALITY_CATALOG}

    def post(self, request, project_id, dataset_id):
        dataset = self.dataset(dataset_id)
        upload = request.FILES.get("file")
        if upload is None:
            raise ValidationError({"file": "Chọn file guideline để tải lên."})
        content_type = (upload.content_type or "").split(";")[0].lower()
        if content_type not in guides.ALLOWED_TYPES:
            raise ValidationError({"file": "CVAT chỉ nhận file PDF hoặc ảnh JPG, PNG, WEBP, GIF."})
        if upload.size > guides.MAX_FILE_BYTES:
            raise ValidationError({"file": f"File tối đa {guides.MAX_FILE_BYTES // (1024 * 1024)} MB."})
        name = (upload.name or "guideline").rsplit("/", 1)[-1].rsplit("\\", 1)[-1][:200]
        try:
            uuid = guides.add_file(dataset, name, upload.read(), content_type)
        except CvatError as exc:
            return _cvat_error(exc)
        ActivityLog.record(
            project=self.project,
            actor=request.user,
            action="guideline.upload",
            target=dataset,
            after={"file": name, "asset": str(uuid)},
        )
        return Response({"uuid": uuid, "name": name}, status=status.HTTP_201_CREATED)


class ProjectGuideFileView(_GuideScope):
    required_capabilities = {
        "get": Cap.VIEW_GUIDELINES,
        "*": Cap.MANAGE_QUALITY_CATALOG,
    }

    def get(self, request, project_id, dataset_id, uuid):
        uuid = str(uuid)
        dataset = self.dataset(dataset_id)
        try:
            info = guides.file_in_guide(dataset, uuid)
            if info is None:
                return Response(
                    {"detail": "File không thuộc guideline của project này."},
                    status=404,
                )
            content, content_type = guides.CvatClient().download_guide_asset(uuid, guides.MAX_FILE_BYTES + 1024)
        except CvatNotFoundError:
            return Response({"detail": "File không còn trên CVAT."}, status=404)
        except CvatError as exc:
            return _cvat_error(exc)
        response = HttpResponse(content, content_type=content_type)
        response["Content-Disposition"] = f"inline; filename*=UTF-8''{_quote(info['name'])}"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    def delete(self, request, project_id, dataset_id, uuid):
        uuid = str(uuid)
        dataset = self.dataset(dataset_id)
        try:
            removed = guides.remove_file(dataset, uuid)
        except CvatError as exc:
            return _cvat_error(exc)
        if not removed:
            return Response({"detail": "File không thuộc guideline của project này."}, status=404)
        ActivityLog.record(
            project=self.project,
            actor=request.user,
            action="guideline.delete",
            target=dataset,
            after={"asset": uuid},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


def _quote(name):
    from urllib.parse import quote

    return quote(name, safe="")
