"""Retención: borra lo que es registro (no datos del usuario) pasado su plazo.

Tarea diaria `common.tasks.apply_retention`.

| Qué | Variable | Por defecto |
|---|---|---|
| Auditoría (`AuditEvent`) | AUDIT_RETENTION_DAYS | 365 días |
| Notificaciones de las tareas (`TaskNotification`) | NOTIFICATION_RETENTION_DAYS | 90 días |
| Avisos descartados (`Notice`) | NOTIFICATION_RETENTION_DAYS | 90 días |
| Registro de uso del LLM (`assistant.LLMRequest`) | LLM_REQUEST_RETENTION_DAYS | 90 días |
| Dispositivos push sin ningún envío correcto | PUSH_STALE_DAYS | 60 días |

0 en una variable: se conserva siempre. Los datos de la app (entrenos, apuestas, gastos...) no se tocan nunca aquí.
"""

from datetime import timedelta

from django.apps import apps
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

DEFAULTS = {
    "AUDIT_RETENTION_DAYS": 365,
    "NOTIFICATION_RETENTION_DAYS": 90,
    "LLM_REQUEST_RETENTION_DAYS": 90,
    "PUSH_STALE_DAYS": 60,
}


def days(name: str) -> int:
    from . import app_settings

    if name in app_settings.REGISTRY:  # cambiable desde «Ajustes»
        return int(app_settings.get(name))
    return int(getattr(settings, name, DEFAULTS[name]))


def plan(now=None) -> list[tuple[str, object]]:
    """(nombre, queryset a borrar) de cada regla activa."""
    now = now or timezone.now()
    rules = []

    def cutoff(name):
        value = days(name)
        return now - timedelta(days=value) if value > 0 else None

    if (when := cutoff("AUDIT_RETENTION_DAYS")) is not None:
        rules.append(("auditoría", apps.get_model("common", "AuditEvent").objects.filter(created_at__lt=when)))
    if (when := cutoff("NOTIFICATION_RETENTION_DAYS")) is not None:
        rules.append(
            ("notificaciones", apps.get_model("common", "TaskNotification").objects.filter(created_at__lt=when))
        )
        rules.append(("avisos descartados", apps.get_model("common", "Notice").objects.filter(dismissed_at__lt=when)))
    if (when := cutoff("LLM_REQUEST_RETENTION_DAYS")) is not None and apps.is_installed("assistant"):
        rules.append(("uso del LLM", apps.get_model("assistant", "LLMRequest").objects.filter(created_at__lt=when)))
    if (when := cutoff("PUSH_STALE_DAYS")) is not None:
        stale = Q(last_success_at__isnull=True, created_at__lt=when) | Q(last_success_at__lt=when)
        rules.append(("dispositivos push sin uso", apps.get_model("common", "PushSubscription").objects.filter(stale)))
    return rules


def apply(now=None, *, dry_run: bool = False) -> dict[str, int]:
    result = {}
    for name, queryset in plan(now):
        result[name] = queryset.count() if dry_run else queryset.delete()[0]
    return result
