"""Cifrado de la conversación guardada en `LLMRequest` (Fernet: AES-128-CBC + HMAC-SHA256).

La clave sale de ASSISTANT_LOG_SECRET_KEY. Sin ella no se guarda la conversación, solo las métricas. Guárdala junto
al .env: sin ella, lo registrado no se puede leer.
"""

import base64
import hashlib
import json

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _fernet() -> Fernet | None:
    secret = settings.ASSISTANT_LOG_SECRET_KEY
    if not secret:
        return None
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


def enabled() -> bool:
    return bool(settings.ASSISTANT_LOG_SECRET_KEY)


def encrypt(data) -> bytes | None:
    f = _fernet()
    if f is None:
        return None
    return f.encrypt(json.dumps(data, ensure_ascii=False, default=str).encode())


def decrypt(blob) -> object:
    """El JSON guardado. Lanza ValueError si no hay clave o no es la que lo cifró."""
    f = _fernet()
    if f is None:
        raise ValueError("ASSISTANT_LOG_SECRET_KEY no está configurada")
    try:
        return json.loads(f.decrypt(bytes(blob)))
    except InvalidToken as exc:
        raise ValueError("no se puede descifrar: la clave no es la que lo cifró") from exc
