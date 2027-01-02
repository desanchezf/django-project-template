from celery import shared_task

from common import backup


def _size(status: dict) -> str:
    total = sum(f.get("bytes", 0) for f in (status.get("files") or {}).values())
    return f"{total / 1024 / 1024:.1f} MB" if total else "—"


# Sin límite de tiempo: la copia de una base de datos grande tarda minutos (pg_dump, cifrado y subida).
@shared_task(name="common.tasks.backup_to_data_backup", time_limit=None, soft_time_limit=None)
def backup_to_data_backup() -> dict:
    from common import notifications

    status = backup.run()
    if status.get("ok"):
        where = ", ".join(x for x in (status.get("path"), status.get("url")) if x) or "—"
        notifications.notify(
            "Copia de seguridad",
            f"Copia de seguridad hecha ({_size(status)})",
            f"Carpeta {status.get('folder')}, en {status.get('seconds')} s.\nDestino: {where}",
            level="success",
            data=status,
        )
    else:
        notifications.notify(
            "Copia de seguridad",
            "Falló la copia de seguridad",
            status.get("error") or "Error desconocido",
            level="error",
            data=status,
        )
    return status


@shared_task(name="common.tasks.notices_tick", ignore_result=True)
def notices_tick() -> None:
    """Cada minuto: encola la generación de avisos de los usuarios a los que les toca (common/notices.py)."""
    from common import notices

    for owner_sub in notices.due_owners():
        generate_notices.delay(owner_sub)


@shared_task(name="common.tasks.generate_notices", ignore_result=True)
def generate_notices(owner_sub: str) -> None:
    from common import notices, notifications
    from common.llm import LLMBadResponse, LLMUnavailable

    failing = bool(notices.settings_for(owner_sub).last_error)
    try:
        created = notices.generate(owner_sub)
    except (LLMUnavailable, LLMBadResponse) as exc:
        # queda en last_error y se reintenta en la siguiente vuelta; se notifica solo el primer fallo seguido
        if not failing:
            notifications.notify(
                "Avisos con IA", "No se pudieron generar los avisos", str(exc), level="error", owner_sub=owner_sub
            )
        return
    # Los avisos se regeneran en cada vuelta: solo se notifican los que no estaban ya (los demás siguen en «Avisos»)
    new = [n for n in created if getattr(n, "is_new", True)]
    if not new:
        return
    lines = "\n".join(f"• {n.title}" + (f": {n.detail}" if n.detail else "") for n in new)
    notifications.notify(
        "Avisos con IA",
        f"Avisos nuevos: {len(new)}",
        lines,
        level="info",
        data={"avisos": [n.title for n in new]},
        link="avisos",
        owner_sub=owner_sub,
    )


# Reintentos con espera: un servidor de push caído un rato no pierde la notificación.
@shared_task(
    name="common.tasks.send_push",
    ignore_result=True,
    autoretry_for=(ConnectionError,),
    retry_backoff=True,
    max_retries=3,
)
def send_push(owner_sub: str, data: dict, urgency: str = "normal") -> None:
    from common import push

    push.deliver(owner_sub, data, urgency)


@shared_task(name="common.tasks.apply_retention", ignore_result=True)
def apply_retention() -> dict:
    """Cada noche: borra los registros (auditoría, notificaciones, uso del LLM...) pasado su plazo
    (common/retention.py)."""
    from common import retention

    return retention.apply()
