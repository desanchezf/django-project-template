"""Asistente de la app: modelos de lenguaje, prompts y registro de uso (lo que antes hacía aduana, dentro de la app).

- `LLMModel`: catálogo de modelos de Ollama que puede usar la app, con el predeterminado de chat y de visión.
- `Prompt`: textos que se mandan al modelo (prompt de sistema, reglas, sugerencias), editables desde el admin.
- `LLMRequest`: cada llamada al modelo, con métricas en claro (tokens, latencia, estado) y la conversación cifrada.

Las llamadas pasan por `common.llm.adapters.OllamaAdapter`, que habla directamente con Ollama (nativo en el host) y
registra cada una con `assistant.usage.record`.
"""
