"""Notificaciones push (Web Push con VAPID) a los navegadores y WebApps instaladas de cada usuario.

Lo que ya se notifica en la app se manda también por push, según los ajustes del usuario (PushSettings):

- `notifications.notify()` (tareas: copias, errores...): `notify_rows(filas)`, lo llama `notify` al crear las filas.
- Los avisos que genera el LLM (`Notice`): `notify_notices(avisos)`, lo llama `notices.generate`.
- El modelo antiguo de betting y fin (`Notification`): `connect_legacy(modelo)` (post_save) y `notify_legacy(filas)`
  desde `corelib.pipelines.notify`, que usa bulk_create.

El envío va en una tarea de Celery (`common.tasks.send_push`), después del commit: una petición no espera a los
servidores de push. La clave VAPID es WEB_PUSH_VAPID_SECRET_KEY (32 bytes en base64url; `orq env` la genera como el
resto de secretos); sin ella no hay push y la app funciona igual.

El texto del push pasa por los servidores de Apple o Google y sale en la pantalla bloqueada: sin `preview`, solo dice
de dónde viene («Copia de seguridad»), nunca cifras ni detalles.
"""

import base64
import json
import logging
from datetime import datetime, time

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import PushSettings, PushSubscription

log = logging.getLogger(__name__)

# Gravedad de cada nivel (TaskNotification: info/success/warn/error; Notice: info/warn/neg).
SEVERITY = {"success": 0, "info": 0, "warn": 1, "error": 2, "neg": 2}
TTL = 24 * 3600  # si el dispositivo está apagado más de un día, el push se descarta
MAX_FAILURES = 5  # fallos seguidos (que no sean 404/410) antes de dar la suscripción por perdida
BODY_MAX = 140


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def secret_key() -> str:
    return getattr(settings, "WEB_PUSH_VAPID_SECRET_KEY", "") or ""


def enabled() -> bool:
    try:
        return bool(public_key())
    except ValueError:
        return False


def public_key() -> str:
    """Clave pública VAPID (punto sin comprimir en base64url) que el navegador usa para suscribirse."""
    raw = secret_key()
    if not raw:
        return ""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    try:
        data = _unb64(raw)
        if len(data) != 32:
            raise ValueError("no son 32 bytes")
        key = ec.derive_private_key(int.from_bytes(data, "big"), ec.SECP256R1())
    except Exception as exc:  # noqa: BLE001 - base64 inválido, longitud o valor fuera de la curva
        raise ValueError("WEB_PUSH_VAPID_SECRET_KEY no es una clave EC P-256 en base64url") from exc
    return _b64(key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))


def contact() -> str:
    return getattr(settings, "WEB_PUSH_CONTACT", "") or f"mailto:admin@{settings.APP_NAME}.local"


def settings_for(owner_sub: str) -> PushSettings:
    found = PushSettings.objects.filter(owner_sub=owner_sub).first()
    return found or PushSettings(owner_sub=owner_sub)


def in_quiet_hours(prefs: PushSettings, now: datetime | None = None) -> bool:
    start, end = prefs.quiet_start, prefs.quiet_end
    if not start or not end or start == end:
        return False
    current: time = timezone.localtime(now or timezone.now()).time()
    if start < end:
        return start <= current < end
    return current >= start or current < end  # cruza la medianoche (p. ej. 23:00–08:00)


def wanted(prefs: PushSettings, *, kind: str, level: str) -> bool:
    """kind: «notice» (avisos del LLM: lo que el usuario debe atender) o «task» (lo que hacen las tareas)."""
    severity = SEVERITY.get(level, 0)
    if prefs.mode == PushSettings.Mode.OFF:
        return False
    if prefs.mode == PushSettings.Mode.ALL:
        return True
    if prefs.mode == PushSettings.Mode.PROBLEMS:
        return severity >= 2 if kind == "task" else severity >= 1
    return kind == "notice" or severity >= 1  # DEFAULT: avisos y lo que va mal


def url_for(link: str) -> str:
    """Ruta del frontal: «avisos» va dentro de la app (/<app>/avisos); una que empieza por «/» se respeta."""
    # La ruta base del frontal (APP_BASE en app.config.ts): /<app> salvo que la app diga otra (zero-toil: "").
    base = getattr(settings, "HUB_APP_BASE", f"/{settings.HUB_APP_ID}")
    if not link:
        return f"{base}/notificaciones"
    return link if link.startswith("/") else f"{base}/{link}"


