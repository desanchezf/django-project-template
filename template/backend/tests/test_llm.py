import json

import pytest
import responses

from assistant import crypto, usage
from assistant.models import LLMModel, LLMRequest
from common import context
from common.llm import LLMBadResponse, LLMPort, LLMUnavailable, ask_json, parse_json
from common.llm.adapters import NullAdapter, OllamaAdapter

OLLAMA = "http://ollama:11434"


@pytest.mark.django_db
@responses.activate
def test_ollama_adapter_calls_ollama_and_records_the_request(settings):
    settings.OLLAMA_URL = OLLAMA
    responses.post(
        f"{OLLAMA}/api/chat",
        json={
            "model": "qwen2.5:7b",
            "message": {"role": "assistant", "content": '{"ok": true}'},
            "prompt_eval_count": 5,
            "eval_count": 3,
            "eval_duration": 1_500_000_000,
            "total_duration": 2_000_000_000,
        },
    )
    with context.acting_as("user-1"), usage.as_source("prueba"):
        assert ask_json([{"role": "user", "content": "hola"}], llm=OllamaAdapter()) == {"ok": True}
    body = json.loads(responses.calls[0].request.body)
    assert body["format"] == "json" and body["stream"] is False and body["model"] == settings.LLM_MODEL
    assert body["think"] is False  # sin razonamiento: no gasta el límite de tokens antes de responder
    r = LLMRequest.objects.get()
    assert (r.user_sub, r.source, r.status, r.prompt_tokens, r.completion_tokens) == (
        "user-1",
        "prueba",
        "completed",
        5,
        3,
    )
    assert r.tokens_per_second == 2.0 and r.ollama_total_ms == 2000
    assert b"hola" not in bytes(r.request_enc)  # cifrada
    assert crypto.decrypt(r.request_enc)["messages"][0]["content"] == "hola"
    assert crypto.decrypt(r.response_enc)["eval_count"] == 3


@pytest.mark.django_db
@responses.activate
def test_ollama_adapter_uses_the_default_models_from_the_admin(settings):
    settings.OLLAMA_URL = OLLAMA
    LLMModel.objects.create(name="otro:3b", kind="chat", is_default=True)
    LLMModel.objects.create(name="ojo:7b", kind="vision", is_default=True)
    responses.post(f"{OLLAMA}/api/chat", json={"message": {"content": "x"}})
    OllamaAdapter().chat([{"role": "user", "content": "hola"}])
    OllamaAdapter().chat([{"role": "user", "content": "lee", "images": [b"\x89PNG"]}])
    bodies = [json.loads(c.request.body) for c in responses.calls]
    assert [b["model"] for b in bodies] == ["otro:3b", "ojo:7b"]
    assert bodies[1]["messages"][0]["images"] == ["iVBORw=="]


@pytest.mark.django_db
@responses.activate
def test_ollama_errors_are_unavailable_and_recorded(settings):
    settings.OLLAMA_URL = OLLAMA
    responses.post(f"{OLLAMA}/api/chat", status=404, body='{"error":"model not found"}')
    with pytest.raises(LLMUnavailable, match="ollama pull"):
        OllamaAdapter().chat([{"role": "user", "content": "hola"}])
    r = LLMRequest.objects.get()
    assert (r.status, r.http_status) == ("failed", 404)


@pytest.mark.django_db
def test_without_log_key_only_metrics_are_stored(settings):
    settings.ASSISTANT_LOG_SECRET_KEY = ""
    usage.record(endpoint="chat", model="m", body={"x": 1}, data={"eval_count": 1}, latency_s=0.1)
    r = LLMRequest.objects.get()
    assert r.request_enc is None and r.completion_tokens == 1


def test_without_ollama_url_is_unavailable(settings):
    settings.OLLAMA_URL = ""
    with pytest.raises(LLMUnavailable):
        OllamaAdapter().chat([{"role": "user", "content": "hola"}])


def test_adapters_implement_port():
    assert isinstance(OllamaAdapter(base_url="http://x"), LLMPort)
    assert isinstance(NullAdapter(), LLMPort)


def test_parse_json_tolerates_fences():
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    with pytest.raises(LLMBadResponse):
        parse_json("sin json")


def test_fake_llm(fake_llm):
    fake_llm.replies.append('{"x": 2}')
    assert ask_json([{"role": "user", "content": "?"}]) == {"x": 2}
    assert fake_llm.calls[0]["json_mode"] is True
