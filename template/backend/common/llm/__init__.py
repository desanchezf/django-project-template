"""LLM de la app: puerto (`ports.LLMPort`), adaptadores (`adapters`) y utilidades (`ask_json`, `parse_json`)."""

import json
import re

from django.conf import settings
from django.utils.module_loading import import_string

from .ports import LLMBadResponse, LLMPort, LLMUnavailable

__all__ = ["LLMBadResponse", "LLMPort", "LLMUnavailable", "ask_json", "get_llm", "parse_json", "set_llm"]

JSON_RE = re.compile(r"\{.*\}|\[.*\]", re.S)
_override: LLMPort | None = None


def get_llm() -> LLMPort:
    """El adaptador configurado (LLM_ADAPTER); en tests, el fijado con `set_llm`."""
    if _override is not None:
        return _override
    return import_string(settings.LLM_ADAPTER)()


def set_llm(llm: LLMPort | None) -> None:
    global _override
    _override = llm


def parse_json(text: str):
    """JSON de la respuesta, aunque venga entre ``` o con texto alrededor."""
    try:
        return json.loads(text)
    except TypeError, json.JSONDecodeError:
        pass
    match = JSON_RE.search(text or "")
    if not match:
        raise LLMBadResponse("El modelo no devolvió JSON.")
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise LLMBadResponse(f"JSON inválido del modelo: {exc}") from exc


def ask_json(
    messages: list[dict],
    schema: dict | None = None,
    *,
    llm: LLMPort | None = None,
    temperature: float | None = 0.2,
    max_tokens: int | None = None,
    model: str | None = None,
):
    """Pregunta al modelo y devuelve el JSON ya parseado. Lanza LLMUnavailable o LLMBadResponse."""
    llm = llm or get_llm()
    text = llm.chat(
        messages, schema=schema, json_mode=schema is None, temperature=temperature, max_tokens=max_tokens, model=model
    )
    return parse_json(text)
