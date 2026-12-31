"""Registro de auditoría: quién hizo qué, sobre qué, cuándo y desde dónde (modelo `AuditEvent`).

`AuditMiddleware` apunta cada escritura (POST, PUT, PATCH, DELETE) de la API, del admin y de MCP, y cada login
(bien o mal) del login local. Nunca guarda el cuerpo de la petición ni la respuesta: solo la ruta, la vista, el id del
objeto de la URL, el código de respuesta, la IP y el navegador. Las lecturas no se apuntan en la base de datos (serían
la mayoría de las filas): cada petición a la API deja una línea de log JSON (`logger common.usage`: usuario, método,
vista, código y duración) que Loki recoge para los paneles de uso de Grafana.

Cada evento sale también como línea de log (`logger common.audit`), y `AuditCollector` publica en /metrics lo que hay
en la tabla (eventos de las últimas 24 h, usuarios activos, logins fallidos). Se calcula desde la base de datos y no con
contadores en memoria: con varios workers de gunicorn cada uno tendría los suyos y cada scrape leería uno distinto.

Lo que se conserva: AUDIT_RETENTION_DAYS (common/retention.py).
"""

import logging
import time
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from . import context

log = logging.getLogger("common.audit")
usage_log = logging.getLogger("common.usage")

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# Rutas que no son acciones del usuario o que se apuntan aparte (el login, desde LoginView).
SKIP = ("/api/auth/login/", "/health", "/metrics", "/static/", "/media/")


def client_ip(request) -> str | None:
    # Detrás de nginx (frontend) y, en el Mac mini, de tailscale serve: la IP real es la primera de X-Forwarded-For.
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    ip = forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR", "")
    return ip or None


def actor(request) -> tuple[str, str]:
    """(sub, nombre) de quien hace la petición: usuario del hub (token) o usuario de Django (admin)."""
    user = getattr(request, "user", None)
    if not user or not getattr(user, "is_authenticated", False):
        return "", ""
    sub = getattr(user, "sub", "")
    if sub:
        claims = getattr(user, "claims", {}) or {}
        return sub, claims.get("preferred_username") or claims.get("name") or ""
    username = user.get_username()
    return f"django:{username}", username


def channel_for(path: str) -> str:
    for prefix, name in (("/api/", "api"), ("/admin/", "admin"), ("/mcp", "mcp"), ("/oidc/", "auth")):
        if path.startswith(prefix):
            return name
    return "otro"


def action_for(request, status: int) -> str:
    from .models import AuditEvent

    method, path = request.method, request.path
    if path.startswith("/admin/login/"):  # el login del admin: 302 si entra, 200 (el formulario otra vez) si no
        return AuditEvent.Action.LOGIN if status in (301, 302) else AuditEvent.Action.LOGIN_FAILED
    if method == "DELETE":
        return AuditEvent.Action.DELETE
    if method in ("PUT", "PATCH"):
        return AuditEvent.Action.UPDATE
    if path.startswith("/admin/"):
        end = path.rstrip("/").rsplit("/", 1)[-1]
        return {
            "add": AuditEvent.Action.CREATE,
            "change": AuditEvent.Action.UPDATE,
            "delete": AuditEvent.Action.DELETE,
        }.get(end, AuditEvent.Action.ACTION)
    # POST a una colección (/api/x/) crea; a un objeto o a una acción (/api/x/3/archivar/), es una acción.
    return (
        AuditEvent.Action.ACTION if _object_id(getattr(request, "resolver_match", None)) else AuditEvent.Action.CREATE
    )


def _object_id(match) -> str:
    if not match:
        return ""
    for key in ("pk", "id", "uid", "object_id"):
        if key in match.kwargs:
            return str(match.kwargs[key])[:64]
    return str(next(iter(match.kwargs.values()), ""))[:64] if match.kwargs else ""


def _resource(match) -> str:
    if not match:
        return ""
    return (match.view_name or match._func_path or "")[:120]


def record(
    request,
    *,
    action: str,
    status: int,
    started: float | None = None,
    actor_sub: str = "",
    actor_name: str = "",
    channel: str = "",
    resource: str = "",
    object_id: str = "",
) -> None:
    """Guarda un evento. Si falla (p. ej. la base de datos), solo se avisa en el log: la petición no se rompe."""
    from .models import AuditEvent

    if not actor_sub and not actor_name:
        actor_sub, actor_name = actor(request)
    match = getattr(request, "resolver_match", None)
    event = {
        "actor_sub": actor_sub[:255],
        "actor_name": actor_name[:150],
        "action": action,
        "channel": channel or channel_for(request.path),
        "method": request.method[:8],
        "path": request.path[:300],
        "resource": resource or _resource(match),
        "object_id": object_id or _object_id(match),
        "status": status,
        "ip": client_ip(request),
        "user_agent": request.headers.get("User-Agent", "")[:200],
        "request_id": (context.request_id.get() or "")[:64],
        "duration_ms": int((time.monotonic() - started) * 1000) if started else 0,
    }
    try:
        AuditEvent.objects.create(**event)
    except Exception:  # noqa: BLE001
        log.exception("no se pudo guardar el evento de auditoría")
    log.info("auditoría", extra={"audit": {k: v for k, v in event.items() if k != "user_agent"}})


