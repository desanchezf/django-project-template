"""Asistente de la app (common/assistant.py) y recursos MCP (common.mcp.resource). Sin depender de los modelos de
cada app: el recurso de prueba es django.contrib.auth.Group."""

import json

import pytest
from django.contrib.auth.models import Group
from rest_framework import serializers, viewsets
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated

from common import mcp
from common.assistant import chat, clean_arguments, validate_arguments


class _GroupSerializer(serializers.ModelSerializer):
    class Meta:
        model = Group
        fields = ["id", "name"]


class _GroupViewSet(viewsets.ModelViewSet):
    queryset = Group.objects.order_by("id")
    serializer_class = _GroupSerializer
    permission_classes = [IsAuthenticated]
    search_fields = ["name"]


@pytest.fixture
def tools():
    before = set(mcp.TOOLS)

    @mcp.tool(
        "_suma",
        "Suma a y b",
        {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}}, "required": ["a", "b"]},
    )
    def suma(user, a, b):
        return {"total": a + b}

    mcp.resource("grupo", _GroupViewSet, "los grupos")
    yield
    for name in set(mcp.TOOLS) - before:
        mcp.TOOLS.pop(name)
        mcp.WRITE_TOOLS.discard(name)


def call(tool, /, **arguments):
    return {"content": "", "tool_calls": [{"name": tool, "arguments": arguments}]}


class _User:
    is_authenticated = True
    sub = "ana"
    username = "ana"
    pk = id = None


def test_arguments_are_cleaned_and_validated():
    schema = {
        "type": "object",
        "properties": {"a": {"type": "integer"}, "e": {"type": "string", "enum": ["x"]}},
        "required": ["a"],
    }
    assert clean_arguments({"a": 1, "b": None, "c": ""}) == {"a": 1}
    assert clean_arguments('{"a": 2}') == {"a": 2}
    assert validate_arguments(schema, {}) == ["falta el campo obligatorio 'a'"]
    assert "debe ser integer" in validate_arguments(schema, {"a": "1"})[0]
    assert "debe ser integer" in validate_arguments(schema, {"a": True})[0]
    assert "campo desconocido 'z'" in validate_arguments(schema, {"a": 1, "z": 1})[0]
    assert "uno de" in validate_arguments(schema, {"a": 1, "e": "y"})[0]


@pytest.mark.django_db
def test_errors_go_back_to_the_model_and_steps_are_real(tools, fake_llm):
    fake_llm.replies = [call("_suma", a="2", b=3), call("_suma", a=2, b=3, c=None), "Son 5."]
    out = chat(_User(), [{"role": "user", "content": "¿2+3?"}])
    assert out["answer"] == "Son 5."
    assert [s["is_error"] for s in out["steps"]] == [True, False]
    assert json.loads(out["steps"][1]["result"]) == {"total": 5}
    # El modelo ve el error de la primera llamada antes de repetirla
    second = fake_llm.calls[1]["messages"]
    assert second[-1]["role"] == "tool" and "debe ser integer" in second[-1]["content"]
    assert "_suma" in {t["function"]["name"] for t in fake_llm.calls[0]["tools"]}


@pytest.mark.django_db
def test_resource_tools_use_the_viewset(tools, fake_llm):
    fake_llm.replies = [call("crear_grupo", name="Equipo"), call("crear_grupo"), "Hecho."]
    out = chat(_User(), [{"role": "user", "content": "Crea el grupo Equipo"}])
    assert Group.objects.filter(name="Equipo").exists()
    assert out["steps"][0]["write"] is True and not out["steps"][0]["is_error"]
    assert out["steps"][1]["is_error"]  # falta name: lo rechaza la validación antes de llegar al viewset

    g = Group.objects.get(name="Equipo")
    fake_llm.replies = [
        call("listar_grupo", buscar="Equ"),
        call("editar_grupo", id=g.id, name="Equipo A"),
        call("editar_grupo", id=999, name="x"),
        "Hecho.",
    ]
    out = chat(_User(), [{"role": "user", "content": "Renombra el grupo"}])
    assert json.loads(out["steps"][0]["result"])[0]["name"] == "Equipo"
    assert Group.objects.get(id=g.id).name == "Equipo A"
    assert (
        out["steps"][2]["is_error"] and f"{g.id}: «Equipo A»" in out["steps"][2]["result"]
    )  # el 404 da los ids buenos
    assert out["not_saved"] == []  # editar_grupo sí salió bien una vez

    fake_llm.replies = [call("editar_grupo", id=999, name="x"), "Hecho."]
    out = chat(_User(), [{"role": "user", "content": "Renombra el 999"}])
    assert out["answer"] == "Hecho." and out["not_saved"][0]["tool"] == "editar_grupo"


