import base64
import secrets
from datetime import time
from unittest import mock

import pytest
from django.utils import timezone

from common import notifications, push, tasks
from common.models import Notice, PushSettings, PushSubscription

KEY = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
SUBSCRIPTION = {"endpoint": "https://push.example.com/abc", "keys": {"p256dh": "BPkey", "auth": "authkey"}}


@pytest.fixture
def vapid(settings):
    settings.WEB_PUSH_VAPID_SECRET_KEY = KEY
    return KEY


@pytest.fixture
def sent():
    """Lo que se habría mandado (sin red): una lista de (endpoint, datos)."""
    calls = []
    with mock.patch.object(push, "_send", side_effect=lambda sub, data, urgency: calls.append((sub.endpoint, data))):
        yield calls


def test_public_key_is_an_uncompressed_p256_point(vapid):
    raw = base64.urlsafe_b64decode(push.public_key() + "==")
    assert len(raw) == 65 and raw[0] == 4
    assert push.enabled()


def test_without_or_with_a_bad_key_push_is_off(settings):
    settings.WEB_PUSH_VAPID_SECRET_KEY = ""
    assert not push.enabled()
    settings.WEB_PUSH_VAPID_SECRET_KEY = "changeme"
    assert not push.enabled()


def test_real_send_signs_with_the_vapid_key(vapid):
    """pywebpush de verdad (sin red): cifra el contenido y firma el JWT de VAPID con la clave de settings."""
    sub = PushSubscription(endpoint="https://push.example.com/x", p256dh="", auth="")
    # Claves del navegador de prueba: un punto P-256 válido y 16 bytes de auth
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    browser = ec.generate_private_key(ec.SECP256R1()).public_key()
    sub.p256dh = base64.urlsafe_b64encode(browser.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)).decode()
    sub.auth = base64.urlsafe_b64encode(secrets.token_bytes(16)).decode()
    with mock.patch("requests.post") as post:
        post.return_value = mock.Mock(status_code=201, text="")
        push._send(sub, {"title": "Hola"}, "high")
    headers = post.call_args.kwargs["headers"]
    assert headers["Authorization"].startswith("vapid t=") and f"k={push.public_key()}" in headers["Authorization"]
    assert headers["Urgency"] == "high" and headers["TTL"] == str(push.TTL)


@pytest.mark.django_db
def test_api_subscribe_settings_test_and_unsubscribe(api, vapid, sent):
    state = api.get("/api/push/").json()
    assert state["enabled"] and state["public_key"] == push.public_key() and state["devices"] == []
    assert state["settings"]["mode"] == "default" and state["settings"]["preview"] is False

    created = api.post(
        "/api/push/subscriptions/", SUBSCRIPTION, format="json", HTTP_USER_AGENT="Mozilla (iPhone) Safari"
    )
    assert created.status_code == 201
    assert [d["device"] for d in created.json()["devices"]] == ["iPhone · Safari"]

    changed = api.put(
        "/api/push/settings/", {"mode": "all", "quiet_start": "23:00", "quiet_end": "08:00"}, format="json"
    )
    assert changed.json()["settings"] | {} == {
        "mode": "all",
        "preview": False,
        "quiet_start": "23:00:00",
        "quiet_end": "08:00:00",
    }

    assert api.post("/api/push/test/").json() == {"sent": 1, "dropped": 0, "failed": 0}
    assert sent[0][0] == SUBSCRIPTION["endpoint"]

    gone = api.delete("/api/push/subscriptions/", {"endpoint": SUBSCRIPTION["endpoint"]}, format="json")
    assert gone.json()["devices"] == []


@pytest.mark.django_db
def test_api_rejects_http_endpoints_and_push_without_key(api, settings):
    settings.WEB_PUSH_VAPID_SECRET_KEY = KEY
    bad = api.post("/api/push/subscriptions/", {**SUBSCRIPTION, "endpoint": "http://x.example.com/1"}, format="json")
    assert bad.status_code == 400
    settings.WEB_PUSH_VAPID_SECRET_KEY = ""
    assert api.post("/api/push/subscriptions/", SUBSCRIPTION, format="json").status_code == 503


@pytest.mark.django_db
def test_endpoints_of_others_cannot_be_deleted(api, vapid):
    PushSubscription.objects.create(owner_sub="otro", endpoint="https://push.example.com/otro", p256dh="k", auth="a")
    other = PushSubscription.objects.get()
    api.delete(f"/api/push/subscriptions/?id={other.pk}")
    assert PushSubscription.objects.filter(pk=other.pk).exists()


