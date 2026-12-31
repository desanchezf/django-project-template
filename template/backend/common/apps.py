from django.apps import AppConfig


class CommonConfig(AppConfig):
    """Lo transversal de todas las apps del hub: identidad OIDC, salud, métricas, logs y el puerto de LLM."""

    name = "common"
    verbose_name = "Plataforma"

    def ready(self):
        from . import audit

        audit.register_metrics()
