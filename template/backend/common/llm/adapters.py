"""Adaptadores de LLMPort. En producción solo AduanaAdapter: toda llamada a un modelo pasa por aduana."""

import base64
import logging
import time

import requests
from django.conf import settings
from prometheus_client import Counter, Histogram

from .. import context
from .ports import LLMUnavailable

logger = logging.getLogger(__name__)

LLM_REQUESTS = Counter("llm_requests_total", "Llamadas al LLM", ["adapter", "model", "status"])
LLM_TOKENS = Counter("llm_tokens_total", "Tokens del LLM", ["model", "kind"])
LLM_LATENCY = Histogram(
    "llm_request_seconds", "Duración de las llamadas al LLM", ["model"], buckets=(0.5, 1, 2, 5, 10, 30, 60, 120, 300)
)


def _has_images(messages: list[dict]) -> bool:
    return any(m.get("images") for m in messages)


class AduanaAdapter:
    """Habla la API de chat de Ollama a través de aduana (`POST {ADUANA_URL}/api/chat`).

    Se autentica con la clave de la app (ADUANA_API_KEY) y reenvía el token del usuario en `X-User-Token`
    (aduana aún no lo valida: queda listo para la auditoría por usuario)."""

    name = "aduana"

    def __init__(self, base_url: str | None = None, api_key: str | None = None, timeout: int | None = None):
        self.base_url = (base_url if base_url is not None else settings.ADUANA_URL).rstrip("/")
        self.api_key = api_key if api_key is not None else settings.ADUANA_API_KEY
        self.timeout = timeout or settings.ADUANA_TIMEOUT

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if token := context.user_token.get():
            headers["X-User-Token"] = token
        if sub := context.user_sub.get():
            headers["X-User-Sub"] = sub
        if rid := context.request_id.get():
            headers["X-Request-ID"] = rid
        return headers

    def chat(self, messages, *, schema=None, json_mode=False, temperature=None, max_tokens=None, model=None) -> str:
        if not self.base_url:
            raise LLMUnavailable("ADUANA_URL no está configurada")
        model = model or (settings.LLM_VISION_MODEL if _has_images(messages) else settings.LLM_MODEL)
        body = {
            "model": model,
            "stream": False,
            "options": {"num_predict": max_tokens or settings.LLM_MAX_TOKENS},
            "messages": [
                {
                    "role": m["role"],
                    "content": m["content"],
                    **({"images": [base64.b64encode(i).decode() for i in m["images"]]} if m.get("images") else {}),
                }
                for m in messages
            ],
        }
        if schema is not None:
            body["format"] = schema
        elif json_mode:
            body["format"] = "json"
        if temperature is not None:
            body["options"]["temperature"] = temperature
        started = time.monotonic()
        try:
            resp = requests.post(f"{self.base_url}/api/chat", json=body, headers=self._headers(), timeout=self.timeout)
        except requests.RequestException as exc:
            LLM_REQUESTS.labels(self.name, model, "unreachable").inc()
            raise LLMUnavailable(f"aduana no responde en {self.base_url}: {exc}") from exc
        elapsed = time.monotonic() - started
        LLM_LATENCY.labels(model).observe(elapsed)
        if resp.status_code != 200:
            LLM_REQUESTS.labels(self.name, model, str(resp.status_code)).inc()
            raise LLMUnavailable(f"aduana respondió {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        LLM_REQUESTS.labels(self.name, model, "200").inc()
        LLM_TOKENS.labels(model, "prompt").inc(data.get("prompt_eval_count", 0))
        LLM_TOKENS.labels(model, "completion").inc(data.get("eval_count", 0))
        logger.info(
            "llm chat",
            extra={
                "event": "llm_chat",
                "model": model,
                "ms": round(elapsed * 1000),
                "prompt_tokens": data.get("prompt_eval_count", 0),
                "completion_tokens": data.get("eval_count", 0),
            },
        )
        return data.get("message", {}).get("content", "")


class NullAdapter:
    """Sin modelo: quien lo use marca la función como no disponible en vez de inventarse nada."""

    name = "null"

    def chat(self, messages, **kwargs) -> str:
        raise LLMUnavailable("No hay modelo de lenguaje configurado (LLM_ADAPTER).")


class FakeAdapter:
    """Para tests: devuelve las respuestas de `replies` en orden y guarda las peticiones en `calls`."""

    name = "fake"

    def __init__(self, replies: list[str] | None = None):
        self.replies = list(replies or [])
        self.calls: list[dict] = []

    def chat(self, messages, **kwargs) -> str:
        self.calls.append({"messages": messages, **kwargs})
        if not self.replies:
            raise LLMUnavailable("FakeAdapter sin respuestas")
        return self.replies.pop(0)
