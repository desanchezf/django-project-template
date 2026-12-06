import json

import pytest
import responses

from common import context
from common.llm import LLMBadResponse, LLMPort, LLMUnavailable, ask_json, parse_json
from common.llm.adapters import AduanaAdapter, NullAdapter


@responses.activate
def test_aduana_adapter_forwards_app_key_and_user_token(settings):
    settings.ADUANA_URL = "http://aduana:8080"
    settings.ADUANA_API_KEY = "k" * 32
    responses.post(
        "http://aduana:8080/api/chat",
        json={
            "model": "qwen2.5:7b",
            "message": {"role": "assistant", "content": '{"ok": true}'},
            "prompt_eval_count": 5,
            "eval_count": 3,
        },
    )
    with context.acting_as("user-1", "user-token", rid="req-1"):
        assert ask_json([{"role": "user", "content": "hola"}], llm=AduanaAdapter()) == {"ok": True}
    request = responses.calls[0].request
    assert request.headers["Authorization"] == "Bearer " + "k" * 32
    assert request.headers["X-User-Token"] == "user-token"
    assert request.headers["X-User-Sub"] == "user-1"
    assert request.headers["X-Request-ID"] == "req-1"
    body = json.loads(request.body)
    assert body["format"] == "json" and body["stream"] is False


@responses.activate
def test_aduana_adapter_uses_vision_model_with_images(settings):
    settings.ADUANA_URL = "http://aduana:8080"
    responses.post("http://aduana:8080/api/chat", json={"message": {"content": "x"}})
    AduanaAdapter().chat([{"role": "user", "content": "lee", "images": [b"\x89PNG"]}])
    body = json.loads(responses.calls[0].request.body)
    assert body["model"] == settings.LLM_VISION_MODEL
    assert body["messages"][0]["images"] == ["iVBORw=="]


@responses.activate
def test_aduana_errors_are_unavailable(settings):
    settings.ADUANA_URL = "http://aduana:8080"
    responses.post("http://aduana:8080/api/chat", status=401, body="invalid key")
    with pytest.raises(LLMUnavailable):
        AduanaAdapter().chat([{"role": "user", "content": "hola"}])


def test_without_aduana_url_is_unavailable(settings):
    settings.ADUANA_URL = ""
    with pytest.raises(LLMUnavailable):
        AduanaAdapter().chat([{"role": "user", "content": "hola"}])


def test_adapters_implement_port():
    assert isinstance(AduanaAdapter(base_url="http://x"), LLMPort)
    assert isinstance(NullAdapter(), LLMPort)


def test_parse_json_tolerates_fences():
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    with pytest.raises(LLMBadResponse):
        parse_json("sin json")


def test_fake_llm(fake_llm):
    fake_llm.replies.append('{"x": 2}')
    assert ask_json([{"role": "user", "content": "?"}]) == {"x": 2}
    assert fake_llm.calls[0]["json_mode"] is True
