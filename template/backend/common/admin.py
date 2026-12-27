"""Piezas del admin comunes a las apps (de core.admin y core.importexport de apps-hub).

En el hub solo entran al admin los administradores (grupo OIDC `hub-admins` o el superusuario local), así que no
se filtra por usuario como en apps-hub: el `owner_sub` se ve y se exporta como una columna más.
"""

from django.contrib import admin
from django.db import models
from import_export import resources
from import_export.admin import ImportExportModelAdmin
from import_export.formats.base_formats import CSV

from .models import Notice, NoticeSettings, TaskNotification


class ReadOnlyAdminMixin:
    """Datos que genera el sistema (ingestas, evaluaciones): se consultan y se borran, no se editan."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_import_permission(self, request):
        return False


def csv_resource_for(model):
    exclude = [f.name for f in model._meta.fields if isinstance(f, (models.ImageField, models.FileField))]
    meta = type("Meta", (), {"model": model, "exclude": exclude, "skip_unchanged": True, "report_skipped": True})
    return type(f"{model.__name__}Resource", (resources.ModelResource,), {"Meta": meta})


class CsvImportExportAdmin(ImportExportModelAdmin):
    """Importar y exportar CSV desde el admin (los ficheros adjuntos no viajan en el CSV)."""

    formats = [CSV]

    def get_resource_classes(self, request=None):
        if getattr(self, "resource_classes", None):
            return self.resource_classes
        return [csv_resource_for(self.model)]


@admin.register(Notice)
class NoticeAdmin(admin.ModelAdmin):
    list_display = ["title", "level", "owner_sub", "created_at", "dismissed_at"]
    list_filter = ["level"]
    search_fields = ["title", "detail"]


@admin.register(NoticeSettings)
class NoticeSettingsAdmin(admin.ModelAdmin):
    list_display = ["owner_sub", "enabled", "cadence_value", "cadence_unit", "last_run_at", "next_run_at", "running"]
    readonly_fields = ["last_run_at", "running", "last_error"]


@admin.register(TaskNotification)
class TaskNotificationAdmin(admin.ModelAdmin):
    list_display = ["title", "source", "level", "owner_sub", "created_at", "read_at"]
    list_filter = ["level", "source"]
    search_fields = ["title", "message"]
