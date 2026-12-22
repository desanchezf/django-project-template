"""Asistente de la app: chat en el que el modelo usa las herramientas de la app (`<app>/mcp_tools.py`), de lectura y
de escritura, con el modelo de Ollama elegido. `POST /api/assistant/`. Los prompts (sistema, reglas, sugerencias)
se editan en el admin (app `assistant`) y cada llamada queda registrada en `assistant.LLMRequest`.

Sin estado en el servidor: el frontal manda la conversación (mensajes de usuario y del asistente) y recibe la
respuesta y los pasos (herramientas llamadas, con su resultado). Cada herramienta se ejecuta en nombre del usuario
de la petición, con las mismas validaciones y permisos que la API (ver `common.mcp.resource`).

Para que un modelo pequeño no estropee datos:
- los argumentos se validan contra el esquema de la herramienta antes de ejecutarla, y un opcional a null o vacío
  cuenta como no indicado; los errores vuelven al modelo para que corrija la llamada;
- borrar no borra: devuelve un borrado pendiente, firmado, que solo se ejecuta cuando el usuario pulsa «Confirmar»
  en la interfaz (`POST /api/assistant/confirm/`); el modelo no puede confirmarlo;
- las instrucciones le prohíben decir que ha cambiado algo que la herramienta no confirmó, y la respuesta lleva los
  pasos reales para que la interfaz muestre lo que de verdad se ha guardado.
"""

import json
import logging

from django.core import signing
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from assistant import prompts, usage
from assistant.views import chat_models

from . import mcp
from .llm import LLMUnavailable, get_llm

logger = logging.getLogger(__name__)

MAX_ROUNDS = 8  # vueltas modelo → herramientas por mensaje
MAX_HISTORY = 20  # mensajes de la conversación que se mandan al modelo
MAX_RESULT = 6000  # caracteres del resultado de una herramienta que ve el modelo
MAX_CONTEXT = 5 * 20_000 + 2_000  # hasta 5 adjuntos (common/attachments.MAX_CHARS) con su cabecera
CONTEXT_MESSAGES = 6  # mensajes recientes que llevan el texto de sus adjuntos; los anteriores, solo el nombre

RULES = prompts.RULES  # compatibilidad: el texto vigente es prompts.get("reglas")


# --- Validación de argumentos ---------------------------------------------------------------------------------------

_TYPES = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}


