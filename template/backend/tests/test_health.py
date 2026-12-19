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
    assert body["checks"]["ollama"]["status"] == "skipped"


@pytest.mark.django_db
@responses.activate
def test_health_checks_ollama(client, settings):
    settings.OLLAMA_URL = "http://ollama:11434"
    responses.get("http://ollama:11434/api/version", json={"version": "0.40"})
    assert client.get("/health").json()["checks"]["ollama"]["status"] == "ok"


@pytest.mark.django_db
@responses.activate
def test_health_stays_200_when_ollama_is_down(client, settings):
    """Ollama corre fuera de docker: sin él solo fallan las funciones con IA, la app sigue sana."""
    settings.OLLAMA_URL = "http://ollama:11434"
    responses.get("http://ollama:11434/api/version", status=502)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["checks"]["ollama"]["status"] == "error"


@pytest.mark.django_db
def test_health_503_when_redis_down(client, settings):
    settings.REDIS_URL = "redis://127.0.0.1:1/0"
    resp = client.get("/health")
    assert resp.status_code == 503
    assert resp.json()["checks"]["redis"]["status"] == "error"


def test_liveness(client):
    assert client.get("/health/live").status_code == 200
