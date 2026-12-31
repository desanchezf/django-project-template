import json
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.utils import timezone

from common import notifications, retention, user_data
from common.auth import profile_model
from common.models import AuditEvent, Notice, PushSubscription, TaskNotification


@pytest.mark.django_db
def test_writes_are_audited_without_the_request_body(api):
    sub = api.get("/api/me/").json()["sub"]
    note = notifications.notify("Copia", "Hecha", owner_sub=sub)[0]
    assert AuditEvent.objects.count() == 0  # las lecturas no se apuntan

    api.post(
        f"/api/notifications/t{note.pk}/read/",
        {"secreto": "no-sale"},
        format="json",
        HTTP_X_FORWARDED_FOR="100.64.0.7, 172.18.0.2",
        HTTP_USER_AGENT="Safari iPhone",
    )
    event = AuditEvent.objects.get()
    assert (event.actor_sub, event.actor_name, event.action, event.channel) == (sub, "ana", "action", "api")
    assert (event.method, event.path, event.object_id, event.status) == (
        "POST",
        f"/api/notifications/t{note.pk}/read/",
        f"t{note.pk}",
        200,
    )
    assert event.ip == "100.64.0.7" and event.user_agent == "Safari iPhone"
    assert "no-sale" not in json.dumps([str(v) for v in vars(event).values()])


@pytest.mark.django_db
def test_failed_writes_keep_their_status(api):
    api.post("/api/notifications/x9/read/")
    assert AuditEvent.objects.get().status == 404


@pytest.mark.django_db
def test_local_login_is_audited(client, settings):
    settings.AUTH_MODE = "local"
    get_user_model().objects.create_user("ana", password="buena-clave-1")
    client.post("/api/auth/login/", {"username": "ana", "password": "mala"}, content_type="application/json")
    client.post("/api/auth/login/", {"username": "ana", "password": "buena-clave-1"}, content_type="application/json")
    assert list(AuditEvent.objects.order_by("pk").values_list("action", "actor_name", "channel")) == [
        ("login_failed", "ana", "auth"),
        ("login", "ana", "auth"),
    ]


@pytest.mark.django_db
def test_activity_is_only_yours_unless_admin(api, make_token):
    from rest_framework.test import APIClient

    sub = api.get("/api/me/").json()["sub"]
    AuditEvent.objects.create(actor_sub=sub, action="create", channel="api", method="POST", path="/api/x/", status=201)
    AuditEvent.objects.create(
        actor_sub="otro", action="delete", channel="api", method="DELETE", path="/api/y/", status=204
    )
    mine = api.get("/api/me/activity/").json()
    assert [e["path"] for e in mine["items"]] == ["/api/x/"] and "actor_sub" not in mine["items"][0]
    assert api.get("/api/me/activity/?all=1").status_code == 403

    admin = APIClient()
    admin.credentials(HTTP_AUTHORIZATION=f"Bearer {make_token('jefa', groups=['hub-admins'])}")
    everyone = admin.get("/api/me/activity/?all=1").json()
    assert {e["actor_sub"] for e in everyone["items"]} >= {sub, "otro"}


@pytest.mark.django_db
def test_export_has_your_rows_and_no_secrets(api):
    sub = api.get("/api/me/").json()["sub"]
    notifications.notify("Copia", "Mía", owner_sub=sub)
    notifications.notify("Copia", "Ajena", owner_sub="otro")
    PushSubscription.objects.create(
        owner_sub=sub, endpoint="https://push.example.com/a", p256dh="clave", auth="secreta", device="iPhone · Safari"
    )
    response = api.get("/api/me/export/")
    assert response["Content-Disposition"].startswith("attachment;")
    data = json.loads(b"".join(response.streaming_content))
    assert data["sub"] == sub
    assert [r["title"] for r in data["models"]["common.TaskNotification"]] == ["Mía"]
    assert data["models"]["common.PushSubscription"][0]["device"] == "iPhone · Safari"
    assert "secreta" not in json.dumps(data) and "push.example.com" not in json.dumps(data)
    assert AuditEvent.objects.filter(action="export", actor_sub=sub).exists()
    assert api.get("/api/me/data/").json()["counts"]["common.TaskNotification"] == 1


