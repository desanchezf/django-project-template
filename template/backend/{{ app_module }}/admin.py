from django.contrib import admin

from .models import Profile


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("__str__", "email", "sub", "last_seen_at")
    search_fields = ("sub", "email", "name", "username")
    readonly_fields = ("sub", "created_at", "last_seen_at")
