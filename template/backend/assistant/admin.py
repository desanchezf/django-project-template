import json

import requests
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin import helpers
from django.db.models import Avg, Count, Sum
from django.shortcuts import redirect
from django.utils.html import format_html

from . import crypto
from .models import Conversation, LLMModel, LLMRequest, Prompt


@admin.register(LLMModel)
class LLMModelAdmin(admin.ModelAdmin):
    list_display = ("name", "display_name", "kind", "is_default", "is_active", "position")
    list_editable = ("is_default", "is_active", "position")
    list_filter = ("kind", "is_active")
    search_fields = ("name", "display_name")
    actions = ["import_from_ollama"]

    @admin.action(description="Añadir los modelos instalados en Ollama")
    def import_from_ollama(self, request, queryset=None):
        try:
            resp = requests.get(f"{settings.OLLAMA_URL}/api/tags", timeout=5)
            resp.raise_for_status()
        except requests.RequestException as exc:
            return self.message_user(request, f"Ollama no responde en {settings.OLLAMA_URL}: {exc}", messages.ERROR)
        created = []
        for m in resp.json().get("models", []):
            name = m.get("name", "")
            if not name or "embed" in name:  # los de embeddings no sirven para chat
                continue
            families = m.get("details", {}).get("families") or []
            kind = (
                LLMModel.Kind.VISION
                if "vl" in name or "clip" in families or "mllama" in families
                else LLMModel.Kind.CHAT
            )
            _, new = LLMModel.objects.get_or_create(name=name, defaults={"kind": kind})
            if new:
                created.append(name)
        self.message_user(request, f"Añadidos: {', '.join(created)}" if created else "No había modelos nuevos.")

    def changelist_view(self, request, extra_context=None):
        # La acción no necesita selección: se puede lanzar con la lista vacía
        if (
            request.method == "POST"
            and request.POST.get("action") == "import_from_ollama"
            and not request.POST.getlist(helpers.ACTION_CHECKBOX_NAME)
        ):
            self.import_from_ollama(request)
            return redirect(request.get_full_path())
        return super().changelist_view(request, extra_context)


@admin.register(Prompt)
class PromptAdmin(admin.ModelAdmin):
    list_display = ("key", "description", "customized", "updated_at")
    readonly_fields = ("key", "description", "customized", "default_text_block", "updated_at")
    fields = ("key", "description", "text", "customized", "default_text_block", "updated_at")
    actions = ["restore_default"]

    def has_add_permission(self, request):
        return False  # salen del código (assistant.prompts.defaults)

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="texto por defecto")
    def default_text_block(self, obj):
        return format_html('<pre style="white-space:pre-wrap;margin:0">{}</pre>', obj.default_text)

    def save_model(self, request, obj, form, change):
        obj.customized = obj.text.strip() != obj.default_text.strip()
        super().save_model(request, obj, form, change)

    @admin.action(description="Restaurar el texto por defecto")
    def restore_default(self, request, queryset):
        for p in queryset:
            p.text, p.customized = p.default_text, False
            p.save(update_fields=["text", "customized", "updated_at"])
        self.message_user(request, f"Restaurados: {queryset.count()}.")


def _pretty(blob) -> str:
    if blob is None:
        return "—"
    try:
        data = crypto.decrypt(blob)
    except ValueError as exc:
        return f"No se puede mostrar: {exc}."
    return json.dumps(data, ensure_ascii=False, indent=2)


@admin.register(LLMRequest)
class LLMRequestAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "user_sub",
        "source",
        "model",
        "status",
        "latency_ms",
        "prompt_tokens",
        "completion_tokens",
        "tokens_per_second",
    )
    list_filter = ("status", "model", "source", "endpoint", "created_at")
    search_fields = ("user_sub", "model", "error")
    date_hierarchy = "created_at"
    exclude = ("request_enc", "response_enc")
    readonly_fields = ("request_block", "response_block")
    change_list_template = "admin/assistant/llmrequest/change_list.html"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in self.model._meta.fields if f.name not in self.exclude] + list(self.readonly_fields)

    @admin.display(description="petición")
    def request_block(self, obj):
        return format_html(
            '<pre style="white-space:pre-wrap;max-height:40em;overflow:auto">{}</pre>', _pretty(obj.request_enc)
        )

    @admin.display(description="respuesta")
    def response_block(self, obj):
        return format_html(
            '<pre style="white-space:pre-wrap;max-height:40em;overflow:auto">{}</pre>', _pretty(obj.response_enc)
        )

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context)
        try:
            qs = response.context_data["cl"].queryset
        except AttributeError, KeyError:
            return response
        totals = qs.aggregate(
            requests=Count("id"),
            prompt=Sum("prompt_tokens"),
            completion=Sum("completion_tokens"),
            latency=Avg("latency_ms"),
            tps=Avg("tokens_per_second"),
        )
        response.context_data["usage_totals"] = totals
        response.context_data["log_encrypted"] = crypto.enabled()
        return response


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    """Solo lectura: las conversaciones son de cada usuario y se gestionan desde el frontal."""

    list_display = ("__str__", "owner_sub", "message_count", "updated_at")
    search_fields = ("title", "owner_sub")
    readonly_fields = ("owner_sub", "title", "messages_view", "created_at", "updated_at")
    exclude = ("messages", "confirms")

    @admin.display(description="mensajes")
    def message_count(self, obj):
        return len(obj.messages)

    @admin.display(description="conversación")
    def messages_view(self, obj):
        return format_html(
            "<pre style='white-space:pre-wrap'>{}</pre>",
            "\n\n".join(f"{m.get('role')}: {m.get('content')}" for m in obj.messages),
        )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
