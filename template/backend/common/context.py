"""Contexto de la petición (o de la tarea) en curso: id de petición, `sub` y token del usuario.

Lo fija `RequestContextMiddleware` en cada petición HTTP; en tareas en segundo plano se fija con `acting_as`,
para que los logs y el registro de llamadas al modelo (app `assistant`) lleven el `sub` del usuario.
"""

import contextvars
import uuid
from contextlib import contextmanager

request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
user_sub: contextvars.ContextVar[str | None] = contextvars.ContextVar("user_sub", default=None)
user_token: contextvars.ContextVar[str | None] = contextvars.ContextVar("user_token", default=None)


def new_request_id() -> str:
    return uuid.uuid4().hex


@contextmanager
def acting_as(sub: str | None, token: str | None = None, rid: str | None = None):
    """Ejecuta un bloque en nombre de un usuario (p. ej. dentro de una tarea de Celery)."""
    tokens = (
        request_id.set(rid or request_id.get() or new_request_id()),
        user_sub.set(sub),
        user_token.set(token),
    )
    try:
        yield
    finally:
        user_token.reset(tokens[2])
        user_sub.reset(tokens[1])
        request_id.reset(tokens[0])
