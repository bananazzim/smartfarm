from django.contrib import admin

from .models import AnalysisProject, ProjectSensor


class ProjectSensorInline(admin.TabularInline):
    model = ProjectSensor
    extra = 0


@admin.register(AnalysisProject)
class AnalysisProjectAdmin(admin.ModelAdmin):
    list_display = ("name", "data_kind", "source_filename", "center_label", "updated_at")
    list_filter = ("data_kind",)
    readonly_fields = ("source_sha256", "source_encoding", "summary", "created_at", "updated_at")
    exclude = ("source_text",)
    inlines = [ProjectSensorInline]
