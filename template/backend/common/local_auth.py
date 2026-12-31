"""Login local (AUTH_MODE=local): usuario y contraseña de Django, sin IdP (modo standalone).

`POST /api/auth/login/` comprueba la contraseña y devuelve un token firmado con SECRET_KEY (HS256) con los mismos
claims que el de OIDC: `sub`, `preferred_username`, `name`, `email` y `groups`. La API lo valida en
`common.auth.OIDCBearerAuthentication`, así el resto de la app no distingue un modo del otro.

El `sub` del usuario es el de su perfil local (HUB_PROFILE_MODEL con el mismo `username`): así un usuario local ve
los datos que ya tenía con su cuenta del hub. `manage.py ensure_user <usuario> --sub <sub>` deja hecho ese enlace;
sin perfil, el sub es `local-<id>`. Los superusuarios de Django están en OIDC_ADMIN_GROUP (son administradores).
"""

from datetime import timedelta

import jwt
from django.apps import apps
from django.conf import settings
from django.contrib.auth import authenticate
from django.http import Http404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from . import audit

ISSUER = "local"
ALGORITHM = "HS256"


def enabled() -> bool:
    return settings.AUTH_MODE == "local"


def sub_for(user) -> str:
    Profile = apps.get_model(settings.HUB_PROFILE_MODEL)
    profile = Profile.objects.filter(username=user.get_username()).order_by("pk").first()
    return profile.sub if profile else f"local-{user.pk}"


def groups_for(user) -> list[str]:
    """Grupos del token: superusuario → administrador del hub; staff → gestiona el contenido de la app."""
    if user.is_superuser:
        return [settings.OIDC_ADMIN_GROUP]
    if user.is_staff:
        return [getattr(settings, "OIDC_STAFF_GROUP", "hub-staff")]
    return []


def issue_token(user) -> tuple[str, int]:
    """Token y su caducidad (epoch) para un usuario de Django ya autenticado."""
    now = timezone.now()
    exp = now + timedelta(hours=settings.AUTH_LOCAL_TOKEN_HOURS)
    claims = {
        "iss": ISSUER,
        "aud": settings.APP_NAME,
        "sub": sub_for(user),
        "preferred_username": user.get_username(),
        "name": user.get_full_name() or user.get_username(),
        "email": user.email or "",
        "groups": groups_for(user),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    return jwt.encode(claims, settings.SECRET_KEY, algorithm=ALGORITHM), claims["exp"]


def decode_token(token: str) -> dict:
    """Claims de un token local válido; lanza jwt.InvalidTokenError si no."""
    return jwt.decode(
        token,
        settings.SECRET_KEY,
        algorithms=[ALGORITHM],
        audience=settings.APP_NAME,
        issuer=ISSUER,
        options={"require": ["exp", "sub"]},
    )


def refresh_groups(claims: dict) -> dict:
    """Los grupos se leen del usuario de Django en cada petición: hacer staff o quitarlo vale al momento, sin
    esperar a que caduque el token. Un usuario desactivado o borrado deja de valer."""
    from django.contrib.auth import get_user_model

    user = get_user_model().objects.filter(username=claims.get("preferred_username", "")).first()
    if user is None or not user.is_active:
        raise jwt.InvalidTokenError("el usuario ya no existe o está desactivado")
    return {**claims, "groups": groups_for(user)}


class LoginThrottle(AnonRateThrottle):
    rate = "10/min"


class _Login(serializers.Serializer):
    username = serializers.CharField()
    password = serializers.CharField(trim_whitespace=False)


class LoginView(APIView):
    """Usuario y contraseña → token de la API. Solo con AUTH_MODE=local (si no, 404)."""

    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [LoginThrottle]

    def post(self, request):
        if not enabled():
            raise Http404
        data = _Login(data=request.data)
        data.is_valid(raise_exception=True)
        user = authenticate(request, **data.validated_data)
        username = data.validated_data["username"][:150]
        if user is None or not user.is_active:
            audit.record(request, action="login_failed", status=400, actor_name=username, channel="auth")
            return Response({"detail": "Usuario o contraseña incorrectos."}, status=400)
        token, exp = issue_token(user)
        audit.record(request, action="login", status=200, actor_sub=sub_for(user), actor_name=username, channel="auth")
        return Response({"access_token": token, "expires_at": exp})
