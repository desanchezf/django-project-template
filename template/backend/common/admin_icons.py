"""Iconos del admin (Jazzmin, Font Awesome 6 Free) de lo común a todas las apps: usuarios, tareas periódicas,
la plataforma (`common`) y el asistente. Cada app añade los suyos en JAZZMIN_SETTINGS["icons"] de su settings.py.

tests/test_admin_icons.py comprueba que toda sección y todo modelo del admin tiene icono y que el icono existe.
Sin dependencias de Django: lo importa settings.py.
"""

ADMIN_ICONS = {
    "auth": "fas fa-users-cog",
    "auth.User": "fas fa-user-shield",
    "auth.Group": "fas fa-users",
    "django_celery_beat": "fas fa-clock",
    "django_celery_beat.PeriodicTask": "fas fa-redo",
    "django_celery_beat.CrontabSchedule": "fas fa-calendar-alt",
    "django_celery_beat.IntervalSchedule": "fas fa-hourglass-half",
    "django_celery_beat.ClockedSchedule": "fas fa-stopwatch",
    "django_celery_beat.SolarSchedule": "fas fa-sun",
    "common": "fas fa-server",
    "common.Notice": "fas fa-lightbulb",
    "common.NoticeSettings": "fas fa-sliders",
    "common.TaskNotification": "fas fa-bell",
    "common.PushSubscription": "fas fa-mobile-screen",
    "common.PushSettings": "fas fa-bell-concierge",
    "common.AuditEvent": "fas fa-clipboard-list",
    "common.AppSetting": "fas fa-gear",
    "assistant": "fas fa-robot",
    "assistant.Conversation": "fas fa-comments",
    "assistant.LLMModel": "fas fa-microchip",
    "assistant.LLMRequest": "fas fa-chart-line",
    "assistant.Prompt": "fas fa-terminal",
}
