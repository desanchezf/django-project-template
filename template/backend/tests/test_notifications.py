from unittest import mock

import pytest

from common import notifications, tasks
from common.auth import profile_model
from common.llm import LLMUnavailable
from common.models import Notice, NoticeSettings, TaskNotification


@pytest.mark.django_db
def test_notify_without_owner_goes_to_every_profile():
    Profile = profile_model()
    Profile.objects.create(sub="ana")
    Profile.objects.create(sub="luis")
    notifications.notify("Copia de seguridad", "Copia hecha", "120 MB", level="success")
    assert sorted(TaskNotification.objects.values_list("owner_sub", flat=True)) == ["ana", "luis"]


@pytest.mark.django_db
def test_api_lists_shows_the_detail_and_marks_as_read(api):
    sub = api.get("/api/me/").json()["sub"]
    old = notifications.notify("Avisos con IA", "Avisos generados: 2", "• Uno\n• Dos", owner_sub=sub)[0]
    new = notifications.notify("Copia de seguridad", "Falló la copia", "Sin destino", level="error", owner_sub=sub)[0]
    notifications.notify("Copia de seguridad", "Ajena", owner_sub="otro")

    data = api.get("/api/notifications/").json()
    assert [n["title"] for n in data["items"]] == ["Falló la copia", "Avisos generados: 2"]
    assert data["unread"] == 2
    assert data["items"][0] == data["items"][0] | {"id": f"t{new.pk}", "level": "error", "read": False}

    detail = api.get(f"/api/notifications/t{old.pk}/").json()
    assert detail["message"] == "• Uno\n• Dos"
    assert api.post(f"/api/notifications/t{old.pk}/read/").json()["read"] is True
    assert api.get("/api/notifications/").json()["unread"] == 1
    assert [n["title"] for n in api.get("/api/notifications/?unread=1").json()["items"]] == ["Falló la copia"]
    assert [n["title"] for n in api.get("/api/notifications/?q=avisos").json()["items"]] == ["Avisos generados: 2"]

    assert api.post("/api/notifications/read-all/").json()["marked"] == 1
    assert api.get("/api/notifications/").json()["unread"] == 0


@pytest.mark.django_db
def test_other_users_notifications_are_not_reachable(api):
    other = notifications.notify("Copia de seguridad", "Ajena", owner_sub="otro")[0]
    assert api.get(f"/api/notifications/t{other.pk}/").status_code == 404
    assert api.post(f"/api/notifications/t{other.pk}/read/").status_code == 404
    assert api.get("/api/notifications/x1/").status_code == 404


@pytest.mark.django_db
def test_pages_go_back_in_time(api, monkeypatch):
    sub = api.get("/api/me/").json()["sub"]
    monkeypatch.setattr(notifications, "PAGE", 2)
    for i in range(3):
        notifications.notify("Prueba", f"N{i}", owner_sub=sub)
    first = api.get("/api/notifications/").json()
    assert [n["title"] for n in first["items"]] == ["N2", "N1"]
    second = api.get("/api/notifications/", {"before": first["next_before"]}).json()
    assert [n["title"] for n in second["items"]] == ["N0"]
    assert second["next_before"] is None


@pytest.mark.django_db
def test_tasks_leave_a_notification():
    profile_model().objects.create(sub="ana")
    with mock.patch.object(tasks.backup, "run", return_value={"ok": False, "error": "No hay destino"}):
        tasks.backup_to_data_backup()
    failed = TaskNotification.objects.get(source="Copia de seguridad")
    assert (failed.level, failed.message) == ("error", "No hay destino")

    with mock.patch("common.notices.generate", return_value=[Notice(title="ITV caducada", detail="El 01/12")]):
        tasks.generate_notices("ana")
    done = TaskNotification.objects.get(source="Avisos con IA")
    assert done.title == "Avisos nuevos: 1"
    assert "ITV caducada: El 01/12" in done.message

    # los que ya estaban no se vuelven a notificar
    again = Notice(title="ITV caducada", detail="El 01/12")
    again.is_new = False
    with mock.patch("common.notices.generate", return_value=[again]):
        tasks.generate_notices("ana")
    assert TaskNotification.objects.filter(source="Avisos con IA").count() == 1

    with mock.patch("common.notices.generate", side_effect=LLMUnavailable("Ollama no responde")):
        tasks.generate_notices("ana")
    assert TaskNotification.objects.filter(source="Avisos con IA", level="error").count() == 1

    # el mismo fallo en las vueltas siguientes no se repite
    NoticeSettings.objects.filter(owner_sub="ana").update(last_error="Ollama no responde")
    with mock.patch("common.notices.generate", side_effect=LLMUnavailable("Ollama no responde")):
        tasks.generate_notices("ana")
    assert TaskNotification.objects.filter(source="Avisos con IA", level="error").count() == 1


def test_legacy_rows_get_a_title_and_a_level():
    assert notifications._legacy_title("Falló la captura de cuotas de oddspapi: Read timed out.") == (
        "Falló la captura de cuotas de oddspapi"
    )
    assert notifications._legacy_level("source", "Falló la captura") == "error"
    assert notifications._legacy_level("system", "Alerta: El feed lleva 10 min sin datos") == "warn"
    assert notifications._legacy_level("system", "Resuelto: El feed lleva 10 min sin datos") == "success"
    assert notifications._legacy_level("forecast", "Nuevo pronóstico") == "info"
