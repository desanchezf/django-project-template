"""Piezas del admin comunes a las apps.

En el hub solo entran al admin los administradores (grupo OIDC `hub-admins` o el superusuario local), así que no
se filtra por usuario: el `owner_sub` se ve y se exporta como una columna más.
"""

from django.contrib import admin
from django.db import models
from import_export import resources
from import_export.admin import ImportExportModelAdmin
from import_export.formats.base_formats import CSV

from .models import AppSetting, AuditEvent, Notice, NoticeSettings, PushSettings, PushSubscription, TaskNotification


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


@admin.register(PushSubscription)
class PushSubscriptionAdmin(admin.ModelAdmin):
    list_display = ["device", "owner_sub", "created_at", "last_success_at", "failures"]
    search_fields = ["device", "owner_sub"]
    readonly_fields = ["endpoint", "p256dh", "auth", "created_at", "last_success_at", "failures"]


@admin.register(PushSettings)
class PushSettingsAdmin(admin.ModelAdmin):
    list_display = ["owner_sub", "mode", "preview", "quiet_start", "quiet_end"]


@admin.register(AppSetting)
class AppSettingAdmin(admin.ModelAdmin):
    """Lo normal es cambiarlos desde «Ajustes» del frontal, que valida cada valor."""

    list_display = ["key", "value", "updated_at", "updated_by"]
    search_fields = ["key"]
    readonly_fields = ["updated_at", "updated_by"]


@admin.register(AuditEvent)
class AuditEventAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    """Registro inalterable: se consulta, no se edita ni se borra a mano (lo borra la retención)."""

    list_display = ["created_at", "actor_name", "action", "channel", "method", "path", "status", "ip"]
    list_filter = ["action", "channel", "method"]
    search_fields = ["actor_name", "actor_sub", "path", "resource", "object_id", "ip"]
    date_hierarchy = "created_at"

    def has_delete_permission(self, request, obj=None):
        return False
