import pytest
import responses


@pytest.mark.django_db
def test_health_ok_with_database(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["checks"]["database"]["status"] == "ok"
    assert body["checks"]["redis"]["status"] == "skipped"
    assert body["checks"]["aduana"]["status"] == "skipped"


@pytest.mark.django_db
@responses.activate
def test_health_checks_aduana(client, settings):
    settings.ADUANA_URL = "http://aduana:8080"
    responses.get("http://aduana:8080/login", status=200)
    assert client.get("/health").json()["checks"]["aduana"]["status"] == "ok"


@pytest.mark.django_db
@responses.activate
def test_health_503_when_aduana_down(client, settings):
    settings.ADUANA_URL = "http://aduana:8080"
    responses.get("http://aduana:8080/login", status=502)
    resp = client.get("/health")
    assert resp.status_code == 503
    assert resp.json()["checks"]["aduana"]["status"] == "error"


@pytest.mark.django_db
def test_health_503_when_redis_down(client, settings):
    settings.REDIS_URL = "redis://127.0.0.1:1/0"
    resp = client.get("/health")
    assert resp.status_code == 503
    assert resp.json()["checks"]["redis"]["status"] == "error"


def test_liveness(client):
    assert client.get("/health/live").status_code == 200
