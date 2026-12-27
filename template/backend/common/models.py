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
