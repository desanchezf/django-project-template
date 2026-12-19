from django.apps import AppConfig
from django.db.models.signals import post_migrate


class AssistantConfig(AppConfig):
    name = "assistant"
    verbose_name = "Asistente"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from .prompts import sync_default_prompts

        post_migrate.connect(sync_default_prompts, sender=self)
