"""Autenticación de la API con el token OIDC (JWT) que emite el IdP de platform (Authentik) o, con AUTH_MODE=local,
con el que emite la propia app tras el login con usuario y contraseña (common/local_auth.py).

El frontend hace el login (Authorization Code + PKCE) y manda `Authorization: Bearer <access_token>`. Aquí se
valida la firma con el JWKS del emisor, el emisor, la audiencia y la caducidad. El usuario de la petición es un
`HubUser` (no un usuario de Django) identificado por el `sub`; su perfil local se crea la primera vez.
"""

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from functools import cached_property

import jwt
from django.apps import apps
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from rest_framework import authentication, exceptions

from . import context

logger = logging.getLogger(__name__)

_jwks_client: jwt.PyJWKClient | None = None
LAST_SEEN_EVERY = timedelta(minutes=10)


@dataclass
class HubUser:
    """Usuario autenticado por OIDC. Se comporta lo justo como un usuario de Django para DRF."""

    sub: str
    claims: dict = field(default_factory=dict)
    is_authenticated: bool = True
    is_anonymous: bool = False
    is_active: bool = True

    @property
    def is_admin(self) -> bool:
        """Administrador del hub: está en el grupo OIDC_ADMIN_GROUP del IdP (el mismo que da acceso al admin)."""
        return settings.OIDC_ADMIN_GROUP in (self.claims.get("groups") or [])

    is_superuser = is_admin

    @property
    def is_staff(self) -> bool:
        """Staff: gestiona el contenido de la app (grupo OIDC_STAFF_GROUP) sin ser administrador; el admin también."""
        staff_group = getattr(settings, "OIDC_STAFF_GROUP", "hub-staff")
        return self.is_admin or staff_group in (self.claims.get("groups") or [])

    @property
    def pk(self) -> str:
        return self.sub

    id = pk

    @property
    def username(self) -> str:
        return self.claims.get("preferred_username") or self.sub

    @property
    def email(self) -> str:
        return self.claims.get("email", "")

    @cached_property
    def profile(self):
        return get_or_create_profile(self)

    def __str__(self):
        return self.username


def profile_model():
    return apps.get_model(settings.HUB_PROFILE_MODEL)


def get_or_create_profile(user: HubUser):
    Profile = profile_model()
    profile, created = Profile.objects.get_or_create(
        sub=user.sub,
        defaults={
            "email": user.email,
            "name": user.claims.get("name", ""),
            "username": user.username,
            "last_seen_at": timezone.now(),
        },
    )
    if created:
        logger.info("perfil creado", extra={"event": "profile_created"})
    elif cache.add(f"profile-seen:{user.sub}", 1, LAST_SEEN_EVERY.total_seconds()):
        # Como mucho una escritura cada LAST_SEEN_EVERY por usuario.
        changes = {"last_seen_at": timezone.now()}
        for attr, value in (("email", user.email), ("name", user.claims.get("name", "")), ("username", user.username)):
            if value and getattr(profile, attr) != value:
                changes[attr] = value
        Profile.objects.filter(pk=profile.pk).update(**changes)
    return profile


def _jwks() -> jwt.PyJWKClient:
    global _jwks_client
    if _jwks_client is None:
        _jwks_client = jwt.PyJWKClient(settings.OIDC_JWKS_URL, cache_keys=True, lifespan=3600, timeout=5)
    return _jwks_client


def decode_token(token: str) -> dict:
    """Claims del token si es válido; lanza jwt.InvalidTokenError si no."""
    if not settings.OIDC_ISSUER:
        raise jwt.InvalidTokenError("OIDC_ISSUER no está configurado")
    key = _jwks().get_signing_key_from_jwt(token).key
    claims = jwt.decode(
        token,
        key,
        algorithms=settings.OIDC_ALGORITHMS,
        audience=settings.OIDC_AUDIENCE or None,
        leeway=settings.OIDC_LEEWAY_SECONDS,
        options={"verify_aud": bool(settings.OIDC_AUDIENCE), "verify_iss": False, "require": ["exp", "sub"]},
    )
    # Authentik pone la barra final en `iss`; se compara sin ella.
    if str(claims.get("iss", "")).rstrip("/") != settings.OIDC_ISSUER:
        raise jwt.InvalidIssuerError("emisor no válido")
    return claims


class OIDCBearerAuthentication(authentication.BaseAuthentication):
    www_authenticate_realm = "api"

    def authenticate(self, request):
        auth = authentication.get_authorization_header(request).split()
        if not auth or auth[0].lower() != b"bearer":
            if settings.AUTH_DEV_SUB:
                user = HubUser(
                    sub=settings.AUTH_DEV_SUB,
                    claims={"preferred_username": "dev", "name": "Dev", "groups": [settings.OIDC_ADMIN_GROUP]},
                )
                context.user_sub.set(user.sub)
                return user, None
            return None
        if len(auth) != 2:
            raise exceptions.AuthenticationFailed("Cabecera Authorization mal formada")
        token = auth[1].decode()
        try:
            if settings.AUTH_MODE == "local":
                from .local_auth import decode_token as decode_local
                from .local_auth import refresh_groups

                claims = refresh_groups(decode_local(token))
            else:
                claims = decode_token(token)
        except jwt.PyJWKClientError as exc:
            logger.warning("no se pudo obtener el JWKS", extra={"error": str(exc)})
            raise exceptions.AuthenticationFailed("No se pudo validar el token") from exc
        except jwt.InvalidTokenError as exc:
            raise exceptions.AuthenticationFailed(f"Token no válido: {exc}") from exc
        user = HubUser(sub=claims["sub"], claims=claims)
        context.user_sub.set(user.sub)
        return user, token

    def authenticate_header(self, request):
        return f'Bearer realm="{self.www_authenticate_realm}"'
