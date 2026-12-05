"""Comprobaciones de `/health`: dependencias reales (base de datos, Redis si se usa y aduana)."""

import time
from collections.abc import Callable

import redis
import requests
from django.conf import settings
from django.db import connection

CHECK_TIMEOUT = 3


def check_database() -> str:
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    return "ok"


def check_redis() -> str:
    if not settings.REDIS_URL:
        return "skipped"
    client = redis.Redis.from_url(
        settings.REDIS_URL, socket_timeout=CHECK_TIMEOUT, socket_connect_timeout=CHECK_TIMEOUT
    )
    try:
        client.ping()
    finally:
        client.close()
    return "ok"


def check_aduana() -> str:
    """aduana no tiene /health todavía: basta con que su panel responda sin error de servidor."""
    if not settings.ADUANA_URL:
        return "skipped"
    resp = requests.get(f"{settings.ADUANA_URL}/login", timeout=CHECK_TIMEOUT, allow_redirects=False)
    if resp.status_code >= 500:
        raise RuntimeError(f"HTTP {resp.status_code}")
    return "ok"


CHECKS: dict[str, Callable[[], str]] = {
    "database": check_database,
    "redis": check_redis,
    "aduana": check_aduana,
}


def run_checks() -> tuple[bool, dict]:
    results, healthy = {}, True
    for name, check in CHECKS.items():
        started = time.monotonic()
        try:
            status, error = check(), None
        except Exception as exc:  # noqa: BLE001 — cualquier fallo de una dependencia es "error"
            status, error, healthy = "error", f"{type(exc).__name__}: {exc}"[:300], False
        results[name] = {"status": status, "ms": round((time.monotonic() - started) * 1000, 1)}
        if error:
            results[name]["error"] = error
    return healthy, results
