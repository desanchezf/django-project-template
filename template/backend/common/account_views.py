"""«Mi cuenta»: la actividad del usuario (auditoría) y la exportación de sus datos.

GET /api/me/activity/          sus eventos de auditoría, los más recientes primero (?before=<fecha>)
                               un administrador puede pedir los de todos con ?all=1
GET /api/me/export/            descarga sus datos en JSON (common/user_data.py); queda en la auditoría
GET /api/me/data/              cuántas filas suyas hay por modelo y los plazos de retención
"""

from django.conf import settings
from django.http import StreamingHttpResponse
from django.urls import path
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from . import audit, retention, user_data
from .models import AuditEvent

PAGE = 50


def _event(e: AuditEvent, *, everyone: bool) -> dict:
    row = {
        "id": e.pk,
        "created_at": e.created_at,
        "action": e.action,
        "action_label": e.get_action_display(),
        "channel": e.channel,
        "method": e.method,
        "path": e.path,
        "resource": e.resource,
        "object_id": e.object_id,
        "status": e.status,
        "ip": e.ip,
        "user_agent": e.user_agent,
    }
    if everyone:
        row |= {"actor_sub": e.actor_sub, "actor_name": e.actor_name}
    return row


class ActivityView(APIView):
    def get(self, request):
        everyone = request.query_params.get("all") == "1"
        if everyone and not request.user.is_admin:
            raise PermissionDenied("Solo un administrador ve la actividad de todos.")
        events = AuditEvent.objects.all() if everyone else AuditEvent.objects.filter(actor_sub=request.user.sub)
        if action := request.query_params.get("action"):
            events = events.filter(action=action)
        before = parse_datetime(request.query_params.get("before", "")) if request.query_params.get("before") else None
        if before:
            events = events.filter(created_at__lt=before)
        page = list(events.order_by("-created_at", "-pk")[: PAGE + 1])
        more = len(page) > PAGE
        page = page[:PAGE]
        return Response(
            {
                "items": [_event(e, everyone=everyone) for e in page],
                "next_before": page[-1].created_at if more else None,
                "actions": [{"value": v, "label": label} for v, label in AuditEvent.Action.choices],
                "is_admin": request.user.is_admin,
            }
        )


class DataSummaryView(APIView):
    def get(self, request):
        return Response(
            {
                "counts": user_data.counts(request.user.sub),
                "retention_days": {name: retention.days(name) for name in retention.DEFAULTS},
            }
        )


class ExportView(APIView):
    def get(self, request):
        audit.record(request, action=AuditEvent.Action.EXPORT, status=200, resource="common.export")
        name = f"{settings.APP_NAME}-mis-datos-{timezone.localdate():%Y-%m-%d}.json"
        response = StreamingHttpResponse(user_data.export_chunks(request.user.sub), content_type="application/json")
        response["Content-Disposition"] = f'attachment; filename="{name}"'
        response["Cache-Control"] = "no-store"
        return response


urlpatterns = [
    path("activity/", ActivityView.as_view()),
    path("data/", DataSummaryView.as_view()),
    path("export/", ExportView.as_view()),
]
