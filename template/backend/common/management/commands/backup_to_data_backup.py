"""python manage.py backup_to_data_backup [--no-upload --output /tmp/copias]

Hace la copia de seguridad de la app (base de datos y ficheros), cifrada y troceada, y la deja en DATA_BACKUP_DIR (y la
sube al repo data-backup si DATA_BACKUP_REPO y DATA_BACKUP_TOKEN están; ver common/backup.py). Con --no-upload no se
sube; con --output se deja también en esa carpeta, con la misma estructura.
"""

from django.core.management.base import BaseCommand, CommandError

from common import backup


class Command(BaseCommand):
    help = "Copia de seguridad de la app en data-backup (cifrada con age y en partes de 20 MB)."

    def add_arguments(self, parser):
        parser.add_argument("--no-upload", action="store_true", help="no subirla a GitHub")
        parser.add_argument("--output", help="carpeta donde dejar también la copia (<carpeta>/<app>/<fecha>/)")

    def handle(self, *args, **opts):
        status = backup.run(upload_to_github=False if opts["no_upload"] else None, output=opts["output"])
        if not status["ok"]:
            raise CommandError(status["error"])
        for name, info in status["files"].items():
            self.stdout.write(f"  {name}: {info['bytes']} bytes en {info['parts']} partes")
        where = " y ".join(x for x in (status.get("path"), status.get("url"), status.get("output")) if x)
        self.stdout.write(self.style.SUCCESS(f"Copia {status['folder']} en {status['seconds']} s: {where}"))
