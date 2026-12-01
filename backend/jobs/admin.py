from django.contrib import admin

from .models import AnnotationSubmission, Job, ObjectCountLog


@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    list_display = [
        "name",
        "project",
        "dataset",
        "batch",
        "status",
        "annotator",
        "qc1_reviewer",
        "deadline",
        "rework_round",
        "is_escalated",
        "is_locked",
        "cvat_job_id",
    ]
    list_filter = ["project", "status", "is_escalated", "is_locked"]
    search_fields = ["name", "cvat_job_id"]
    autocomplete_fields = ["annotator", "qc1_reviewer"]


@admin.register(AnnotationSubmission)
class AnnotationSubmissionAdmin(admin.ModelAdmin):
    list_display = ["job", "annotator", "round", "submitted_at", "detected_at", "object_count", "source"]
    list_filter = ["source", "round"]
    search_fields = ["job__name", "job__cvat_job_id"]


@admin.register(ObjectCountLog)
class ObjectCountLogAdmin(admin.ModelAdmin):
    list_display = ["job", "annotator", "counted_at", "object_count", "kind"]
    list_filter = ["kind"]
    search_fields = ["job__name", "job__cvat_job_id"]
