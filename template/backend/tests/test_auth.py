import pytest
from django.apps import apps
from django.conf import settings
from rest_framework.test import APIClient


@pytest.mark.django_db
def test_me_creates_local_profile(api):
    resp = api.get("/api/me/")
    assert resp.status_code == 200
    assert resp.json()["sub"] == "user-1"
    Profile = apps.get_model(settings.HUB_PROFILE_MODEL)
    profile = Profile.objects.get(sub="user-1")
    assert profile.email == "ana@example.com"
    assert profile.username == "ana"


@pytest.mark.django_db
def test_requires_token():
    assert APIClient().get("/api/me/").status_code == 401


@pytest.mark.django_db
@pytest.mark.parametrize(
    "kwargs",
    [{"aud": "otra-app"}, {"iss": "https://malo.test/"}, {"exp_in": -3600}],
    ids=["audiencia", "emisor", "caducado"],
)
def test_rejects_invalid_tokens(make_token, kwargs):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {make_token(**kwargs)}")
    assert client.get("/api/me/").status_code == 401


@pytest.mark.django_db
def test_rejects_token_signed_with_other_key(make_token):
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    claims = {"sub": "x", "aud": "test-client", "iss": "https://auth.test/application/o/app/", "exp": 9999999999}
    forged = jwt.encode(claims, other, algorithm="RS256")
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {forged}")
    assert client.get("/api/me/").status_code == 401


@pytest.mark.django_db
def test_dev_sub_only_when_configured(settings):
    settings.AUTH_DEV_SUB = "dev-sub"
    resp = APIClient().get("/api/me/")
    assert resp.status_code == 200
    assert resp.json()["sub"] == "dev-sub"


@pytest.mark.django_db
@pytest.mark.parametrize(("groups", "is_admin"), [(["hub-admins"], True), (["otros"], False), (None, False)])
def test_admin_comes_from_idp_group(make_token, settings, groups, is_admin):
    settings.OIDC_ADMIN_GROUP = "hub-admins"
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {make_token(groups=groups)}")
    assert client.get("/api/me/").json()["is_admin"] is is_admin
