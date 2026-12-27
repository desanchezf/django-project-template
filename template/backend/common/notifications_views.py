"""API de las notificaciones de las tareas periódicas (common/notifications.py): `/api/notifications/`."""

from django.urls import path
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from . import notifications


class NotificationListView(APIView):
    def get(self, request):
        params = request.query_params
        before = parse_datetime(params.get("before", "")) if params.get("before") else None
        return Response(
            notifications.listing(
                request.user.sub, before=before, unread=params.get("unread") == "1", query=params.get("q", "").strip()
            )
        )


class NotificationDetailView(APIView):
    def get(self, request, uid):
        found = notifications.detail(request.user.sub, uid)
        if found is None:
            return Response({"detail": "No existe esa notificación."}, status=status.HTTP_404_NOT_FOUND)
        return Response(found)


class NotificationReadView(APIView):
    def post(self, request, uid):
        if not notifications.mark_read(request.user.sub, uid):
            return Response({"detail": "No existe esa notificación."}, status=status.HTTP_404_NOT_FOUND)
        return Response(notifications.detail(request.user.sub, uid))


class NotificationReadAllView(APIView):
    def post(self, request):
        return Response({"marked": notifications.mark_all_read(request.user.sub)})


urlpatterns = [
    path("", NotificationListView.as_view()),
    path("read-all/", NotificationReadAllView.as_view()),
    path("<str:uid>/", NotificationDetailView.as_view()),
    path("<str:uid>/read/", NotificationReadView.as_view()),
]
