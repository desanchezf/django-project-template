from django.conf import settings
from rest_framework.response import Response
from rest_framework.views import APIView

from . import usage
from .models import LLMModel, LLMRequest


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
