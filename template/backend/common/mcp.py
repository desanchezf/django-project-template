"""Servidor MCP mínimo de la app (Streamable HTTP, solo peticiones JSON): `POST /mcp`.

El asistente del hub (`assistant`) es el cliente: descubre las herramientas con `tools/list` y las llama con
`tools/call`, reenviando el token OIDC del usuario, así cada herramienta ve solo los datos de ese usuario.
Las herramientas y los prompts de la app se registran en `<app>/mcp_tools.py`:

    @mcp.tool("vencimientos", "Mantenimiento vencido o próximo", {"type": "object", "properties": {}})
    def vencimientos(user, **args) -> str: ...

    mcp.prompt("sistema", "Papel del asistente en esta app", SYSTEM_PROMPT)

Recursos que el modelo puede leer y escribir (los usa también el asistente de la propia app, common/assistant.py):

    mcp.resource("vehiculo", VehicleViewSet, "vehículos del usuario")

registra listar_/crear_/editar_/borrar_<nombre>, que llaman al viewset de DRF con el usuario de la petición: las
mismas validaciones, permisos y filtrado por usuario que la API. borrar_ no borra: deja el borrado pendiente de que
el usuario lo confirme en la interfaz (el modelo no puede confirmarlo).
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


# --- Recursos: herramientas de lectura y escritura sobre un viewset de DRF ----------------------------------------


class NotFound(Exception):
    """El viewset respondió 404: no existe o no es del usuario."""


# Escrituras: el asistente las marca (y la interfaz) para que se vea qué ha cambiado.
WRITE_TOOLS: set[str] = set()
LIST_LIMIT = 25


def _field_schema(field) -> dict | None:
    """JSON Schema de un campo de serializer (None: el modelo no lo puede escribir, p. ej. ficheros)."""
    from rest_framework import serializers as s

    desc = str(field.help_text or field.label or "")
    if isinstance(field, (s.FileField, s.HiddenField, s.SerializerMethodField)):
        return None
    if isinstance(field, s.ManyRelatedField):
        out = {"type": "array", "items": {"type": "integer"}, "description": (desc + " (ids)").strip()}
    elif isinstance(field, s.PrimaryKeyRelatedField):
        out = {"type": "integer", "description": (desc + " (id)").strip()}
    elif isinstance(field, s.BooleanField):
        out = {"type": "boolean"}
    elif isinstance(field, s.IntegerField):
        out = {"type": "integer"}
    elif isinstance(field, (s.FloatField, s.DecimalField)):
        out = {"type": "number"}
    elif isinstance(field, s.DateTimeField):
        out = {"type": "string", "description": (desc + " (AAAA-MM-DDTHH:MM)").strip()}
    elif isinstance(field, s.DateField):
        out = {"type": "string", "description": (desc + " (AAAA-MM-DD)").strip()}
    elif isinstance(field, s.ChoiceField):
        labels = ", ".join(f"{k} = {v}" for k, v in field.choices.items())
        out = {
            "type": "string",
            "enum": [str(k) for k in field.choices],
            "description": f"{desc}. {labels}".strip(". "),
        }
    elif isinstance(field, (s.JSONField, s.DictField)):
        out = {"type": "object"}
    elif isinstance(field, s.ListField):
        out = {"type": "array"}
    else:
        out = {"type": "string"}
    if desc and "description" not in out:
        out["description"] = desc
    return out


def _writable(serializer_class) -> tuple[dict, list[str]]:
    props, required = {}, []
    for name, field in serializer_class().fields.items():
        if field.read_only:
            continue
        schema = _field_schema(field)
        if schema is None:
            continue
        props[name] = schema
        if field.required:
            required.append(name)
    return props, required


def _internal_host() -> str:
    """Un host que ALLOWED_HOSTS acepta: el de APIRequestFactory ('testserver') solo vale en los tests, y la
    paginación lo valida al construir los enlaces next/previous."""
    from django.conf import settings

    for host in settings.ALLOWED_HOSTS:
        if host and host != "*":
            return host.lstrip(".")
    return "localhost"


def _call_view(viewset, actions: dict, user, method: str, *, pk=None, data=None, query=None):
    """Ejecuta el viewset como una petición de la API, en nombre de `user`."""
    from rest_framework.test import APIRequestFactory, force_authenticate

    factory = APIRequestFactory(SERVER_NAME=_internal_host())
    path = "/mcp/resource/" + (f"{pk}/" if pk is not None else "")
    request = getattr(factory, method)(path, data=data if method != "get" else query, format="json" if data else None)
    force_authenticate(request, user=user)
    response = viewset.as_view(actions)(request, **({"pk": pk} if pk is not None else {}))
    if response.status_code == 404:
        raise NotFound()
    if response.status_code >= 400:
        raise ValueError(json.dumps(response.data, ensure_ascii=False, default=str))
    return response.data


@dataclass
class ConfirmRequired:
    """Resultado de borrar_<recurso>: nada se borra hasta que el usuario lo confirma (common.assistant.confirm)."""

    resource: str
    id: int
    label: str


def _label(item) -> str:
    if isinstance(item, dict):
        for key in ("title", "name", "titulo", "nombre", "role", "company"):
            if item.get(key):
                return f"«{item[key]}»"
    return f"#{item.get('id') if isinstance(item, dict) else ''}"


# nombre → (viewset, descripción): para ejecutar los borrados confirmados
RESOURCES: dict[str, tuple] = {}


def delete_confirmed(user, name: str, pk: int) -> None:
    viewset, _ = RESOURCES[name]
    _call_view(viewset, {"delete": "destroy"}, user, "delete", pk=pk)


def _not_found(viewset, user, id, description: str, hint: str = "") -> str:
    """Error de id inexistente con los ids que sí hay: un modelo pequeño repite la llamada con el bueno en vez de
    tener que listar primero (o, peor, pedirle el id al usuario)."""
    try:
        data = _call_view(viewset, {"get": "list"}, user, "get", query={"page_size": LIST_LIMIT})
        rows = list(data.get("results", data) if isinstance(data, dict) else data)[:LIST_LIMIT]
    except NotFound, ValueError:
        rows = []
    known = "; ".join(f"{r.get('id')}: {_label(r)}" for r in rows if isinstance(r, dict)) or "ninguno"
    tail = f" ({hint})" if hint else ""
    return f"No hay ninguno con id {id} entre {description}. Repite la llamada con uno de estos ids{tail}: {known}."


def resource(name: str, viewset, description: str, *, actions=("list", "create", "update", "delete")) -> None:
    """Registra las herramientas de un recurso (ver la cabecera del módulo)."""
    RESOURCES[name] = (viewset, description)
    props, required = _writable(viewset.serializer_class)
    if "list" in actions:

        def listar(user, buscar: str = "", limite: int = 10):
            query = {"page_size": max(1, min(int(limite or 10), LIST_LIMIT))}
            if buscar:
                query["search"] = buscar
            data = _call_view(viewset, {"get": "list"}, user, "get", query=query)
            rows = data.get("results", data) if isinstance(data, dict) else data
            return list(rows)[: query["page_size"]]

        search = (
            {"buscar": {"type": "string", "description": "Texto a buscar"}}
            if getattr(viewset, "search_fields", None)
            else {}
        )
        tool(
            f"listar_{name}",
            f"Lista {description} (con su id, para editarlos o borrarlos)",
            {"type": "object", "properties": {**search, "limite": {"type": "integer"}}},
        )(listar)
    if "create" in actions:

        def crear(user, **data):
            return _call_view(viewset, {"post": "create"}, user, "post", data=data)

        tool(
            f"crear_{name}", f"Crea uno de {description}", {"type": "object", "properties": props, "required": required}
        )(crear)
        WRITE_TOOLS.add(f"crear_{name}")
    if "update" in actions:

        def editar(user, id: int, **data):
            try:
                return _call_view(viewset, {"patch": "partial_update"}, user, "patch", pk=id, data=data)
            except NotFound:
                hint = f"si es nuevo, usa crear_{name}"
                raise ValueError(_not_found(viewset, user, id, description, hint)) from None

        tool(
            f"editar_{name}",
            f"Cambia campos de uno de {description} (solo los que se indiquen)",
            {"type": "object", "properties": {"id": {"type": "integer"}, **props}, "required": ["id"]},
        )(editar)
        WRITE_TOOLS.add(f"editar_{name}")
    if "delete" in actions:

        def borrar(user, id: int):
            # No borra: comprueba que existe y es del usuario y deja el borrado pendiente de que el usuario lo
            # confirme en la interfaz (common.assistant.confirm). El modelo no puede confirmarlo por su cuenta.
            try:
                item = _call_view(viewset, {"get": "retrieve"}, user, "get", pk=id)
            except NotFound:
                raise ValueError(_not_found(viewset, user, id, description)) from None
            return ConfirmRequired(resource=name, id=id, label=f"Borrar {_label(item)} ({description})")

        tool(
            f"borrar_{name}",
            f"Pide borrar uno de {description}. No lo borra: el usuario lo confirma en la pantalla",
            {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]},
        )(borrar)
        WRITE_TOOLS.add(f"borrar_{name}")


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
    if isinstance(result, ConfirmRequired):
        result = f"No se ha borrado: {result.label} necesita la confirmación del usuario en la app."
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
