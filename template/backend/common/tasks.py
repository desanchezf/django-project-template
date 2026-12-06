from celery import shared_task

from common import backup


# Sin límite de tiempo: la copia de una base de datos grande tarda minutos (pg_dump, cifrado y subida).
@shared_task(name="common.tasks.backup_to_data_backup", time_limit=None, soft_time_limit=None)
def backup_to_data_backup() -> dict:
    return backup.run()
