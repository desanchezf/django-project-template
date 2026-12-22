import json

from django.conf import settings
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from . import usage
from .models import Conversation, LLMModel, LLMRequest


def chat_models() -> list[dict]:
    """Modelos de chat activos; sin ninguno en el admin, el de LLM_MODEL."""
    rows = list(
        LLMModel.objects.filter(kind=LLMModel.Kind.CHAT, is_active=True).values("name", "display_name", "is_default")
    )
    if not rows:
        rows = [{"name": settings.LLM_MODEL, "display_name": "", "is_default": True}]
    return [{"name": r["name"], "label": r["display_name"] or r["name"], "is_default": r["is_default"]} for r in rows]


class ModelsView(APIView):
    """GET /api/assistant/models/: modelos que se pueden elegir en el chat y el predeterminado."""

    def get(self, request):
        return Response({"models": chat_models(), "default": usage.default_model()})


class UsageView(APIView):
    """GET /api/assistant/usage/?days=30: uso del modelo del usuario de la petición (el de todos, en el admin)."""

    def get(self, request):
        try:
            days = min(max(int(request.query_params.get("days", 30)), 1), 365)
        except ValueError:
            days = 30
        return Response(usage.summary(LLMRequest.objects.filter(user_sub=request.user.sub), days))


# --- Conversaciones guardadas (el frontal las guarda tras cada respuesta y las retoma desde la lista) ----------------

MAX_MESSAGES = 500
MAX_BYTES = 2_000_000


class _ConversationIn(serializers.Serializer):
    title = serializers.CharField(max_length=200, required=False, allow_blank=True)
    messages = serializers.ListField(child=serializers.DictField(), required=False, max_length=MAX_MESSAGES)
    confirms = serializers.DictField(child=serializers.CharField(max_length=500), required=False)

    def validate_messages(self, value):
        for m in value:
            if m.get("role") not in ("user", "assistant") or not isinstance(m.get("content"), str):
                raise serializers.ValidationError("Cada mensaje necesita role (user o assistant) y content.")
        if len(json.dumps(value)) > MAX_BYTES:
            raise serializers.ValidationError("La conversación es demasiado larga.")
        return value


def _summary(c: Conversation) -> dict:
    return {"id": c.pk, "title": str(c), "updated_at": c.updated_at, "messages": len(c.messages)}


def _detail(c: Conversation) -> dict:
    return {**_summary(c), "created_at": c.created_at, "messages": c.messages, "confirms": c.confirms}


class ConversationsView(APIView):
    """GET /api/assistant/conversations/?q=: las del usuario, la última primero. POST: guarda una nueva."""

    def get(self, request):
        rows = Conversation.objects.filter(owner_sub=request.user.sub)
        if q := request.query_params.get("q", "").strip().lower():
            rows = rows.filter(search_text__contains=q)
        return Response([_summary(c) for c in rows.defer("confirms", "search_text")[:200]])

    def post(self, request):
        data = _ConversationIn(data=request.data)
        data.is_valid(raise_exception=True)
        c = Conversation.objects.create(owner_sub=request.user.sub, **data.validated_data)
        return Response(_detail(c), status=status.HTTP_201_CREATED)


class ConversationView(APIView):
    """GET, PATCH (título, mensajes o confirmaciones) y DELETE de una conversación del usuario."""

    def _get(self, request, pk):
        return get_object_or_404(Conversation, pk=pk, owner_sub=request.user.sub)

    def get(self, request, pk):
        return Response(_detail(self._get(request, pk)))

    def patch(self, request, pk):
        c = self._get(request, pk)
        data = _ConversationIn(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        for field, value in data.validated_data.items():
            setattr(c, field, value.strip() if field == "title" else value)
        c.save()
        return Response(_detail(c))

    def delete(self, request, pk):
        self._get(request, pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
