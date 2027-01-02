import pytest
from django.conf import settings as django_settings
from rest_framework.test import APIClient

from common import app_settings, retention
from common.models import AppSetting

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin_api(make_token):
    client = APIClient()
    token = make_token("boss", preferred_username="boss", groups=[django_settings.OIDC_ADMIN_GROUP])
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


def param(payload, key):
    return next(p for g in payload["groups"] for p in g["params"] if p["key"] == key)


def test_value_falls_back_to_settings_until_changed(settings):
    settings.NOTIFICATION_RETENTION_DAYS = 45
    assert app_settings.get("NOTIFICATION_RETENTION_DAYS") == 45
    app_settings.update({"NOTIFICATION_RETENTION_DAYS": 10})
    assert app_settings.get("NOTIFICATION_RETENTION_DAYS") == 10
    assert retention.days("NOTIFICATION_RETENTION_DAYS") == 10  # la retención lo usa
    app_settings.update({"NOTIFICATION_RETENTION_DAYS": None})
    assert app_settings.get("NOTIFICATION_RETENTION_DAYS") == 45
    assert not AppSetting.objects.exists()


def test_values_are_validated_before_saving_anything():
    with pytest.raises(app_settings.InvalidSettings) as exc:
        app_settings.update({"AUDIT_RETENTION_DAYS": 30, "PUSH_STALE_DAYS": -1, "AUDIT_ENABLED": "sí", "NOPE": 1})
    assert set(exc.value.errors) == {"PUSH_STALE_DAYS", "AUDIT_ENABLED", "NOPE"}
    assert "Como mínimo 0 días" in exc.value.errors["PUSH_STALE_DAYS"]
    assert not AppSetting.objects.exists()


def test_clean_types():
    days = app_settings.REGISTRY["AUDIT_RETENTION_DAYS"]
    assert app_settings.clean(days, 30.0) == 30
    with pytest.raises(ValueError):
        app_settings.clean(days, 1.5)
    with pytest.raises(ValueError):
        app_settings.clean(days, True)
    pct = app_settings.Param("X_PCT", "x", "percent", min=0, max=0.5)
    assert app_settings.clean(pct, 0.03) == 0.03
    with pytest.raises(ValueError, match="50 %"):
        app_settings.clean(pct, 0.9)


def test_api_lists_and_only_admins_change(api, admin_api):
    res = api.get("/api/settings/")
    assert res.status_code == 200
    assert res.json()["can_edit"] is False
    assert param(res.json(), "AUDIT_ENABLED")["value"] is True
    assert api.patch("/api/settings/", {"AUDIT_ENABLED": False}, format="json").status_code == 403

    res = admin_api.patch("/api/settings/", {"AUDIT_RETENTION_DAYS": 30}, format="json")
    assert res.status_code == 200, res.json()
    row = param(res.json(), "AUDIT_RETENTION_DAYS")
    assert (row["value"], row["default"], row["overridden"]) == (30, 365, True)
    assert AppSetting.objects.get(key="AUDIT_RETENTION_DAYS").updated_by == "boss"

    bad = admin_api.patch("/api/settings/", {"AUDIT_RETENTION_DAYS": -5}, format="json")
    assert bad.status_code == 400 and "AUDIT_RETENTION_DAYS" in bad.json()


def test_audit_can_be_switched_off(api, admin_api):
    from common.models import AuditEvent

    admin_api.patch("/api/settings/", {"AUDIT_ENABLED": False}, format="json")
    before = AuditEvent.objects.count()
    api.post("/api/push/test/")
    assert AuditEvent.objects.count() == before


def test_every_registered_param_has_a_value():
    """Una errata en la clave dejaría el parámetro sin valor (ni settings ni default)."""
    for key in app_settings.REGISTRY:
        assert app_settings.default(key) is not None, key