@pytest.mark.django_db
def test_notify_queues_a_push_after_commit_only_if_wanted(vapid, sent, django_capture_on_commit_callbacks):
    PushSubscription.objects.create(owner_sub="ana", endpoint="https://push.example.com/a", p256dh="k", auth="a")
    with mock.patch.object(tasks.send_push, "delay", side_effect=tasks.send_push) as delay:
        with django_capture_on_commit_callbacks(execute=True):
            notifications.notify("Copia de seguridad", "Copia hecha (120 MB)", level="success", owner_sub="ana")
        assert delay.call_count == 0  # por defecto, lo que va bien no se manda
        with django_capture_on_commit_callbacks(execute=True):
            notifications.notify("Copia de seguridad", "Falló la copia", "Sin destino", level="error", owner_sub="ana")
    assert len(sent) == 1
    # Sin «mostrar el contenido»: solo de dónde viene, nunca el detalle
    data = sent[0][1]
    assert data["title"] == push.settings.APP_TITLE and data["body"] == "Nueva notificación: Copia de seguridad"
    base = getattr(push.settings, "HUB_APP_BASE", f"/{push.settings.HUB_APP_ID}")
    assert data["url"] == f"{base}/notificaciones"
    assert "Falló" not in str(data) and "Sin destino" not in str(data)


@pytest.mark.django_db
def test_preview_shows_the_title_and_a_short_body(vapid, sent, django_capture_on_commit_callbacks):
    PushSubscription.objects.create(owner_sub="ana", endpoint="https://push.example.com/a", p256dh="k", auth="a")
    PushSettings.objects.create(owner_sub="ana", mode="all", preview=True)
    with mock.patch.object(tasks.send_push, "delay", side_effect=tasks.send_push):
        with django_capture_on_commit_callbacks(execute=True):
            notifications.notify("Avisos con IA", "Avisos generados: 2", "x" * 300, link="avisos", owner_sub="ana")
    data = sent[0][1]
    assert data["title"] == "Avisos generados: 2" and len(data["body"]) == push.BODY_MAX + 1
    assert data["url"].endswith("/avisos")


def test_modes_and_quiet_hours():
    prefs = PushSettings(mode="default")
    assert push.wanted(prefs, kind="notice", level="info")
    assert not push.wanted(prefs, kind="task", level="success")
    assert push.wanted(prefs, kind="task", level="warn")
    assert not push.wanted(PushSettings(mode="problems"), kind="task", level="warn")
    assert push.wanted(PushSettings(mode="problems"), kind="task", level="error")
    assert not push.wanted(PushSettings(mode="off"), kind="task", level="error")

    night = PushSettings(quiet_start=time(23), quiet_end=time(8))
    at = lambda h: timezone.make_aware(timezone.datetime(2026, 12, 31, h, 30))  # noqa: E731
    assert push.in_quiet_hours(night, at(2)) and push.in_quiet_hours(night, at(23))
    assert not push.in_quiet_hours(night, at(12))
    assert not push.in_quiet_hours(PushSettings(), at(2))


@pytest.mark.django_db
def test_expired_subscriptions_are_dropped(vapid):
    from pywebpush import WebPushException

    PushSubscription.objects.create(owner_sub="ana", endpoint="https://push.example.com/a", p256dh="k", auth="a")
    PushSubscription.objects.create(owner_sub="ana", endpoint="https://push.example.com/b", p256dh="k", auth="a")

    def fail(sub, data, urgency):
        status = 410 if sub.endpoint.endswith("/a") else 500
        raise WebPushException("no", response=mock.Mock(status_code=status))

    with mock.patch.object(push, "_send", side_effect=fail):
        assert push.deliver("ana", {"title": "x"}) == {"sent": 0, "dropped": 1, "failed": 1}
    assert list(PushSubscription.objects.values_list("endpoint", "failures")) == [("https://push.example.com/b", 1)]


@pytest.mark.django_db
def test_only_new_notices_are_pushed(vapid, fake_llm, monkeypatch):
    import json

    from common import mcp, notices
    from common.auth import profile_model

    monkeypatch.setitem(mcp.TOOLS, "datos_prueba", mcp.Tool("datos_prueba", "Datos", mcp.EMPTY_SCHEMA, lambda u: "x"))
    monkeypatch.setattr(notices, "CONFIG", notices.Config())
    notices.configure(tools=["datos_prueba"])
    profile_model().objects.create(sub="ana")
    Notice.objects.create(owner_sub="ana", title="Ya estaba")
    fake_llm.replies.append(
        json.dumps(
            {
                "notices": [
                    {"title": "Ya estaba", "detail": "", "level": "info", "link": ""},
                    {"title": "Nuevo", "detail": "", "level": "warn", "link": ""},
                ]
            }
        )
    )
    with mock.patch.object(push, "notify_notices") as spy:
        notices.generate("ana")
    assert [n.title for n in spy.call_args.args[0]] == ["Nuevo"]
