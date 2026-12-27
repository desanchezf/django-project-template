from celery import shared_task

from common import backup


# Sin límite de tiempo: la copia de una base de datos grande tarda minutos (pg_dump, cifrado y subida).
@shared_task(name="common.tasks.backup_to_data_backup", time_limit=None, soft_time_limit=None)
def backup_to_data_backup() -> dict:
    return backup.run()


@shared_task(name="common.tasks.notices_tick", ignore_result=True)
def notices_tick() -> None:
    """Cada minuto: encola la generación de avisos de los usuarios a los que les toca (common/notices.py)."""
    from common import notices

    for owner_sub in notices.due_owners():
        generate_notices.delay(owner_sub)


@shared_task(name="common.tasks.generate_notices", ignore_result=True)
def generate_notices(owner_sub: str) -> None:
    from common import notices
    from common.llm import LLMBadResponse, LLMUnavailable

    try:
        notices.generate(owner_sub)
    except LLMUnavailable, LLMBadResponse:
        pass  # queda en last_error y se reintenta en la siguiente vuelta
