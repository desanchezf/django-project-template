"""API de los parámetros de la app (common/app_settings.py): `/api/settings/`.

GET   /api/settings/   parámetros por grupo con su valor, el de settings y si se han cambiado; y si puedes cambiarlos
PATCH /api/settings/   {clave: valor} los cambia; {clave: null} vuelve al de settings (solo administradores)
"""

from django.urls import path
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from . import app_settings


def _can_edit(user) -> bool:
    return bool(getattr(user, "is_admin", False) or getattr(user, "is_superuser", False))


class AppSettingsView(APIView):
    def get(self, request):
        return Response({"can_edit": _can_edit(request.user), "groups": app_settings.describe()})

    def patch(self, request):
        if not _can_edit(request.user):
            raise PermissionDenied("Solo un administrador puede cambiar los parámetros de la app.")
        if not isinstance(request.data, dict) or not request.data:
            raise ValidationError("Manda {parámetro: valor}.")
        by = getattr(request.user, "username", "") or getattr(request.user, "sub", "")
        try:
            app_settings.update(dict(request.data), by=str(by))
        except app_settings.InvalidSettings as exc:
            raise ValidationError(exc.errors) from None
        return self.get(request)


urlpatterns = [path("", AppSettingsView.as_view(), name="app-settings")]