def clean_arguments(arguments) -> dict:
    """Un opcional a null o vacío es un opcional sin indicar (los modelos pequeños los mandan así)."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except json.JSONDecodeError:
            arguments = {}
    return {k: v for k, v in (arguments or {}).items() if v is not None and v != ""}


def validate_arguments(schema: dict, arguments: dict) -> list[str]:
    errors = []
    props = schema.get("properties", {})
    for name in schema.get("required", []):
        if name not in arguments:
            errors.append(f"falta el campo obligatorio '{name}'")
    for name, value in arguments.items():
        if name not in props:
            errors.append(f"campo desconocido '{name}' (válidos: {', '.join(props) or 'ninguno'})")
            continue
        expected = props[name].get("type")
        py = _TYPES.get(expected)
        if py and (not isinstance(value, py) or (expected in ("integer", "number") and isinstance(value, bool))):
            errors.append(f"'{name}' debe ser {expected}")
        elif "enum" in props[name] and value not in props[name]["enum"]:
            errors.append(f"'{name}' debe ser uno de {props[name]['enum']}")
    return errors


# --- Bucle ----------------------------------------------------------------------------------------------------------


def llm_tools() -> list[dict]:
    return [
        {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.input_schema}}
        for t in mcp.TOOLS.values()
    ]


def system_prompt() -> str:
    today = timezone.localdate()
    return "\n\n".join(filter(None, [prompts.get("sistema"), prompts.get("reglas"), f"Hoy es {today.isoformat()}."]))


CONFIRM_SALT = "common.assistant.confirm"
CONFIRM_MAX_AGE = 600  # segundos para confirmar un borrado


def run_tool(user, name: str, arguments) -> tuple[str, bool, dict | None]:
    """(resultado en texto, es_error, confirmación pendiente o None)."""
    t = mcp.TOOLS.get(name)
    if t is None:
        return f"Herramienta desconocida: {name}", True, None
    args = clean_arguments(arguments)
    if errors := validate_arguments(t.input_schema, args):
        return "Argumentos no válidos: " + "; ".join(errors), True, None
    try:
        with transaction.atomic():
            result = t.fn(user, **args)
    except Exception as exc:  # noqa: BLE001 — el error vuelve al modelo para que corrija la llamada
        logger.info("asistente: la herramienta %s falló: %s", name, exc)
        return f"Error: {exc}", True, None
    if isinstance(result, mcp.ConfirmRequired):
        token = signing.dumps({"sub": user.sub, "r": result.resource, "id": result.id}, salt=CONFIRM_SALT)
        text = f"Pendiente: {result.label}. No está borrado: el usuario lo confirma con el botón de la pantalla."
        return text, False, {"token": token, "label": result.label}
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
    return text[:MAX_RESULT], False, None


def model_messages(history: list[dict]) -> list[dict]:
    """La conversación tal como la ve el modelo: el texto de los adjuntos (`context`, ver common/attachments.py)
    va detrás del mensaje en los recientes; en los anteriores solo se nombran, para no llenar el contexto."""
    history = history[-MAX_HISTORY:]
    out = []
    for i, m in enumerate(history):
        content = m["content"]
        names = ", ".join(f"«{a.get('name', '')}»" for a in m.get("attachments") or [])
        if m.get("context") and i >= len(history) - CONTEXT_MESSAGES:
            content = f"{content}\n\n{m['context']}"
        elif names:
            content = f"{content}\n\n[Adjuntos: {names}; su contenido ya no está en la conversación]"
        out.append({"role": m["role"], "content": content})
    return out


def chat(user, history: list[dict], llm=None, model: str | None = None) -> dict:
    """Responde al último mensaje de `history` ([{"role": "user"|"assistant", "content": str, "context"?: str}])."""
    llm = llm or get_llm()
    with usage.as_source("asistente"):
        return _chat(user, history, llm, model)


def _chat(user, history: list[dict], llm, model: str | None) -> dict:
    tools = llm_tools()
    messages = [{"role": "system", "content": system_prompt()}, *model_messages(history)]
    steps = []
    for _ in range(MAX_ROUNDS):
        reply = llm.chat_tools(messages, tools, temperature=0.2, **({"model": model} if model else {}))
        calls = reply.get("tool_calls") or []
        if not calls:
            answer = reply.get("content", "").strip()
            return {"answer": answer, "steps": steps, "not_saved": _not_saved(steps)}
        messages.append(
            {
                "role": "assistant",
                "content": reply.get("content", ""),
                "tool_calls": [{"function": {"name": c["name"], "arguments": c["arguments"]}} for c in calls],
            }
        )
        for call in calls:
            result, is_error, confirm = run_tool(user, call["name"], call["arguments"])
            steps.append(
                {
                    "tool": call["name"],
                    "arguments": clean_arguments(call["arguments"]),
                    "result": result,
                    "is_error": is_error,
                    "write": call["name"] in mcp.WRITE_TOOLS,
                    **({"confirm": confirm} if confirm else {}),
                }
            )
            messages.append({"role": "tool", "tool_name": call["name"], "content": result})
    answer = "No he podido terminar: demasiados pasos. Prueba a pedirlo por partes."
    return {"answer": answer, "steps": steps, "not_saved": _not_saved(steps)}


def _not_saved(steps: list[dict]) -> list[dict]:
    """Escrituras que fallaron y el modelo no repitió bien. Van aparte de la respuesta para que la interfaz las
    muestre aunque el modelo conteste como si se hubiera hecho (pasa con modelos pequeños), y para que no vuelvan
    al modelo en el historial."""
    ok = {s["tool"] for s in steps if s["write"] and not s["is_error"]}
    return [
        {"tool": s["tool"], "error": s["result"][:300]}
        for s in steps
        if s["write"] and s["is_error"] and s["tool"] not in ok
    ]


class _Attachment(serializers.Serializer):
    name = serializers.CharField(max_length=200)
    kind = serializers.CharField(max_length=20, required=False, allow_blank=True)


class _Message(serializers.Serializer):
    role = serializers.ChoiceField(choices=["user", "assistant"])
    content = serializers.CharField(max_length=8000, trim_whitespace=False, allow_blank=True)
    # Texto de los adjuntos del mensaje (lo devuelve POST /api/assistant/attachments/) y sus nombres
    context = serializers.CharField(max_length=MAX_CONTEXT, required=False, allow_blank=True, trim_whitespace=False)
    attachments = _Attachment(many=True, required=False)


class _Chat(serializers.Serializer):
    messages = _Message(many=True, allow_empty=False)
    model = serializers.CharField(max_length=200, required=False, allow_blank=True)

    def validate_model(self, value):
        if value and value not in {m["name"] for m in chat_models()}:
            raise serializers.ValidationError("Ese modelo no está activo.")
        return value

    def validate_messages(self, value):
        if value[-1]["role"] != "user":
            raise serializers.ValidationError("El último mensaje tiene que ser del usuario.")
        if not value[-1]["content"].strip() and not value[-1].get("context"):
            raise serializers.ValidationError("El mensaje está vacío.")
        return value


class AssistantView(APIView):
    def get(self, request):
        """Preguntas de ejemplo para la pantalla (el prompt MCP «sugerencias» de la app, una por línea)."""
        suggestions = [line.strip() for line in prompts.get("sugerencias").splitlines() if line.strip()]
        return Response({"suggestions": suggestions})

    def post(self, request):
        data = _Chat(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            result = chat(
                request.user,
                [json.loads(json.dumps(m)) for m in data.validated_data["messages"]],
                model=data.validated_data.get("model") or None,
            )
        except LLMUnavailable as exc:
            return Response(
                {"detail": f"El modelo de IA no está disponible: {exc}"}, status=status.HTTP_503_SERVICE_UNAVAILABLE
            )
        return Response(result)


class ConfirmView(APIView):
    """Ejecuta un borrado que el asistente dejó pendiente, cuando el usuario pulsa «Confirmar»."""

    def post(self, request):
        try:
            data = signing.loads(str(request.data.get("token", "")), salt=CONFIRM_SALT, max_age=CONFIRM_MAX_AGE)
        except signing.SignatureExpired:
            return Response({"detail": "La confirmación ha caducado: pídeselo otra vez al asistente."}, status=400)
        except signing.BadSignature:
            return Response({"detail": "Confirmación no válida."}, status=400)
        if data.get("sub") != request.user.sub or data.get("r") not in mcp.RESOURCES:
            return Response({"detail": "Confirmación no válida."}, status=400)
        try:
            with transaction.atomic():
                mcp.delete_confirmed(request.user, data["r"], data["id"])
        except mcp.NotFound:
            return Response({"detail": "Ya no existe."}, status=404)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return Response({"deleted": data["id"]})
