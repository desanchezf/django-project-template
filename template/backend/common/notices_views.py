"""API de los avisos generados por el LLM (common/notices.py): `/api/notices/`."""

from django.shortcuts import get_object_or_404
from django.urls import path
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from . import notices
from .models import Notice, NoticeSettings


class NoticeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notice
        fields = ["id", "title", "detail", "level", "link", "created_at"]


class NoticeSettingsSerializer(serializers.ModelSerializer):
    cadence_value = serializers.IntegerField(min_value=1, max_value=1000)

    class Meta:
        model = NoticeSettings
        fields = ["enabled", "cadence_value", "cadence_unit", "last_run_at", "next_run_at", "running", "last_error"]
        read_only_fields = ["last_run_at", "next_run_at", "running", "last_error"]

    def update(self, instance, validated_data):
        instance = super().update(instance, validated_data)
        # La siguiente vez cuenta desde la última generación (si eso ya pasó, en la próxima vuelta del beat)
        start = instance.last_run_at or timezone.now()
        delta = notices.cadence_delta(instance.cadence_value, instance.cadence_unit)
        instance.next_run_at = max(start + delta, timezone.now())
        instance.save(update_fields=["next_run_at"])
        return instance


def _state(owner_sub: str) -> dict:
    conf = notices.settings_for(owner_sub)
    active = Notice.objects.filter(owner_sub=owner_sub, dismissed_at__isnull=True)
    return {
        "notices": NoticeSerializer(active, many=True).data,
        "settings": NoticeSettingsSerializer(conf).data,
        "configured": bool(notices.CONFIG.tools),
    }


class NoticesView(APIView):
    def get(self, request):
        return Response(_state(request.user.sub))


class NoticeSettingsView(APIView):
    def patch(self, request):
        serializer = NoticeSettingsSerializer(notices.settings_for(request.user.sub), data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(_state(request.user.sub))


class RunNoticesView(APIView):
    """Genera ahora, en el worker; la pantalla consulta GET hasta que `running` vuelve a false."""

    def post(self, request):
        from .tasks import generate_notices

        conf = notices.settings_for(request.user.sub)
        if not conf.running:
            NoticeSettings.objects.filter(pk=conf.pk).update(running=True)
            generate_notices.delay(request.user.sub)
        return Response(_state(request.user.sub), status=status.HTTP_202_ACCEPTED)


class DismissNoticeView(APIView):
    def post(self, request, pk):
        notice = get_object_or_404(Notice, pk=pk, owner_sub=request.user.sub, dismissed_at__isnull=True)
        notice.dismissed_at = timezone.now()
        notice.save(update_fields=["dismissed_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)


urlpatterns = [
    path("", NoticesView.as_view(), name="notices"),
    path("settings/", NoticeSettingsView.as_view(), name="notices-settings"),
    path("run/", RunNoticesView.as_view(), name="notices-run"),
    path("<int:pk>/dismiss/", DismissNoticeView.as_view(), name="notices-dismiss"),
]
