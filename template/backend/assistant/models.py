from django.db import models
from django.db.models import Q


class LLMModel(models.Model):
    """Modelo de Ollama que puede usar la app. Sin ninguno dado de alta se usan LLM_MODEL y LLM_VISION_MODEL."""

    class Kind(models.TextChoices):
        CHAT = "chat", "Chat"
        VISION = "vision", "Visión (imágenes)"

    name = models.CharField(
        "identificador", max_length=200, unique=True, help_text="Nombre en Ollama, p. ej. qwen2.5:7b."
    )
    display_name = models.CharField("nombre visible", max_length=200, blank=True)
    kind = models.CharField("tipo", max_length=10, choices=Kind, default=Kind.CHAT)
    is_default = models.BooleanField(
        "predeterminado", default=False, help_text="El que se usa para su tipo si no se elige otro. Solo uno por tipo."
    )
    is_active = models.BooleanField("activo", default=True)
    position = models.PositiveSmallIntegerField("orden", default=0)
    notes = models.TextField("notas", blank=True)

    class Meta:
        ordering = ["kind", "position", "name"]
        verbose_name = "modelo"
        verbose_name_plural = "modelos"
        constraints = [
            models.UniqueConstraint(
                fields=["kind"], condition=Q(is_default=True), name="assistant_one_default_per_kind"
            )
        ]

    def __str__(self):
        return self.display_name or self.name

    def save(self, *args, **kwargs):
        if self.is_default:  # marcar uno quita la marca al anterior del mismo tipo
            LLMModel.objects.filter(kind=self.kind, is_default=True).exclude(pk=self.pk).update(is_default=False)
        super().save(*args, **kwargs)


class Prompt(models.Model):
    """Texto que se manda al modelo. Se crean solos con el texto del código (`sync_default_prompts`); al editarlo
    queda personalizado y deja de seguir al código hasta que se restaura."""

    key = models.SlugField("clave", max_length=50, unique=True)
    description = models.CharField("descripción", max_length=300, blank=True)
    text = models.TextField("texto")
    default_text = models.TextField("texto por defecto", blank=True, editable=False)
    customized = models.BooleanField("personalizado", default=False, editable=False)
    updated_at = models.DateTimeField("actualizado", auto_now=True)

    class Meta:
        ordering = ["key"]
        verbose_name = "prompt"
        verbose_name_plural = "prompts"

    def __str__(self):
        return self.key


class LLMRequest(models.Model):
    """Una llamada al modelo. Las métricas van en claro para listar y agregar sin descifrar; la petición y la
    respuesta, cifradas (`assistant.crypto`). Es el registro que llevaba aduana."""

    class Status(models.TextChoices):
        COMPLETED = "completed", "Completada"
        FAILED = "failed", "Fallida"

    created_at = models.DateTimeField("fecha", auto_now_add=True, db_index=True)
    user_sub = models.CharField("usuario (sub)", max_length=255, blank=True, db_index=True)
    source = models.CharField("origen", max_length=50, blank=True, help_text="Función de la app que hizo la llamada.")
    endpoint = models.CharField("tipo de llamada", max_length=20)
    model = models.CharField("modelo", max_length=200)
    status = models.CharField("estado", max_length=10, choices=Status)
    http_status = models.PositiveSmallIntegerField("HTTP", null=True, blank=True)
    error = models.CharField("error", max_length=300, blank=True)
    request_enc = models.BinaryField("petición (cifrada)", null=True, blank=True)
    response_enc = models.BinaryField("respuesta (cifrada)", null=True, blank=True)
    request_bytes = models.PositiveIntegerField("bytes de la petición", default=0)
    response_bytes = models.PositiveIntegerField("bytes de la respuesta", null=True, blank=True)
    latency_ms = models.PositiveIntegerField("latencia (ms)", null=True, blank=True)
    ollama_total_ms = models.PositiveIntegerField("tiempo en Ollama (ms)", null=True, blank=True)
    ollama_load_ms = models.PositiveIntegerField("carga del modelo (ms)", null=True, blank=True)
    prompt_tokens = models.PositiveIntegerField("tokens de entrada", null=True, blank=True)
    completion_tokens = models.PositiveIntegerField("tokens de salida", null=True, blank=True)
    tokens_per_second = models.FloatField("tokens/s", null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "petición al modelo"
        verbose_name_plural = "peticiones al modelo"

    def __str__(self):
        return f"{self.model} · {self.created_at:%Y-%m-%d %H:%M}"


class Conversation(models.Model):
    """Conversación con el asistente de un usuario, para retomarla. Los mensajes van tal cual los pinta el frontal
    (texto, pasos de las herramientas, avisos); `confirms` es el estado de los borrados pendientes por token."""

    owner_sub = models.CharField("usuario (sub)", max_length=255, db_index=True)
    title = models.CharField("título", max_length=200, blank=True)
    messages = models.JSONField("mensajes", default=list, blank=True)
    confirms = models.JSONField("confirmaciones", default=dict, blank=True)
    # Texto de los mensajes en minúsculas, para buscar sin recorrer el JSON
    search_text = models.TextField(blank=True, editable=False)
    created_at = models.DateTimeField("creada", auto_now_add=True)
    updated_at = models.DateTimeField("actualizada", auto_now=True, db_index=True)

    class Meta:
        ordering = ["-updated_at"]
        verbose_name = "conversación"
        verbose_name_plural = "conversaciones"

    def __str__(self):
        return self.title or f"Conversación {self.pk}"

    def save(self, *args, **kwargs):
        # Texto de cada mensaje y nombres de sus adjuntos (el texto de los adjuntos no entra en la búsqueda)
        texts = [
            " ".join(
                [
                    str(m.get("content", "")),
                    *(str(a.get("name", "")) for a in m.get("attachments") or [] if isinstance(a, dict)),
                ]
            ).strip()
            for m in self.messages
            if isinstance(m, dict)
        ]
        self.search_text = "\n".join([self.title, *texts]).lower()
        if not self.title:
            first = next((t for m, t in zip(self.messages, texts, strict=False) if m.get("role") == "user"), "")
            self.title = " ".join(first.split())[:80]
        super().save(*args, **kwargs)
