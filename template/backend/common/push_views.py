"""API de las notificaciones push (common/push.py): `/api/push/`.

GET    /api/push/                 clave pública, ajustes y dispositivos del usuario
PUT    /api/push/settings/        ajustes (qué se envía, contenido visible, horas de silencio)
POST   /api/push/subscriptions/   da de alta este navegador ({endpoint, keys: {p256dh, auth}})
DELETE /api/push/subscriptions/   lo da de baja ({endpoint}) o, con ?id=<n>, cualquiera de los suyos
POST   /api/push/test/            manda un push de prueba a todos sus dispositivos
"""

from django.urls import path
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from . import push
from .models import PushSettings, PushSubscription


class SettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = PushSettings
        fields = ["mode", "preview", "quiet_start", "quiet_end"]


class SubscriptionSerializer(serializers.Serializer):
    endpoint = serializers.URLField(max_length=1000)
    keys = serializers.DictField(child=serializers.CharField(max_length=200))

    def validate_endpoint(self, value):
        if not value.startswith("https://"):
            raise serializers.ValidationError("El endpoint tiene que ser https.")
        return value

    def validate_keys(self, value):
        if not value.get("p256dh") or not value.get("auth"):
            raise serializers.ValidationError("Faltan las claves p256dh y auth.")
        return value


def _device(request) -> str:
    agent = request.headers.get("User-Agent", "")
    for name, label in (
        ("iPhone", "iPhone"),
        ("iPad", "iPad"),
        ("Android", "Android"),
        ("Macintosh", "Mac"),
        ("Windows", "Windows"),
        ("Linux", "Linux"),
    ):
        if name in agent:
            browser = "Firefox" if "Firefox" in agent else "Chrome" if "Chrome" in agent else "Safari"
            return f"{label} · {browser}"
    return agent[:200]


def _state(sub: str) -> dict:
    prefs = push.settings_for(sub)
    return {
        "enabled": push.enabled(),
        "public_key": push.public_key() if push.enabled() else "",
        "settings": SettingsSerializer(prefs).data,
        "modes": [{"value": v, "label": label} for v, label in PushSettings.Mode.choices],
        "devices": [
            {
                "id": s.pk,
                "device": s.device,
                "endpoint": s.endpoint,
                "created_at": s.created_at,
                "last_success_at": s.last_success_at,
            }
            for s in PushSubscription.objects.filter(owner_sub=sub)
        ],
    }


class PushStateView(APIView):
    def get(self, request):
        return Response(_state(request.user.sub))


class PushSettingsView(APIView):
    def put(self, request):
        prefs = push.settings_for(request.user.sub)
        serializer = SettingsSerializer(prefs, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save(owner_sub=request.user.sub)
        return Response(_state(request.user.sub))


class PushSubscriptionsView(APIView):
    def post(self, request):
        if not push.enabled():
            return Response(
                {"detail": "El push no está configurado (WEB_PUSH_VAPID_SECRET_KEY)."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        serializer = SubscriptionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        # El mismo navegador puede pasar a otro usuario (cierra sesión y entra otro): el endpoint es del último.
        PushSubscription.objects.update_or_create(
            endpoint=data["endpoint"],
            defaults={
                "owner_sub": request.user.sub,
                "p256dh": data["keys"]["p256dh"],
                "auth": data["keys"]["auth"],
                "device": _device(request),
                "failures": 0,
            },
        )
        return Response(_state(request.user.sub), status=status.HTTP_201_CREATED)

    def delete(self, request):
        mine = PushSubscription.objects.filter(owner_sub=request.user.sub)
        if request.query_params.get("id"):
            mine = mine.filter(pk=request.query_params["id"])
        else:
            endpoint = (request.data or {}).get("endpoint") if isinstance(request.data, dict) else None
            if not endpoint:
                return Response({"detail": "Falta el endpoint."}, status=status.HTTP_400_BAD_REQUEST)
            mine = mine.filter(endpoint=endpoint)
        mine.delete()
        return Response(_state(request.user.sub))


class PushTestView(APIView):
    def post(self, request):
        if not push.enabled():
            return Response(
                {"detail": "El push no está configurado (WEB_PUSH_VAPID_SECRET_KEY)."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        from django.conf import settings

        result = push.deliver(
            request.user.sub,
            {
                "title": settings.APP_TITLE,
                "body": "Notificación de prueba: el push funciona en este dispositivo.",
                "url": push.url_for("cuenta"),
                "tag": "push-test",
            },
        )
        return Response(result)


urlpatterns = [
    path("", PushStateView.as_view()),
    path("settings/", PushSettingsView.as_view()),
    path("subscriptions/", PushSubscriptionsView.as_view()),
    path("test/", PushTestView.as_view()),
]
