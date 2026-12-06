"""Crea (o actualiza) el superusuario local del admin con ADMIN_USERNAME / ADMIN_PASSWORD, si están definidas."""

import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Superusuario local del admin desde ADMIN_USERNAME y ADMIN_PASSWORD"

    def handle(self, *args, **options):
        username, password = os.environ.get("ADMIN_USERNAME"), os.environ.get("ADMIN_PASSWORD")
        if not username or not password:
            self.stdout.write("ADMIN_USERNAME/ADMIN_PASSWORD sin definir: no se crea superusuario local")
            return
        User = get_user_model()
        user, created = User.objects.get_or_create(
            username=username, defaults={"email": os.environ.get("ADMIN_EMAIL", "")}
        )
        user.is_staff = user.is_superuser = True
        user.set_password(password)
        user.save()
        self.stdout.write(f"Superusuario {username} {'creado' if created else 'actualizado'}")
