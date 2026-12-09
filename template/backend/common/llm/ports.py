"""Puerto de LLM: lo único que el dominio de la app conoce de un modelo de lenguaje.

Un mensaje es {"role": "system"|"user"|"assistant", "content": str, "images": [bytes, ...]} (images opcional).
"""

from typing import Protocol, runtime_checkable


class LLMUnavailable(Exception):
    """No hay modelo configurado o no responde."""


class LLMBadResponse(ValueError):
    """El modelo respondió, pero no con lo que se le pidió (p. ej. JSON inválido)."""


@runtime_checkable
class LLMPort(Protocol):
    def chat(
        self,
        messages: list[dict],
        *,
        schema: dict | None = None,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
    ) -> str:
        """Texto de la respuesta. Lanza LLMUnavailable si el modelo no está disponible."""
        ...

    def chat_tools(
        self,
        messages: list[dict],
        tools: list[dict],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
    ) -> dict:
        """Una vuelta con herramientas: {"content": str, "tool_calls": [{"name": str, "arguments": dict}]}.
        Los mensajes siguen el formato de Ollama (rol "tool" con "tool_name" para los resultados)."""
        ...