class AuditMiddleware:
    """Después de AuthenticationMiddleware: en la respuesta, request.user ya es el usuario de DRF o del admin."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        started = time.monotonic()
        response = self.get_response(request)
        path = request.path
        if not getattr(settings, "AUDIT_ENABLED", True) or path.startswith(SKIP):
            return response
        if path.startswith("/api/"):
            sub, name = actor(request)
            usage = {
                "user": name or sub[:12] or "anónimo",
                "method": request.method,
                "view": _resource(getattr(request, "resolver_match", None)) or path[:120],
                "status": response.status_code,
                "ms": int((time.monotonic() - started) * 1000),
            }
            usage_log.info("uso", extra={"usage": usage})
        if request.method in WRITE_METHODS and channel_for(path) != "otro":
            # Un 4xx también es una acción (intentada): queda con su código. Los 401 sin usuario no dicen nada.
            if response.status_code == 401 and not actor(request)[0]:
                return response
            record(
                request, action=action_for(request, response.status_code), status=response.status_code, started=started
            )
        return response


class AuditCollector:
    """/metrics: lo que dice la tabla de auditoría (se recalcula como mucho una vez por minuto)."""

    ttl = 60
    NAMES = [
        ("hub_audit_events_24h", "Eventos de auditoría de las últimas 24 h por acción, canal y usuario"),
        ("hub_audit_active_users", "Usuarios distintos con alguna acción en la ventana (1d, 7d, 30d)"),
        ("hub_audit_login_failures_1h", "Logins fallidos en la última hora"),
        ("hub_audit_last_event_timestamp_seconds", "Último evento de auditoría de cada usuario"),
    ]

    def __init__(self):
        self._cache: list = []
        self._at = 0.0

    def describe(self):
        from prometheus_client.core import GaugeMetricFamily

        for name, doc in self.NAMES:
            yield GaugeMetricFamily(name, doc)

    def collect(self):
        if time.monotonic() - self._at > self.ttl or not self._cache:
            try:
                self._cache = list(self.build())
                self._at = time.monotonic()
            except Exception:  # noqa: BLE001 — sin base de datos /metrics sigue respondiendo
                log.exception("métricas de auditoría")
        yield from self._cache

    def build(self):
        from django.db.models import Count, Max
        from prometheus_client.core import GaugeMetricFamily

        from .models import AuditEvent

        now = timezone.now()
        doc = dict(self.NAMES)
        events = GaugeMetricFamily(
            "hub_audit_events_24h", doc["hub_audit_events_24h"], labels=["action", "channel", "user"]
        )
        rows = (
            AuditEvent.objects.filter(created_at__gte=now - timedelta(hours=24))
            .values("action", "channel", "actor_name", "actor_sub")
            .annotate(n=Count("id"))
        )
        for row in rows:
            user = row["actor_name"] or row["actor_sub"][:12] or "anónimo"
            events.add_metric([row["action"], row["channel"], user], row["n"])
        yield events

        active = GaugeMetricFamily("hub_audit_active_users", doc["hub_audit_active_users"], labels=["window"])
        for window, days in (("1d", 1), ("7d", 7), ("30d", 30)):
            users = (
                AuditEvent.objects.filter(created_at__gte=now - timedelta(days=days))
                .exclude(actor_sub="")
                .values("actor_sub")
                .distinct()
                .count()
            )
            active.add_metric([window], users)
        yield active

        failures = AuditEvent.objects.filter(
            action=AuditEvent.Action.LOGIN_FAILED, created_at__gte=now - timedelta(hours=1)
        ).count()
        yield GaugeMetricFamily("hub_audit_login_failures_1h", doc["hub_audit_login_failures_1h"], value=failures)

        last = GaugeMetricFamily(
            "hub_audit_last_event_timestamp_seconds", doc["hub_audit_last_event_timestamp_seconds"], labels=["user"]
        )
        recent = (
            AuditEvent.objects.filter(created_at__gte=now - timedelta(days=30))
            .exclude(actor_sub="")
            .values("actor_sub", "actor_name")
            .annotate(at=Max("created_at"))
        )
        for row in recent:
            last.add_metric([row["actor_name"] or row["actor_sub"][:12]], row["at"].timestamp())
        yield last


def register_metrics() -> None:
    """Una vez por proceso (CommonConfig.ready)."""
    from prometheus_client import REGISTRY

    if not any(isinstance(c, AuditCollector) for c in list(REGISTRY._collector_to_names)):
        REGISTRY.register(AuditCollector())
