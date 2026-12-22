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


# --- Conversaciones guardadas ------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_conversations_are_saved_listed_searched_and_private(api):
    from assistant.models import Conversation

    msgs = [
        {"role": "user", "content": "¿Cuánto gasté   en gasolina?"},
        {"role": "assistant", "content": "120 €", "steps": [{"tool": "listar", "write": False}]},
    ]
    r = api.post("/api/assistant/conversations/", {"messages": msgs, "confirms": {}}, format="json")
    assert r.status_code == 201
    cid = r.json()["id"]
    assert r.json()["title"] == "¿Cuánto gasté en gasolina?"
    Conversation.objects.create(owner_sub="otro", messages=[{"role": "user", "content": "gasolina ajena"}])

    rows = api.get("/api/assistant/conversations/").json()
    assert [c["id"] for c in rows] == [cid] and rows[0]["messages"] == 2
    assert api.get("/api/assistant/conversations/?q=GASOLINA").json()[0]["id"] == cid
    assert api.get("/api/assistant/conversations/?q=nada").json() == []

    detail = api.get(f"/api/assistant/conversations/{cid}/").json()
    assert detail["messages"][1]["steps"] == [{"tool": "listar", "write": False}]

    other = Conversation.objects.get(owner_sub="otro")
    assert api.get(f"/api/assistant/conversations/{other.pk}/").status_code == 404
    assert api.delete(f"/api/assistant/conversations/{other.pk}/").status_code == 404


@pytest.mark.django_db
def test_conversation_patch_keeps_a_chosen_title_and_delete_removes_it(api):
    from assistant.models import Conversation

    cid = api.post(
        "/api/assistant/conversations/", {"messages": [{"role": "user", "content": "Hola"}]}, format="json"
    ).json()["id"]
    api.patch(f"/api/assistant/conversations/{cid}/", {"title": "  Gastos  "}, format="json")
    more = [{"role": "user", "content": "Hola"}, {"role": "assistant", "content": "¿Qué tal?"}]
    url = f"/api/assistant/conversations/{cid}/"
    body = api.patch(url, {"messages": more, "confirms": {"tok": "done"}}, format="json").json()
    assert body["title"] == "Gastos" and body["confirms"] == {"tok": "done"} and len(body["messages"]) == 2
    assert api.patch(url, {"messages": [{"role": "x"}]}, format="json").status_code == 400
    assert api.delete(f"/api/assistant/conversations/{cid}/").status_code == 204
    assert not Conversation.objects.exists()
