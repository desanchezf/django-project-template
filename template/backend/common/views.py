import logging

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from .auth import profile_model
from .health import run_checks

logger = logging.getLogger(__name__)


@never_cache
@require_GET
def health(request):
    """200 si todas las dependencias responden; 503 si alguna falla (las no configuradas cuentan como `skipped`)."""
    healthy, checks = run_checks()
    if not healthy:
        logger.warning("health: dependencia caída", extra={"checks": checks})
    return JsonResponse(
        {"status": "ok" if healthy else "error", "app": settings.APP_NAME, "checks": checks},
        status=200 if healthy else 503,
    )


@never_cache
@require_GET
def live(request):
    """Liveness para el HEALTHCHECK de Docker: el proceso responde (sin mirar dependencias)."""
    return JsonResponse({"status": "ok"})


class ProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = profile_model()
        exclude = ["id"]
        read_only_fields = ["sub", "email", "name", "username", "created_at", "updated_at", "last_seen_at"]


class MeView(APIView):
    """El usuario de la petición y su perfil local (se crea la primera vez)."""

    def get(self, request):
        return Response(
            {
                "sub": request.user.sub,
                "is_admin": request.user.is_admin,
                "is_staff": request.user.is_staff,
                "claims": {k: request.user.claims.get(k) for k in ("preferred_username", "name", "email", "groups")},
                "profile": ProfileSerializer(request.user.profile).data,
            }
        )

    def patch(self, request):
        serializer = ProfileSerializer(request.user.profile, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


def backup_view(request):
    """Admin: estado de la última copia de seguridad y botón para lanzar una (tarea de Celery)."""
    import os

    from django.contrib import admin as django_admin
    from django.contrib import messages
    from django.shortcuts import redirect, render

    from common import backup

    cfg = backup.config()
    if request.method == "POST":
        from common.tasks import backup_to_data_backup

        backup_to_data_backup.delay()
        messages.info(request, "Copia en marcha: tarda unos minutos. Recarga esta página para ver el resultado.")
        return redirect(request.path)
    context = {
        **django_admin.site.each_context(request),
        "repo": cfg["repo"] if cfg["token"] else "",
        "dir": cfg["dir"],
        "keep": cfg["keep"],
        "folder": cfg["folder"],
        "configured": bool(cfg["dir"] or (cfg["repo"] and cfg["token"])),
        "cron": os.environ.get("DATA_BACKUP_CRON", ""),
        "last": backup.last_status(),
    }
    return render(request, "admin/common/backup.html", context)
