"""Crea (o actualiza) un usuario local de Django para el login local (AUTH_MODE=local) y el admin.

    manage.py ensure_user dsanchez --password '...' --sub <sub del hub>
    manage.py ensure_user admin --password '...' --superuser
    manage.py ensure_user dsanchez --password '...' --staff   (gestiona el contenido de la app sin ser superusuario)

La contraseña también puede llegar por la variable de entorno ENSURE_USER_PASSWORD (así no queda en el historial ni
en la lista de procesos). `--sub` enlaza el usuario con el perfil local de ese `sub` (HUB_PROFILE_MODEL), que es lo
que hace que vea sus datos; sin él, se usa el perfil que ya tenga su nombre de usuario o uno nuevo.
"""

import os

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction


class Command(BaseCommand):
    help = "Usuario local (login local y admin) con su contraseña y, opcionalmente, el sub de su perfil"

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--password", default=None, help="por defecto, ENSURE_USER_PASSWORD")
        parser.add_argument("--superuser", action="store_true", help="superusuario (admin de Django y de la app)")
        parser.add_argument("--staff", action="store_true", help="staff: entra al admin y gestiona el contenido")
        parser.add_argument("--sub", default="", help="sub del perfil local con el que se enlaza")
        parser.add_argument("--email", default="")
        parser.add_argument("--name", default="", help="nombre que se muestra")

    @transaction.atomic
    def handle(self, *args, username, password, superuser, staff, sub, email, name, **options):
        password = password or os.environ.get("ENSURE_USER_PASSWORD", "")
        if not password:
            raise CommandError("Falta la contraseña (--password o ENSURE_USER_PASSWORD)")
        User = get_user_model()
        user, created = User.objects.get_or_create(username=username)
        user.is_active = True
        user.is_superuser = superuser
        user.is_staff = superuser or staff
        if email:
            user.email = email
        if name:
            user.first_name = name
        user.set_password(password)
        user.save()

        if sub:
            Profile = apps.get_model(settings.HUB_PROFILE_MODEL)
            Profile.objects.filter(username=username).exclude(sub=sub).update(username="")
            profile, _ = Profile.objects.get_or_create(sub=sub, defaults={"username": username})
            if profile.username != username:
                profile.username = username
                profile.save(update_fields=["username"])
        kind = "superusuario" if superuser else "usuario"
        linked = f" (sub {sub})" if sub else ""
        self.stdout.write(f"{kind} {username} {'creado' if created else 'actualizado'}{linked}")
