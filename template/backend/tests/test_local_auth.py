import pytest
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from rest_framework.test import APIClient


@pytest.fixture
def local(settings):
    settings.AUTH_MODE = "local"


def _login(username, password):
    return APIClient().post("/api/auth/login/", {"username": username, "password": password}, format="json")


@pytest.mark.django_db
def test_login_gives_token_with_the_profile_sub(local):
    call_command("ensure_user", "david", password="secreta-1", sub="sub-david", name="David")
    resp = _login("david", "secreta-1")
    assert resp.status_code == 200, resp.content
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {resp.json()['access_token']}")
    me = client.get("/api/me/").json()
    assert me["sub"] == "sub-david"
    assert me["claims"]["preferred_username"] == "david"
    assert me["claims"]["name"] == "David"
    assert me["is_admin"] is False


@pytest.mark.django_db
def test_superuser_is_admin(local):
    call_command("ensure_user", "admin", password="secreta-2", superuser=True)
    user = get_user_model().objects.get(username="admin")
    assert user.is_superuser and user.is_staff
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {_login('admin', 'secreta-2').json()['access_token']}")
    me = client.get("/api/me/").json()
    assert me["is_admin"] is True and me["is_staff"] is True


@pytest.mark.django_db
def test_staff_user_is_staff_but_not_admin(local):
    call_command("ensure_user", "david", password="secreta-3", staff=True)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {_login('david', 'secreta-3').json()['access_token']}")
    me = client.get("/api/me/").json()
    assert me["is_staff"] is True
    assert me["is_admin"] is False


@pytest.mark.django_db
def test_staff_change_applies_without_logging_in_again(local):
    call_command("ensure_user", "ana", password="secreta-4")
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {_login('ana', 'secreta-4').json()['access_token']}")
    assert client.get("/api/me/").json()["is_staff"] is False

    get_user_model().objects.filter(username="ana").update(is_staff=True)
    assert client.get("/api/me/").json()["is_staff"] is True

    get_user_model().objects.filter(username="ana").update(is_active=False)
    assert client.get("/api/me/").status_code == 401


@pytest.mark.django_db
def test_wrong_password_and_disabled_mode(local, settings):
    call_command("ensure_user", "david", password="secreta-1")
    assert _login("david", "otra").status_code == 400
    settings.AUTH_MODE = "oidc"
    assert _login("david", "secreta-1").status_code == 404


@pytest.mark.django_db
def test_local_token_not_accepted_in_oidc_mode(local, settings):
    call_command("ensure_user", "david", password="secreta-1")
    token = _login("david", "secreta-1").json()["access_token"]
    settings.AUTH_MODE = "oidc"
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    assert client.get("/api/me/").status_code == 401


@pytest.mark.django_db
def test_ensure_user_moves_the_username_to_the_given_sub():
    Profile = apps.get_model(settings.HUB_PROFILE_MODEL)
    Profile.objects.create(sub="viejo", username="david")
    call_command("ensure_user", "david", password="x", sub="nuevo")
    assert Profile.objects.get(sub="nuevo").username == "david"
    assert Profile.objects.get(sub="viejo").username == ""


@pytest.mark.django_db
def test_ensure_user_staff_flag():
    call_command("ensure_user", "david", "--password", "x", "--staff")
    user = get_user_model().objects.get(username="david")
    assert user.is_staff and not user.is_superuser
    call_command("ensure_user", "david", "--password", "x")
    user.refresh_from_db()
    assert not user.is_staff
