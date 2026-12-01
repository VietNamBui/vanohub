from typing import Any

from rest_framework.pagination import PageNumberPagination


class StandardPagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = "page_size"
    max_page_size = 500


class OptionalPagination(StandardPagination):
    """Chỉ phân trang khi client truyền `?page=` hoặc `?page_size=`; mặc định giữ nguyên mảng `T[]`."""

    def paginate_queryset(self, queryset: Any, request: Any, view: Any = None) -> list[Any] | None:
        params = request.query_params
        has_page = self.page_query_param in params
        has_size = bool(self.page_size_query_param and self.page_size_query_param in params)
        if not has_page and not has_size:
            return None
        return super().paginate_queryset(queryset, request, view=view)
