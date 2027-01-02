import json
from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone

from common import mcp, notices
from common.auth import profile_model
from common.llm import LLMUnavailable
from common.models import Notice, NoticeSettings

REPLY = {
    "notices": [
        {"title": "ITV caducada", "detail": "Tocaba el 01/12.", "level": "neg", "link": "/pantalla"},
        {"title": "Sin enlace válido", "detail": "", "level": "raro", "link": "/no-existe"},
    ]
}


@pytest.fixture
def configured(monkeypatch):
    """Una herramienta de lectura de prueba y la configuración de avisos que la usa."""
    calls = []

    def datos(user):
        calls.append(user.sub)
        return "La ITV caducó el 01/12."

    monkeypatch.setitem(mcp.TOOLS, "datos_prueba", mcp.Tool("datos_prueba", "Datos", mcp.EMPTY_SCHEMA, datos))
    monkeypatch.setattr(notices, "CONFIG", notices.Config())
    notices.configure(tools=["datos_prueba"], cadence=(2, "hours"), focus="la ITV", links={"/pantalla": "Pantalla"})
    return calls


@pytest.mark.django_db
def test_generate_reads_the_data_and_replaces_the_active_notices(configured, fake_llm):
    old = Notice.objects.create(owner_sub="sub-ana", title="Viejo")
    gone = Notice.objects.create(owner_sub="sub-ana", title="Descartado", dismissed_at=timezone.now())
    fake_llm.replies.append(json.dumps(REPLY))

    created = notices.generate("sub-ana")

    assert configured == ["sub-ana"]
    prompt = fake_llm.calls[0]["messages"]
    assert "La ITV caducó el 01/12." in prompt[1]["content"]
    assert "la ITV" in prompt[0]["content"] and "- Descartado" in prompt[0]["content"]
    assert [(n.title, n.level, n.link) for n in created] == [
        ("ITV caducada", "neg", "/pantalla"),
        ("Sin enlace válido", "info", ""),
    ]
    assert not Notice.objects.filter(pk=old.pk).exists()
    assert Notice.objects.filter(pk=gone.pk).exists()  # los descartados se guardan para no repetirlos
    conf = NoticeSettings.objects.get(owner_sub="sub-ana")
    assert (conf.cadence_value, conf.cadence_unit, conf.running) == (2, "hours", False)
    assert conf.next_run_at - conf.last_run_at == timedelta(hours=2)


@pytest.mark.django_db
def test_failed_generation_keeps_the_notices_and_retries_soon(configured, fake_llm):
    Notice.objects.create(owner_sub="sub-ana", title="Sigue")
    with pytest.raises(LLMUnavailable):
        notices.generate("sub-ana")  # FakeAdapter sin respuestas: LLMUnavailable
    conf = NoticeSettings.objects.get(owner_sub="sub-ana")
    assert conf.last_error and not conf.running
    assert Notice.objects.filter(title="Sigue").exists()


@pytest.mark.django_db
def test_tick_queues_only_the_users_that_are_due(configured):
    profile_model().objects.create(sub="sub-ana", username="ana")
    profile_model().objects.create(sub="sub-luis", username="luis")
    notices.settings_for("sub-luis")
    NoticeSettings.objects.filter(owner_sub="sub-luis").update(next_run_at=timezone.now() + timedelta(days=1))

    from common.tasks import notices_tick

    with mock.patch("common.tasks.generate_notices.delay") as delay:
        notices_tick()
        notices_tick()  # ya está «en marcha»: no se encola dos veces
    delay.assert_called_once_with("sub-ana")


@pytest.mark.django_db
def test_api_lists_dismisses_and_changes_the_cadence(api, configured):
    sub = api.get("/api/me/").json()["sub"]
    notice = Notice.objects.create(owner_sub=sub, title="Hola", level="warn")
    Notice.objects.create(owner_sub="otro", title="Ajeno")

    data = api.get("/api/notices/").json()
    assert [n["title"] for n in data["notices"]] == ["Hola"]
    assert data["configured"] is True
    assert (data["settings"]["cadence_value"], data["settings"]["cadence_unit"]) == (2, "hours")

    resp = api.patch("/api/notices/settings/", {"cadence_value": 30, "cadence_unit": "minutes"}, format="json")
    assert resp.status_code == 200, resp.content
    assert resp.json()["settings"]["cadence_unit"] == "minutes"
    assert api.patch("/api/notices/settings/", {"cadence_unit": "años"}, format="json").status_code == 400

    assert api.post(f"/api/notices/{notice.id}/dismiss/").status_code == 204
    assert api.get("/api/notices/").json()["notices"] == []

    with mock.patch("common.tasks.generate_notices.delay") as delay:
        assert api.post("/api/notices/run/").json()["settings"]["running"] is True
    delay.assert_called_once_with(sub)


def test_percentages_keep_only_the_whole_part():
    assert notices._whole_percents("La lectura está en un 4.27928 % y lleva 3,5 días") == (
        "La lectura está en un 4 % y lleva 3,5 días"
    )
    assert notices._whole_percents("Al 80,9%") == "Al 80%"


def test_far_done_and_contradictory_notices_are_dropped():
    from datetime import date

    from common.notices import _clean

    today = date(2026, 12, 27)
    items = [
        {"title": "ITV del coche", "detail": "Vence el 15/04/2027."},  # a más de 30 días
        {"title": "Seguro", "detail": "Vence el 10 de enero de 2027."},  # dentro de 30 días
        {"title": "Copia de seguridad", "detail": "La tarea ya está completada."},
        {"title": "Revisión pendiente", "detail": "La revisión no está completada desde el 01/12/2026."},
        {"title": "Recordatorio vencido", "detail": "Vence el 05/01/2027."},  # el título contradice el detalle
        {"title": "Sin fecha", "detail": "Faltan registros de esta semana."},
        {"title": "Factura atrasada", "detail": "Debía pagarse el 2026-12-20; la siguiente, el 2027-06-01."},
    ]
    titles = [n["title"] for n in _clean(items, today)]
    assert titles == ["Seguro", "Revisión pendiente", "Sin fecha", "Factura atrasada"]


def test_notices_with_dates_or_ages_not_in_the_data_are_dropped():
    from datetime import date

    from common.notices import _clean

    today = date(2027, 1, 2)
    data = "Última medida (24/12/2026). Último cardio: 2026-10-12T18:20. Señal: vence 2027-01-03T09:39. Hace 82 días."
    items = [
        {"title": "Hace 87 días que no te mides", "detail": "Última medida: 07/10/2026."},  # fecha inventada
        {"title": "Medidas al día", "detail": "Última medida: 24/12/2026."},
        {"title": "Hace 82 días que no entrenas", "detail": "Último entreno: 12/10/2026."},
        {"title": "Hace 40 días que no entrenas", "detail": "Sin entrenos."},  # antigüedad sin base
        {"title": "Señal", "detail": "Vence el 03/01/2027."},
        {"title": "TODOs abiertos", "detail": "Desde el 24/12/2026, hace más de un mes."},  # son 9 días
        {"title": "Resumen de hoy", "detail": "Hoy, 02/01/2027, nada más."},
    ]
    titles = [n["title"] for n in _clean(items, today, data)]
    assert titles == ["Medidas al día", "Hace 82 días que no entrenas", "Señal", "Resumen de hoy"]
