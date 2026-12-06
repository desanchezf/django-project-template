"""Servidor MCP mínimo de la app (Streamable HTTP, solo peticiones JSON): `POST /mcp`.

El asistente del hub (`assistant`) es el cliente: descubre las herramientas con `tools/list` y las llama con
`tools/call`, reenviando el token OIDC del usuario, así cada herramienta ve solo los datos de ese usuario.
Las herramientas y los prompts de la app se registran en `<app>/mcp_tools.py`:

    @mcp.tool("vencimientos", "Mantenimiento vencido o próximo", {"type": "object", "properties": {}})
    def vencimientos(user, **args) -> str: ...

    mcp.prompt("sistema", "Papel del asistente en esta app", SYSTEM_PROMPT)
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass

from django.conf import settings
from rest_framework.response import Response
from rest_framework.views import APIView

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = "2025-06-18"
EMPTY_SCHEMA = {"type": "object", "properties": {}}


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    fn: Callable


@dataclass
class Prompt:
    name: str
    description: str
    text: str


TOOLS: dict[str, Tool] = {}
PROMPTS: dict[str, Prompt] = {}


def tool(name: str, description: str, input_schema: dict | None = None):
    def register(fn: Callable) -> Callable:
        TOOLS[name] = Tool(name, description, input_schema or EMPTY_SCHEMA, fn)
        return fn

    return register


def prompt(name: str, description: str, text: str) -> None:
    PROMPTS[name] = Prompt(name, description, text)


class MCPError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def _call_tool(user, params: dict) -> dict:
    t = TOOLS.get(params.get("name", ""))
    if t is None:
        raise MCPError(-32602, f"Herramienta desconocida: {params.get('name')!r}")
    try:
        result = t.fn(user, **(params.get("arguments") or {}))
    except Exception as exc:  # noqa: BLE001 — el error vuelve al modelo como resultado, no rompe la sesión
        logger.exception("mcp: fallo en la herramienta", extra={"tool": t.name})
        return {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
    return {"content": [{"type": "text", "text": text}], "isError": False}


def handle(user, method: str, params: dict) -> dict:
    if method == "initialize":
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}, "prompts": {}},
            "serverInfo": {"name": settings.APP_NAME, "title": settings.APP_TITLE, "version": "0.1.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {
            "tools": [
                {"name": t.name, "description": t.description, "inputSchema": t.input_schema} for t in TOOLS.values()
            ]
        }
    if method == "tools/call":
        return _call_tool(user, params)
    if method == "prompts/list":
        return {"prompts": [{"name": p.name, "description": p.description} for p in PROMPTS.values()]}
    if method == "prompts/get":
        p = PROMPTS.get(params.get("name", ""))
        if p is None:
            raise MCPError(-32602, f"Prompt desconocido: {params.get('name')!r}")
        return {
            "description": p.description,
            "messages": [{"role": "user", "content": {"type": "text", "text": p.text}}],
        }
    raise MCPError(-32601, f"Método no soportado: {method}")


class MCPView(APIView):
    """Endpoint JSON-RPC 2.0 de MCP. Las notificaciones (sin `id`) se aceptan con 202 y sin cuerpo."""

    def post(self, request):
        msg = request.data if isinstance(request.data, dict) else {}
        if msg.get("jsonrpc") != "2.0" or "method" not in msg:
            return Response({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Petición no válida"}})
        if "id" not in msg:
            return Response(status=202)
        try:
            result = handle(request.user, msg["method"], msg.get("params") or {})
        except MCPError as exc:
            return Response({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": exc.code, "message": str(exc)}})
        return Response({"jsonrpc": "2.0", "id": msg["id"], "result": result})
