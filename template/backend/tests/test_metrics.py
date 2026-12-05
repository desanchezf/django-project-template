import pytest


@pytest.mark.django_db
def test_metrics_prometheus_format(client):
    client.get("/health")
    resp = client.get("/metrics")
    assert resp.status_code == 200
    assert resp["Content-Type"].startswith("text/plain")
    text = resp.content.decode()
    assert "django_http_requests_total_by_method_total" in text
    assert "llm_requests_total" in text
