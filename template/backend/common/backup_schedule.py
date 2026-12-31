"""Tareas periódicas comunes: la copia de seguridad (DATA_BACKUP_CRON), la vuelta de los avisos (cada minuto) y la
retención de los registros (cada noche).
Aparte de common/backup.py porque la importa settings.py: aquí no se importa nada de Django."""

import os


def beat_schedule() -> dict:
    """Entradas de CELERY_BEAT_SCHEDULE: los avisos y la retención siempre; la copia si DATA_BACKUP_CRON está
    definida («minuto hora día mes día_semana»)."""
    # Cada minuto mira a qué usuarios les toca generar avisos (cada uno tiene su cadencia: common/notices.py)
    from celery.schedules import crontab

    schedule = {
        "notices-tick": {"task": "common.tasks.notices_tick", "schedule": 60.0},
        # Retención de los registros (common/retention.py), cada noche después de la copia de las 4:00
        "retention": {"task": "common.tasks.apply_retention", "schedule": crontab(minute=40, hour=4)},
    }
    cron = os.environ.get("DATA_BACKUP_CRON", "").split()
    if not cron:
        return schedule
    if len(cron) != 5:
        raise ValueError("DATA_BACKUP_CRON debe tener 5 campos: minuto hora día mes día_semana")

    minute, hour, day, month, weekday = cron
    backup = crontab(minute=minute, hour=hour, day_of_month=day, month_of_year=month, day_of_week=weekday)
    return {**schedule, "data-backup": {"task": "common.tasks.backup_to_data_backup", "schedule": backup}}
