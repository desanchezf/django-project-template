"""Logs en JSON, una línea por evento, a stdout (los recoge Loki en platform)."""

import json
import logging
from datetime import UTC, datetime

from . import context

# Atributos estándar de LogRecord: el resto (lo pasado en `extra=`) se añade al JSON.
_RESERVED = set(vars(logging.makeLogRecord({}))) | {"message", "asctime", "request_id", "user_sub"}


class RequestContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = context.request_id.get()
        record.user_sub = context.user_sub.get()
        return True


class JSONFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key in ("request_id", "user_sub"):
            value = getattr(record, key, None)
            if value:
                data[key] = value
        for key, value in vars(record).items():
            if key not in _RESERVED and not key.startswith("_"):
                data[key] = value
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False, default=str)
