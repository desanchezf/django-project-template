"""Notificaciones: lo que hacen las tareas periódicas, para el apartado «Notificaciones» del frontal.

Una tarea deja constancia con `notify`:

    notifications.notify("Copia de seguridad", "Copia hecha", "3 bases de datos, 120 MB…", level="success")

Sin `owner_sub` va a todos los usuarios con perfil (las tareas de sistema no son de nadie en concreto).

Las apps que ya tenían su propio modelo de avisos de sistema (betting y fin: `Notification` con kind, message, read…)
lo declaran con `configure(legacy="betting_tracker.Notification")` y el listado los mezcla con estas, por fecha.
"""

from dataclasses import dataclass

from django.apps import apps
from django.db.models import Q
from django.utils import timezone

from . import push
from .models import TaskNotification

PAGE = 50
TITLE_MAX = 120

LEGACY_SOURCES = {
    "system": "Sistema",
    "source": "Fuente de datos",
    "forecast": "Pronóstico",
    "drift": "Deriva del modelo",
    "convergence": "Convergencia",
    "rejected_report": "Informe rechazado",
    "signal": "Señal",
    "candidate": "Candidato",
}


@dataclass
class Config:
    legacy: str = ""  # "app_label.Modelo" con owner_sub, kind, message, object_ref, read, created_at


CONFIG = Config()


def configure(*, legacy: str = "") -> None:
    CONFIG.legacy = legacy
    if legacy:
        push.connect_legacy(legacy)  # push también de las filas del modelo antiguo


def _legacy_model():
    return apps.get_model(CONFIG.legacy) if CONFIG.legacy else None


def recipients() -> list[str]:
    from .auth import profile_model

    return list(profile_model().objects.order_by("sub").values_list("sub", flat=True))


def notify(
    source: str,
    title: str,
    message: str = "",
    *,
    level: str = TaskNotification.Level.INFO,
    data: dict | None = None,
    link: str = "",
    owner_sub: str | None = None,
) -> list[TaskNotification]:
    subs = [owner_sub] if owner_sub else recipients()
    rows = TaskNotification.objects.bulk_create(
        TaskNotification(
            owner_sub=sub,
            source=source[:80],
            level=level,
            title=title[:200],
            message=message,
            data=data or {},
            link=link[:200],
        )
        for sub in subs
    )
    push.notify_rows(rows)  # y por push, según los ajustes de cada usuario (common/push.py)
    return rows


# --- Lectura para la API: las propias y las del modelo antiguo de la app, con el mismo formato -----------------


def _own_row(n: TaskNotification, *, full: bool = False) -> dict:
    row = {
        "id": f"t{n.pk}",
        "source": n.source,
        "level": n.level,
        "title": n.title,
        "created_at": n.created_at,
        "read": n.read_at is not None,
        "link": n.link,
    }
    if full:
        row |= {"message": n.message, "data": n.data, "read_at": n.read_at}
    else:
        row["summary"] = n.message[:200]
    return row


def _legacy_title(message: str) -> str:
    first = message.strip().split("\n", 1)[0]
    for stop in (": ", ". "):  # «Falló la captura de cuotas de oddspapi: …» → hasta los dos puntos
        if stop in first[:TITLE_MAX]:
            first = first.split(stop, 1)[0]
            break
    return first[:TITLE_MAX].rstrip() + ("…" if len(first) > TITLE_MAX else "")


def _legacy_level(kind: str, message: str) -> str:
    if message.startswith("Resuelto"):
        return TaskNotification.Level.SUCCESS
    if kind == "source" or message.startswith("Falló"):
        return TaskNotification.Level.ERROR
    if message.startswith("Alerta") or kind in ("drift", "rejected_report"):
        return TaskNotification.Level.WARN
    return TaskNotification.Level.INFO


def _legacy_row(n, *, full: bool = False) -> dict:
    row = {
        "id": f"s{n.pk}",
        "source": LEGACY_SOURCES.get(n.kind, n.kind),
        "level": _legacy_level(n.kind, n.message),
        "title": _legacy_title(n.message),
        "created_at": n.created_at,
        "read": n.read,
        "link": "",
    }
    if full:
        row |= {"message": n.message, "data": {"referencia": n.object_ref} if n.object_ref else {}, "read_at": None}
    else:
        row["summary"] = n.message[:200]
    return row


def listing(owner_sub: str, *, before=None, unread: bool = False, query: str = "") -> dict:
    """Una página (las `PAGE` más recientes antes de `before`) y cuántas quedan sin leer."""
    own = TaskNotification.objects.filter(owner_sub=owner_sub)
    unread_count = own.filter(read_at__isnull=True).count()
    if before:
        own = own.filter(created_at__lt=before)
    if unread:
        own = own.filter(read_at__isnull=True)
    if query:
        own = own.filter(Q(title__icontains=query) | Q(message__icontains=query) | Q(source__icontains=query))
    rows = [_own_row(n) for n in own[: PAGE + 1]]

    Legacy = _legacy_model()
    if Legacy is not None:
        old = Legacy.objects.filter(owner_sub=owner_sub)
        unread_count += old.filter(read=False).count()
        if before:
            old = old.filter(created_at__lt=before)
        if unread:
            old = old.filter(read=False)
        if query:
            old = old.filter(message__icontains=query)
        rows += [_legacy_row(n) for n in old.order_by("-created_at", "-pk")[: PAGE + 1]]

    rows.sort(key=lambda r: r["created_at"], reverse=True)
    page, more = rows[:PAGE], len(rows) > PAGE
    return {"items": page, "unread": unread_count, "next_before": page[-1]["created_at"] if more and page else None}


def _find(owner_sub: str, uid: str):
    kind, pk = uid[:1], uid[1:]
    if not pk.isdigit():
        return None, None
    if kind == "t":
        return "t", TaskNotification.objects.filter(owner_sub=owner_sub, pk=pk).first()
    Legacy = _legacy_model()
    if kind == "s" and Legacy is not None:
        return "s", Legacy.objects.filter(owner_sub=owner_sub, pk=pk).first()
    return None, None


def detail(owner_sub: str, uid: str) -> dict | None:
    kind, n = _find(owner_sub, uid)
    if n is None:
        return None
    return _own_row(n, full=True) if kind == "t" else _legacy_row(n, full=True)


def mark_read(owner_sub: str, uid: str) -> bool:
    kind, n = _find(owner_sub, uid)
    if n is None:
        return False
    if kind == "t" and n.read_at is None:
        n.read_at = timezone.now()
        n.save(update_fields=["read_at"])
    elif kind == "s" and not n.read:
        n.read = True
        n.save(update_fields=["read"])
    return True


def mark_all_read(owner_sub: str) -> int:
    count = TaskNotification.objects.filter(owner_sub=owner_sub, read_at__isnull=True).update(read_at=timezone.now())
    Legacy = _legacy_model()
    if Legacy is not None:
        count += Legacy.objects.filter(owner_sub=owner_sub, read=False).update(read=True)
    return count
