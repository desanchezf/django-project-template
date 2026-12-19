"""App `assistant`: modelos, prompts editables, uso por usuario y admin."""

import pytest

from assistant import crypto, prompts, usage
from assistant.models import LLMModel, LLMRequest, Prompt
from common import context


@pytest.mark.django_db
def test_only_one_default_model_per_kind():
    a = LLMModel.objects.create(name="a:1b", is_default=True)
    LLMModel.objects.create(name="b:1b", is_default=True)
    LLMModel.objects.create(name="v:1b", kind="vision", is_default=True)
    a.refresh_from_db()
    assert not a.is_default
    assert usage.default_model() == "b:1b" and usage.default_model("vision") == "v:1b"


@pytest.mark.django_db
def test_default_model_falls_back_to_settings(settings):
    assert usage.default_model() == settings.LLM_MODEL
    assert usage.default_model("vision") == settings.LLM_VISION_MODEL


@pytest.mark.django_db
def test_prompts_are_synced_from_code_and_edits_win():
    prompts.sync_default_prompts()
    rules = Prompt.objects.get(key="reglas")
    assert rules.text == prompts.RULES and not rules.customized
    Prompt.objects.filter(key="reglas").update(text="Sé breve.", customized=True)
    prompts.sync_default_prompts()  # no pisa lo personalizado
    assert prompts.get("reglas") == "Sé breve."


@pytest.mark.django_db
def test_assistant_uses_the_edited_prompt_and_the_chosen_model(api, fake_llm):
    prompts.sync_default_prompts()
    Prompt.objects.filter(key="reglas").update(text="REGLA EDITADA", customized=True)
    LLMModel.objects.create(name="rapido:1b")
    fake_llm.replies.append("hola")
    resp = api.post(
        "/api/assistant/", {"messages": [{"role": "user", "content": "hola"}], "model": "rapido:1b"}, format="json"
    )
    assert resp.status_code == 200, resp.content
    call = fake_llm.calls[0]
    assert "REGLA EDITADA" in call["messages"][0]["content"]
    assert call["model"] == "rapido:1b"


@pytest.mark.django_db
def test_assistant_rejects_an_inactive_model(api, fake_llm):
    resp = api.post(
        "/api/assistant/", {"messages": [{"role": "user", "content": "hola"}], "model": "nada:1b"}, format="json"
    )
    assert resp.status_code == 400


@pytest.mark.django_db
def test_models_endpoint(api, settings):
    body = api.get("/api/assistant/models/").json()
    assert body["default"] == settings.LLM_MODEL and body["models"][0]["name"] == settings.LLM_MODEL


@pytest.mark.django_db
def test_usage_endpoint_only_counts_the_users_requests(api):
    with context.acting_as("user-1"), usage.as_source("asistente"):
        usage.record(endpoint="chat", model="m", body={}, data={"prompt_eval_count": 4, "eval_count": 2}, latency_s=1)
        usage.record(endpoint="chat", model="m", body={}, data=None, latency_s=0.5, error="caído")
    with context.acting_as("otro"):
        usage.record(endpoint="chat", model="m", body={}, data={"eval_count": 99}, latency_s=1)
    body = api.get("/api/assistant/usage/").json()
    assert body["totals"]["requests"] == 2 and body["totals"]["failed"] == 1
    assert body["totals"]["completion_tokens"] == 2 and body["totals"]["prompt_tokens"] == 4
    assert body["by_model"][0]["model"] == "m" and body["by_source"] == [{"source": "asistente", "requests": 2}]


@pytest.mark.django_db
def test_admin_pages_render_and_decrypt(admin_client, settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    prompts.sync_default_prompts()
    usage.record(
        endpoint="chat", model="m", body={"messages": [{"content": "secreto"}]}, data={"eval_count": 1}, latency_s=1
    )
    r = LLMRequest.objects.get()
    assert crypto.decrypt(r.request_enc)["messages"][0]["content"] == "secreto"
    assert admin_client.get("/admin/assistant/llmrequest/").status_code == 200
    detail = admin_client.get(f"/admin/assistant/llmrequest/{r.pk}/change/")
    assert detail.status_code == 200 and "secreto" in detail.content.decode()
    assert admin_client.get("/admin/assistant/prompt/").status_code == 200
    assert admin_client.get("/admin/assistant/llmmodel/").status_code == 200
