"""Adaptadores de LLMPort. En producción OllamaAdapter: Ollama nativo en el host, con cada llamada registrada en
la app `assistant`."""

import base64
import logging
import time

import requests
from django.conf import settings
from prometheus_client import Counter, Histogram

from .ports import LLMUnavailable

logger = logging.getLogger(__name__)

LLM_REQUESTS = Counter("llm_requests_total", "Llamadas al LLM", ["adapter", "model", "status"])
LLM_TOKENS = Counter("llm_tokens_total", "Tokens del LLM", ["model", "kind"])
LLM_LATENCY = Histogram(
    "llm_request_seconds", "Duración de las llamadas al LLM", ["model"], buckets=(0.5, 1, 2, 5, 10, 30, 60, 120, 300)
)


def _has_images(messages: list[dict]) -> bool:
    return any(m.get("images") for m in messages)


class OllamaAdapter:
    """Habla la API de chat de Ollama (`POST {OLLAMA_URL}/api/chat`), nativo en el host. Cada llamada queda
    registrada en `assistant.LLMRequest` (métricas y conversación cifrada) con el usuario de la petición."""

    name = "ollama"

    def __init__(self, base_url: str | None = None, timeout: int | None = None):
        self.base_url = (base_url if base_url is not None else settings.OLLAMA_URL).rstrip("/")
        self.timeout = timeout or settings.LLM_TIMEOUT

    def chat(self, messages, *, schema=None, json_mode=False, temperature=None, max_tokens=None, model=None) -> str:
        from assistant.usage import default_model

        if not self.base_url:
            raise LLMUnavailable("OLLAMA_URL no está configurada")
        model = model or default_model("vision" if _has_images(messages) else "chat")
        body = {
            "model": model,
            "stream": False,
            "think": settings.LLM_THINK,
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
        data = self._post(body, model, "chat")
        return data.get("message", {}).get("content", "")

    def _post(self, body: dict, model: str, endpoint: str) -> dict:
        from assistant.usage import record

        started = time.monotonic()
        try:
            resp = requests.post(f"{self.base_url}/api/chat", json=body, timeout=self.timeout)
        except requests.RequestException as exc:
            LLM_REQUESTS.labels(self.name, model, "unreachable").inc()
            record(
                endpoint=endpoint,
                model=model,
                body=body,
                data=None,
                latency_s=time.monotonic() - started,
                error=f"Ollama no responde: {type(exc).__name__}",
            )
            raise LLMUnavailable(f"Ollama no responde en {self.base_url}: {exc}") from exc
        elapsed = time.monotonic() - started
        LLM_LATENCY.labels(model).observe(elapsed)
        if resp.status_code != 200:
            LLM_REQUESTS.labels(self.name, model, str(resp.status_code)).inc()
            detail = resp.text[:200]
            record(
                endpoint=endpoint,
                model=model,
                body=body,
                data=None,
                latency_s=elapsed,
                error=detail,
                http_status=resp.status_code,
            )
            if resp.status_code == 404:
                raise LLMUnavailable(f"El modelo {model} no está instalado en Ollama (ollama pull {model}).")
            raise LLMUnavailable(f"Ollama respondió {resp.status_code}: {detail}")
        data = resp.json()
        record(endpoint=endpoint, model=model, body=body, data=data, latency_s=elapsed, http_status=200)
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
        return data

    def chat_tools(self, messages, tools, *, temperature=None, max_tokens=None, model=None) -> dict:
        """Una vuelta de chat con herramientas (formato de Ollama). Devuelve {"content", "tool_calls"}: las llamadas
        que pide el modelo, [{"name", "arguments"}], vacías si ya ha respondido."""
        from assistant.usage import default_model

        if not self.base_url:
            raise LLMUnavailable("OLLAMA_URL no está configurada")
        model = model or default_model()
        body = {
            "model": model,
            "stream": False,
            "messages": messages,
            "tools": tools,
            "think": settings.LLM_THINK,
            "options": {"num_predict": max_tokens or settings.LLM_MAX_TOKENS, "num_ctx": settings.LLM_NUM_CTX},
        }
        if temperature is not None:
            body["options"]["temperature"] = temperature
        message = self._post(body, model, "chat_tools").get("message", {})
        calls = [
            {"name": c.get("function", {}).get("name", ""), "arguments": c.get("function", {}).get("arguments") or {}}
            for c in message.get("tool_calls") or []
        ]
        return {"content": message.get("content", ""), "tool_calls": calls}


class NullAdapter:
    """Sin modelo: quien lo use marca la función como no disponible en vez de inventarse nada."""

    name = "null"

    def chat(self, messages, **kwargs) -> str:
        raise LLMUnavailable("No hay modelo de lenguaje configurado (LLM_ADAPTER).")

    def chat_tools(self, messages, tools, **kwargs) -> dict:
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

    def chat_tools(self, messages, tools, **kwargs) -> dict:
        """Cada respuesta de `replies` es un dict {"content", "tool_calls"} (o un str: respuesta final)."""
        self.calls.append({"messages": [dict(m) for m in messages], "tools": tools, **kwargs})
        if not self.replies:
            raise LLMUnavailable("FakeAdapter sin respuestas")
        reply = self.replies.pop(0)
        return {"content": reply, "tool_calls": []} if isinstance(reply, str) else reply
