import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.cache import cache

from common import app_settings, llm
from common.llm.adapters import FakeAdapter

ISSUER = "https://auth.test/application/o/app"
AUDIENCE = "test-client"


@pytest.fixture(autouse=True)
def _clean(settings):
    settings.OIDC_ISSUER = ISSUER
    settings.OIDC_AUDIENCE = [AUDIENCE]
    settings.AUTH_MODE = "oidc"
    settings.AUTH_DEV_SUB = ""
    settings.OLLAMA_URL = ""
    settings.ASSISTANT_LOG_SECRET_KEY = "test-log-key"
    settings.REDIS_URL = ""
    cache.clear()
    app_settings.clear_cache()  # los valores de «Ajustes» de un test no pasan al siguiente
    yield
    llm.set_llm(None)
    app_settings.clear_cache()


@pytest.fixture(scope="session")
def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def make_token(rsa_key, monkeypatch):
    """Firma tokens como lo haría Authentik y hace que la validación use la clave pública de prueba."""

    class _Key:
        key = rsa_key.public_key()

    from common import auth

    class _Client:
        def get_signing_key_from_jwt(self, token):
            return _Key()

    monkeypatch.setattr(auth, "_jwks_client", _Client())

    def _make(sub="user-1", *, aud=AUDIENCE, iss=ISSUER + "/", exp_in=300, **claims):
        payload = {
            "sub": sub,
            "aud": aud,
            "iss": iss,
            "exp": int(time.time()) + exp_in,
            "iat": int(time.time()),
            **claims,
        }
        return jwt.encode(payload, rsa_key, algorithm="RS256", headers={"kid": "test"})

    return _make


@pytest.fixture
def api(make_token):
    from rest_framework.test import APIClient

    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {make_token(preferred_username='ana', email='ana@example.com')}")
    return client


@pytest.fixture
def fake_llm():
    fake = FakeAdapter()
    llm.set_llm(fake)
    return fake
