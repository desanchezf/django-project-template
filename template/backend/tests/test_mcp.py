import pytest

from common import mcp


@pytest.fixture
def echo_tool():
    """Herramienta de prueba: no depende de las que registre cada app."""

    @mcp.tool("_echo", "Devuelve el usuario y los argumentos", {"type": "object", "properties": {"x": {}}})
    def echo(user, **args):
        return {"sub": user.sub, "username": user.username, **args}

    @mcp.tool("_boom", "Falla siempre")
    def boom(user):
        raise ValueError("roto")

    yield
    mcp.TOOLS.pop("_echo", None)
    mcp.TOOLS.pop("_boom", None)


def rpc(api, method, params=None, id_=1):
    body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if id_ is not None:
        body["id"] = id_
    return api.post("/mcp", body, format="json")


@pytest.mark.django_db
def test_mcp_initialize_and_list_tools(api, echo_tool):
    init = rpc(api, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}).json()
    assert init["result"]["capabilities"]["tools"] == {}
    assert rpc(api, "notifications/initialized", id_=None).status_code == 202
    tools = rpc(api, "tools/list").json()["result"]["tools"]
    assert "_echo" in {t["name"] for t in tools}


@pytest.mark.django_db
def test_mcp_tool_call_sees_the_token_user(api, echo_tool):
    result = rpc(api, "tools/call", {"name": "_echo", "arguments": {"x": 1}}).json()["result"]
    assert result["isError"] is False
    text = result["content"][0]["text"]
    assert '"sub": "user-1"' in text and '"username": "ana"' in text and '"x": 1' in text


@pytest.mark.django_db
def test_mcp_tool_errors_are_results(api, echo_tool):
    result = rpc(api, "tools/call", {"name": "_boom"}).json()["result"]
    assert result["isError"] is True


@pytest.mark.django_db
def test_mcp_unknown_tool_and_method(api):
    assert rpc(api, "tools/call", {"name": "nope"}).json()["error"]["code"] == -32602
    assert rpc(api, "resources/list").json()["error"]["code"] == -32601


@pytest.mark.django_db
def test_mcp_prompts(api):
    prompts = rpc(api, "prompts/list").json()["result"]["prompts"]
    if prompts:
        got = rpc(api, "prompts/get", {"name": prompts[0]["name"]}).json()["result"]
        assert got["messages"][0]["content"]["text"]


@pytest.mark.django_db
def test_mcp_requires_token(client):
    assert client.post("/mcp", {}, content_type="application/json").status_code == 401
