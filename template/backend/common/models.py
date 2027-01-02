from django.db import models


class AbstractProfile(models.Model):
    """Perfil local de un usuario del hub. El usuario es el `sub` del token OIDC; no hay usuario compartido."""

    sub = models.CharField("sub (OIDC)", max_length=255, unique=True)
    email = models.EmailField("email", blank=True)
    name = models.CharField("nombre", max_length=255, blank=True)
    username = models.CharField("usuario", max_length=150, blank=True)
    # Instrucciones personales para el asistente de IA de esta app (se suman al prompt de la app).
    assistant_prompt = models.TextField("instrucciones para el asistente", blank=True)
    created_at = models.DateTimeField("alta", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado", auto_now=True)
    last_seen_at = models.DateTimeField("última visita", null=True, blank=True)

    class Meta:
        abstract = True

    def __str__(self):
        return self.name or self.username or self.email or self.sub


class OwnedModel(models.Model):
    """Fila que pertenece a un usuario: en lugar de una FK a un usuario compartido, el `sub` de OIDC."""

    owner_sub = models.CharField("propietario (sub)", max_length=255, db_index=True)

    class Meta:
        abstract = True


class Notice(OwnedModel):
    """Aviso que el LLM genera leyendo los datos del usuario (common/notices.py)."""

    class Level(models.TextChoices):
        INFO = "info", "Información"
        WARN = "warn", "Atención"
        NEG = "neg", "Urgente"

    title = models.CharField("título", max_length=200)
    detail = models.TextField("detalle", blank=True)
    level = models.CharField("nivel", max_length=8, choices=Level.choices, default=Level.INFO)
    link = models.CharField("enlace", max_length=200, blank=True, help_text="Ruta del frontal donde resolverlo.")
    created_at = models.DateTimeField("generado", auto_now_add=True)
    dismissed_at = models.DateTimeField("descartado", null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "pk"]
        verbose_name = "aviso"
        verbose_name_plural = "avisos"

    def __str__(self):
        return self.title


class NoticeSettings(OwnedModel):
    """Cada cuánto se generan los avisos de un usuario (por defecto, la cadencia del proyecto)."""

    class Unit(models.TextChoices):
        MINUTES = "minutes", "minutos"
        HOURS = "hours", "horas"
        DAYS = "days", "días"
        WEEKS = "weeks", "semanas"

    enabled = models.BooleanField("activos", default=True)
    cadence_value = models.PositiveIntegerField("cada", default=1)
    cadence_unit = models.CharField("unidad", max_length=8, choices=Unit.choices, default=Unit.DAYS)
    last_run_at = models.DateTimeField("última generación", null=True, blank=True)
    next_run_at = models.DateTimeField("próxima generación", null=True, blank=True)
    running = models.BooleanField("generando", default=False)
    last_error = models.TextField("último error", blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner_sub"], name="notice_settings_owner_unique")]
        verbose_name = "ajustes de avisos"
        verbose_name_plural = "ajustes de avisos"

    def __str__(self):
        return f"{self.owner_sub}: cada {self.cadence_value} {self.get_cadence_unit_display()}"


class TaskNotification(OwnedModel):
    """Lo que hacen las tareas periódicas (common/notifications.py): avisos generados, copias de seguridad, quinielas,
    recordatorios enviados, errores… Se listan en «Notificaciones» y cada una tiene su detalle."""

    class Level(models.TextChoices):
        INFO = "info", "Información"
        SUCCESS = "success", "Correcto"
        WARN = "warn", "Atención"
        ERROR = "error", "Error"

    source = models.CharField("origen", max_length=80, help_text="La tarea que la generó.")
    level = models.CharField("nivel", max_length=8, choices=Level.choices, default=Level.INFO)
    title = models.CharField("título", max_length=200)
    message = models.TextField("detalle", blank=True)
    data = models.JSONField("datos", default=dict, blank=True)
    link = models.CharField("enlace", max_length=200, blank=True, help_text="Ruta del frontal relacionada.")
    created_at = models.DateTimeField("alta", auto_now_add=True, db_index=True)
    read_at = models.DateTimeField("leída", null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["owner_sub", "read_at"])]
        verbose_name = "notificación"
        verbose_name_plural = "notificaciones"

    def __str__(self):
        return self.title


class PushSubscription(OwnedModel):
    """Un navegador o una WebApp instalada que recibe notificaciones push (Web Push, common/push.py)."""

    endpoint = models.URLField("endpoint", max_length=1000, unique=True)
    p256dh = models.CharField("clave p256dh", max_length=200)
    auth = models.CharField("clave auth", max_length=100)
    device = models.CharField("dispositivo", max_length=200, blank=True, help_text="Del User-Agent, para reconocerlo.")
    created_at = models.DateTimeField("alta", auto_now_add=True)
    last_success_at = models.DateTimeField("último envío", null=True, blank=True)
    failures = models.PositiveSmallIntegerField("fallos seguidos", default=0)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "suscripción push"
        verbose_name_plural = "suscripciones push"

    def __str__(self):
        return self.device or self.endpoint[:60]


class PushSettings(OwnedModel):
    """Qué notificaciones de un usuario llegan por push y cómo se ven en la pantalla bloqueada."""

    class Mode(models.TextChoices):
        ALL = "all", "Todas"
        DEFAULT = "default", "Avisos y problemas"
        PROBLEMS = "problems", "Solo problemas"
        OFF = "off", "Ninguna"

    mode = models.CharField("qué se envía", max_length=10, choices=Mode.choices, default=Mode.DEFAULT)
    preview = models.BooleanField(
        "mostrar el contenido",
        default=False,
        help_text="Sin marcar, el push solo dice de dónde viene (en la pantalla bloqueada no se ve el detalle).",
    )
    quiet_start = models.TimeField("silencio desde", null=True, blank=True)
    quiet_end = models.TimeField("silencio hasta", null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner_sub"], name="push_settings_owner_unique")]
        verbose_name = "ajustes de push"
        verbose_name_plural = "ajustes de push"

    def __str__(self):
        return f"{self.owner_sub}: {self.get_mode_display()}"


class AuditEvent(models.Model):
    """Registro de auditoría (common/audit.py): quién hizo qué, sobre qué, cuándo y desde dónde. Solo escrituras,
    logins y exportaciones; nunca el contenido de las peticiones."""

    class Action(models.TextChoices):
        CREATE = "create", "Crear"
        UPDATE = "update", "Modificar"
        DELETE = "delete", "Borrar"
        ACTION = "action", "Acción"
        LOGIN = "login", "Inicio de sesión"
        LOGIN_FAILED = "login_failed", "Inicio de sesión fallido"
        EXPORT = "export", "Exportación de datos"

    created_at = models.DateTimeField("fecha", auto_now_add=True, db_index=True)
    actor_sub = models.CharField("quién (sub)", max_length=255, blank=True, db_index=True)
    actor_name = models.CharField("quién", max_length=150, blank=True)
    action = models.CharField("acción", max_length=16, choices=Action.choices)
    channel = models.CharField("canal", max_length=10, help_text="api, admin, mcp o auth.")
    method = models.CharField("método", max_length=8)
    path = models.CharField("ruta", max_length=300)
    resource = models.CharField("recurso", max_length=120, blank=True, help_text="La vista o el modelo afectado.")
    object_id = models.CharField("objeto", max_length=64, blank=True)
    status = models.PositiveSmallIntegerField("respuesta")
    ip = models.GenericIPAddressField("IP", null=True, blank=True)
    user_agent = models.CharField("navegador", max_length=200, blank=True)
    request_id = models.CharField("id de petición", max_length=64, blank=True)
    duration_ms = models.PositiveIntegerField("duración (ms)", default=0)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["actor_sub", "created_at"])]
        verbose_name = "evento de auditoría"
        verbose_name_plural = "auditoría"

    def __str__(self):
        return f"{self.actor_name or self.actor_sub or 'anónimo'} · {self.get_action_display()} · {self.path}"


class AppSetting(models.Model):
    """Valor de un parámetro de la app cambiado desde «Ajustes» (common/app_settings.py). Sin fila, manda el de
    settings (variable de entorno o su valor por defecto). Es de la app, no de un usuario: lo cambia un
    administrador."""

    key = models.CharField("parámetro", max_length=100, unique=True)
    value = models.JSONField("valor")
    updated_at = models.DateTimeField("actualizado", auto_now=True)
    updated_by = models.CharField("cambiado por", max_length=255, blank=True)

    class Meta:
        ordering = ["key"]
        verbose_name = "ajuste de la app"
        verbose_name_plural = "ajustes de la app"

    def __str__(self):
        return f"{self.key} = {self.value}"
