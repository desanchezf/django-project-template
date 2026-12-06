"""Programación de la copia de seguridad (DATA_BACKUP_CRON). Aparte de common/backup.py porque la importa
settings.py: aquí no se importa nada de Django."""

import os


def beat_schedule() -> dict:
    """Entrada de CELERY_BEAT_SCHEDULE si DATA_BACKUP_CRON está definida («minuto hora día mes día_semana»)."""
    cron = os.environ.get("DATA_BACKUP_CRON", "").split()
    if not cron:
        return {}
    if len(cron) != 5:
        raise ValueError("DATA_BACKUP_CRON debe tener 5 campos: minuto hora día mes día_semana")
    from celery.schedules import crontab

    minute, hour, day, month, weekday = cron
    schedule = crontab(minute=minute, hour=hour, day_of_month=day, month_of_year=month, day_of_week=weekday)
    return {"data-backup": {"task": "common.tasks.backup_to_data_backup", "schedule": schedule}}