@pytest.mark.django_db
def test_delete_needs_the_users_confirmation(tools, fake_llm, api, make_token):
    g = Group.objects.create(name="Equipo")
    fake_llm.replies = [call("borrar_grupo", id=g.id), call("borrar_grupo", id=g.id, confirmado=True), "Confírmalo."]
    out = chat(_User(), [{"role": "user", "content": "Borra el grupo"}])
    assert Group.objects.filter(id=g.id).exists()
    first, second = out["steps"]
    assert not first["is_error"] and "Pendiente" in first["result"] and "Equipo" in first["confirm"]["label"]
    assert second["is_error"]  # el modelo no puede saltarse la confirmación

    # El token es de "ana": otro usuario no puede usarlo
    other = api.post("/api/assistant/confirm/", {"token": first["confirm"]["token"]}, format="json")
    assert other.status_code == 400 and Group.objects.filter(id=g.id).exists()
    assert api.post("/api/assistant/confirm/", {"token": "basura"}, format="json").status_code == 400

    from django.core import signing

    from common.assistant import CONFIRM_SALT

    token = signing.dumps({"sub": "user-1", "r": "grupo", "id": g.id}, salt=CONFIRM_SALT)
    res = api.post("/api/assistant/confirm/", {"token": token}, format="json")
    assert res.status_code == 200 and res.json() == {"deleted": g.id}
    assert not Group.objects.filter(id=g.id).exists()
    assert api.post("/api/assistant/confirm/", {"token": token}, format="json").status_code == 404


@pytest.mark.django_db
def test_endpoint(api, fake_llm):
    fake_llm.replies = ["Hola."]
    res = api.post("/api/assistant/", {"messages": [{"role": "user", "content": "Hola"}]}, format="json")
    assert res.status_code == 200 and res.json() == {"answer": "Hola.", "steps": [], "not_saved": []}
    bad = api.post("/api/assistant/", {"messages": [{"role": "assistant", "content": "x"}]}, format="json")
    assert bad.status_code == 400


@pytest.mark.django_db
def test_suggestions(api):
    before = mcp.PROMPTS.pop("sugerencias", None)
    try:
        assert api.get("/api/assistant/").json() == {"suggestions": []}
        mcp.prompt("sugerencias", "Ejemplos", "¿Uno?\n\n¿Dos?")
        assert api.get("/api/assistant/").json() == {"suggestions": ["¿Uno?", "¿Dos?"]}
    finally:
        mcp.PROMPTS.pop("sugerencias")
        if before:
            mcp.PROMPTS["sugerencias"] = before


@pytest.mark.django_db
def test_endpoint_without_model(api):
    res = api.post("/api/assistant/", {"messages": [{"role": "user", "content": "Hola"}]}, format="json")
    assert res.status_code == 503


class _TwoPerPage(PageNumberPagination):
    page_size = 2


class _PagedGroupViewSet(_GroupViewSet):
    pagination_class = _TwoPerPage


@pytest.mark.django_db
@pytest.mark.parametrize("hosts", [["backend", "localhost"], [".example.com"], ["*"]])
def test_resource_calls_pass_the_host_check(settings, hosts):
    """Fuera de los tests 'testserver' no está en ALLOWED_HOSTS: la llamada interna usa un host permitido."""
    settings.ALLOWED_HOSTS = hosts
    Group.objects.bulk_create([Group(name=f"g{i}") for i in range(3)])
    data = mcp._call_view(_PagedGroupViewSet, {"get": "list"}, _User(), "get")
    assert len(data["results"]) == 2 and data["next"]