def payload(prefs: PushSettings, *, source: str, title: str, body: str, link: str, tag: str) -> dict:
    if prefs.preview:
        text = " ".join(body.split())
        return {
            "title": title[:120],
            "body": text[:BODY_MAX] + ("…" if len(text) > BODY_MAX else ""),
            "url": url_for(link),
            "tag": tag,
        }
    return {"title": settings.APP_TITLE, "body": f"Nueva notificación: {source}", "url": url_for(link), "tag": tag}


def queue(owner_sub: str, item: dict, *, kind: str, level: str) -> bool:
    """Encola el push de una notificación si el usuario lo quiere y tiene dispositivos. Devuelve si se encoló."""
    if not enabled() or not PushSubscription.objects.filter(owner_sub=owner_sub).exists():
        return False
    prefs = settings_for(owner_sub)
    if not wanted(prefs, kind=kind, level=level) or in_quiet_hours(prefs):
        return False
    data = payload(prefs, **item)
    urgency = "high" if SEVERITY.get(level, 0) >= 2 else "normal"
    from . import tasks

    transaction.on_commit(lambda: tasks.send_push.delay(owner_sub, data, urgency))
    return True


def notify_rows(rows) -> None:
    for n in rows:
        queue(
            n.owner_sub,
            {"source": n.source, "title": n.title, "body": n.message, "link": n.link, "tag": f"t{n.pk}"},
            kind="task",
            level=n.level,
        )


def notify_notices(notices) -> None:
    for n in notices:
        queue(
            n.owner_sub,
            {"source": "Avisos", "title": n.title, "body": n.detail, "link": n.link or "avisos", "tag": f"n{n.pk}"},
            kind="notice",
            level=n.level,
        )


def notify_legacy(rows) -> None:
    from . import notifications

    for n in rows:
        row = notifications._legacy_row(n)
        queue(
            n.owner_sub,
            {"source": row["source"], "title": row["title"], "body": n.message, "link": "", "tag": row["id"]},
            kind="task",
            level=row["level"],
        )


def connect_legacy(label: str) -> None:
    """Push al crear una fila del modelo antiguo («app_label.Modelo») con .create()/.save(); bulk_create no manda
    post_save y pasa por notify_legacy. La referencia en texto vale aunque las apps aún no estén cargadas."""
    from django.db.models.signals import post_save

    def _created(sender, instance, created, **kwargs):
        if created:
            notify_legacy([instance])

    post_save.connect(_created, sender=label, weak=False, dispatch_uid=f"push-legacy-{label}")


def _send(sub: PushSubscription, data: dict, urgency: str) -> None:
    from py_vapid import Vapid02
    from pywebpush import webpush

    webpush(
        subscription_info={"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}},
        data=json.dumps(data, ensure_ascii=False),
        # Vapid02: la cabecera de RFC 8292 («vapid t=…, k=…»), la que pide Apple
        vapid_private_key=Vapid02.from_raw(secret_key().encode()),
        vapid_claims={"sub": contact()},
        ttl=TTL,
        headers={"Urgency": urgency},
        timeout=10,
    )


def deliver(owner_sub: str, data: dict, urgency: str = "normal") -> dict:
    """Manda `data` a todos los dispositivos del usuario. Las suscripciones caducadas (404/410) se borran."""
    from pywebpush import WebPushException

    sent = dropped = failed = 0
    for sub in PushSubscription.objects.filter(owner_sub=owner_sub):
        try:
            _send(sub, data, urgency)
        except WebPushException as exc:
            status = getattr(exc.response, "status_code", None)
            if status in (404, 410) or sub.failures + 1 >= MAX_FAILURES:
                sub.delete()
                dropped += 1
            else:
                PushSubscription.objects.filter(pk=sub.pk).update(failures=sub.failures + 1)
                failed += 1
            log.warning(
                "push no entregado", extra={"status": status, "device": sub.device, "dropped": status in (404, 410)}
            )
            continue
        PushSubscription.objects.filter(pk=sub.pk).update(failures=0, last_success_at=timezone.now())
        sent += 1
    return {"sent": sent, "dropped": dropped, "failed": failed}
