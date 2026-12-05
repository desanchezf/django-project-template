import json
import logging

from common import context
from common.logging import JSONFormatter, RequestContextFilter


def test_json_log_line_includes_context_and_extra():
    record = logging.makeLogRecord(
        {
            "name": "x",
            "levelno": logging.INFO,
            "levelname": "INFO",
            "msg": "hola %s",
            "args": ("mundo",),
            "event": "prueba",
        }
    )
    with context.acting_as("user-1", rid="req-1"):
        RequestContextFilter().filter(record)
    data = json.loads(JSONFormatter().format(record))
    assert data["msg"] == "hola mundo"
    assert data["level"] == "info"
    assert data["request_id"] == "req-1"
    assert data["user_sub"] == "user-1"
    assert data["event"] == "prueba"


def test_request_id_header(client, db):
    resp = client.get("/health/live", HTTP_X_REQUEST_ID="abc")
    assert resp["X-Request-ID"] == "abc"
