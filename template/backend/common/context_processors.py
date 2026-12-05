from django.conf import settings


def theme(request):
    return {
        "hub_theme_palette": settings.HUB_THEME_PALETTE,
        "hub_theme_mode": settings.HUB_THEME_MODE,
        "admin_oidc_enabled": settings.ADMIN_OIDC_ENABLED,
    }
