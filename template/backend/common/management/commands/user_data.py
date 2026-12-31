"""Datos de un usuario (common/user_data.py).

python manage.py user_data count  --sub <sub>
python manage.py user_data export --sub <sub> [-o fichero.json]
python manage.py user_data delete --sub <sub> --yes       (borra todo lo suyo: haz antes una copia)
"""

from django.core.management.base import BaseCommand, CommandError

from common import user_data


class Command(BaseCommand):
    help = "Cuenta, exporta o borra los datos de un usuario en esta app."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["count", "export", "delete"])
        parser.add_argument("--sub", required=True, help="el `sub` del usuario")
        parser.add_argument("-o", "--output", help="export: fichero de salida (por defecto, la salida estándar)")
        parser.add_argument("--yes", action="store_true", help="delete: confirmar el borrado")

    def handle(self, *args, action, sub, output=None, yes=False, **options):
        if action == "count":
            for label, n in user_data.counts(sub).items():
                self.stdout.write(f"{label}: {n}")
            return
        if action == "export":
            if output:
                with open(output, "w", encoding="utf-8") as fh:
                    for chunk in user_data.export_chunks(sub):
                        fh.write(chunk)
                self.stderr.write(f"Exportado en {output}")
            else:
                for chunk in user_data.export_chunks(sub):
                    self.stdout.write(chunk, ending="")
                self.stdout.write("")
            return
        if not yes:
            raise CommandError("Borrar es irreversible: añade --yes (y haz antes una copia de seguridad).")
        deleted = user_data.delete(sub)
        for label, n in deleted.items():
            self.stdout.write(f"{label}: {n} borradas")
        self.stdout.write(self.style.SUCCESS(f"Datos de {sub} borrados ({sum(deleted.values())} filas)."))
