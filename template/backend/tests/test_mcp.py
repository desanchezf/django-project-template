import pytest


def rpc(api, method, params=None, id_=1):
    body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if id_ is not None:
        body["id"] = id_
    return api.post("/mcp", body, format="json")


@pytest.mark.django_db
def test_mcp_initialize_and_list_tools(api):
    init = rpc(api, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}).json()
    assert init["result"]["capabilities"]["tools"] == {}
    assert rpc(api, "notifications/initialized", id_=None).status_code == 202
    tools = rpc(api, "tools/list").json()["result"]["tools"]
    assert "perfil" in {t["name"] for t in tools}


@pytest.mark.django_db
def test_mcp_tool_call_sees_the_token_user(api):
    result = rpc(api, "tools/call", {"name": "perfil", "arguments": {}}).json()["result"]
    assert result["isError"] is False
    assert "ana" in result["content"][0]["text"]


@pytest.mark.django_db
def test_mcp_unknown_tool_and_method(api):
    assert rpc(api, "tools/call", {"name": "nope"}).json()["error"]["code"] == -32602
    assert rpc(api, "resources/list").json()["error"]["code"] == -32601


@pytest.mark.django_db
def test_mcp_requires_token(client):
    assert client.post("/mcp", {}, content_type="application/json").status_code == 401
