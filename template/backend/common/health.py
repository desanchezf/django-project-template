"""Comprobaciones de `/health`: dependencias reales (base de datos, Redis si se usa y Ollama).

Ollama corre en el host, fuera de docker: si no responde se marca como error, pero no deja la app como no sana
(sin modelo, solo dejan de funcionar las funciones con IA)."""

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


def check_ollama() -> str:
    if not settings.OLLAMA_URL or settings.LLM_ADAPTER.rsplit(".", 1)[-1] != "OllamaAdapter":
        return "skipped"
    resp = requests.get(f"{settings.OLLAMA_URL}/api/version", timeout=CHECK_TIMEOUT)
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code}")
    return "ok"


CHECKS: dict[str, Callable[[], str]] = {
    "database": check_database,
    "redis": check_redis,
    "ollama": check_ollama,
}

# Si fallan, /health lo dice pero sigue respondiendo 200
OPTIONAL = {"ollama"}


def run_checks() -> tuple[bool, dict]:
    results, healthy = {}, True
    for name, check in CHECKS.items():
        started = time.monotonic()
        try:
            status, error = check(), None
        except Exception as exc:  # noqa: BLE001 — cualquier fallo de una dependencia es "error"
            status, error = "error", f"{type(exc).__name__}: {exc}"[:300]
            healthy = healthy and name in OPTIONAL
        results[name] = {"status": status, "ms": round((time.monotonic() - started) * 1000, 1)}
        if error:
            results[name]["error"] = error
    return healthy, results
