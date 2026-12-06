"""python manage.py backup_to_data_backup [--no-upload --output /tmp/copias]

Hace la copia de seguridad de la app (base de datos y ficheros), cifrada y troceada, y la sube al repo data-backup
(ver common/backup.py para la configuración). Con --no-upload la deja en --output, con la misma estructura del repo.
"""

from django.core.management.base import BaseCommand, CommandError

from common import backup


class Command(BaseCommand):
    help = "Copia de seguridad de la app al repo data-backup (cifrada con age y en partes de 45 MB)."

    def add_arguments(self, parser):
        parser.add_argument("--no-upload", action="store_true", help="no subirla a GitHub")
        parser.add_argument("--output", help="carpeta donde dejar también la copia (<carpeta>/<app>/<fecha>/)")

    def handle(self, *args, **opts):
        if opts["no_upload"] and not opts["output"]:
            raise CommandError("Con --no-upload hace falta --output")
        status = backup.run(upload_to_github=not opts["no_upload"], output=opts["output"])
        if not status["ok"]:
            raise CommandError(status["error"])
        for name, info in status["files"].items():
            self.stdout.write(f"  {name}: {info['bytes']} bytes en {info['parts']} partes")
        where = status.get("url") or status.get("output")
        self.stdout.write(self.style.SUCCESS(f"Copia {status['folder']} en {status['seconds']} s: {where}"))