@pytest.mark.django_db
def test_delete_command_removes_only_that_user(capsys):
    profile_model().objects.create(sub="ana")
    profile_model().objects.create(sub="luis")
    notifications.notify("Copia", "Hecha")
    with pytest.raises(CommandError):
        call_command("user_data", "delete", "--sub", "ana")
    call_command("user_data", "delete", "--sub", "ana", "--yes")
    assert list(profile_model().objects.values_list("sub", flat=True)) == ["luis"]
    assert list(TaskNotification.objects.values_list("owner_sub", flat=True)) == ["luis"]


@pytest.mark.django_db
def test_retention_deletes_only_old_records(settings):
    settings.NOTIFICATION_RETENTION_DAYS = 90
    settings.AUDIT_RETENTION_DAYS = 0  # 0: siempre
    old = timezone.now() - timedelta(days=120)
    kept, gone = (
        notifications.notify("Copia", "Reciente", owner_sub="ana")[0],
        notifications.notify("Copia", "Vieja", owner_sub="ana")[0],
    )
    TaskNotification.objects.filter(pk=gone.pk).update(created_at=old)
    Notice.objects.create(owner_sub="ana", title="Descartado hace mucho", dismissed_at=old)
    Notice.objects.create(owner_sub="ana", title="Activo")
    event = AuditEvent.objects.create(action="create", channel="api", method="POST", path="/", status=201)
    AuditEvent.objects.filter(pk=event.pk).update(created_at=old)

    assert retention.apply(dry_run=True)["notificaciones"] == 1
    result = retention.apply()
    assert result["notificaciones"] == 1 and result["avisos descartados"] == 1 and "auditoría" not in result
    assert list(TaskNotification.objects.values_list("pk", flat=True)) == [kept.pk]
    assert list(Notice.objects.values_list("title", flat=True)) == ["Activo"]
    assert AuditEvent.objects.count() == 1


def test_owned_models_start_with_the_profile():
    models = user_data.owned_models()
    assert models[0] is profile_model()
    assert TaskNotification in models and PushSubscription in models


@pytest.mark.django_db
def test_reads_leave_a_usage_log_line(api, caplog):
    with caplog.at_level("INFO", logger="common.usage"):
        api.get("/api/notifications/")
    usage = [r.usage for r in caplog.records if r.name == "common.usage"]
    assert usage and usage[-1]["method"] == "GET" and usage[-1]["status"] == 200 and usage[-1]["user"] == "ana"


@pytest.mark.django_db
def test_audit_metrics_come_from_the_table():
    from common.audit import AuditCollector

    now = timezone.now()
    AuditEvent.objects.create(actor_sub="s1", actor_name="ana", action="create", channel="api", status=201)
    AuditEvent.objects.create(actor_sub="s2", actor_name="", action="update", channel="admin", status=302)
    AuditEvent.objects.create(actor_sub="", action="login_failed", channel="login", status=400)
    AuditEvent.objects.filter(actor_sub="s2").update(created_at=now - timedelta(days=3))

    metrics = {m.name: m for m in AuditCollector().build()}
    events = {tuple(s.labels.values()): s.value for s in metrics["hub_audit_events_24h"].samples}
    assert events == {("create", "api", "ana"): 1, ("login_failed", "login", "anónimo"): 1}
    active = {s.labels["window"]: s.value for s in metrics["hub_audit_active_users"].samples}
    assert active == {"1d": 1, "7d": 2, "30d": 2}
    assert metrics["hub_audit_login_failures_1h"].samples[0].value == 1
    users = {s.labels["user"] for s in metrics["hub_audit_last_event_timestamp_seconds"].samples}
    assert users == {"ana", "s2"}


def test_secret_named_fields_never_leave_in_the_export():
    for name in ("vault_github_token", "api_key", "password", "client_secret", "git_ssh_key"):
        assert user_data.SECRET_NAME.search(name)
    for name in ("notes", "title", "license_plate"):
        assert not user_data.SECRET_NAME.search(name)


def test_child_models_have_at_least_one_path():
    for model, paths in user_data.child_models(user_data.owned_models()):
        assert paths and all(p.endswith(("__sub", "__owner_sub")) for p in paths), model
