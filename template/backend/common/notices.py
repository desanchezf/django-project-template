"""Avisos generados por el LLM a partir de los datos del usuario, con la cadencia de cada usuario.

Cada app dice en su `mcp_tools.py` qué herramientas de lectura dan sus datos, su cadencia por defecto, en qué fijarse
y a qué pantallas puede enlazar un aviso:

    notices.configure(
        tools=["contexto", "vencimientos"],
        cadence=(1, "days"),
        focus="Recordatorios vencidos, ITV próxima, consumo anómalo…",
        links={"/car/itv": "ITV", "/car/recordatorios": "Recordatorios"},
    )

El beat llama cada minuto a `tick` (common.tasks.notices_tick), que encola la generación de los usuarios a los que les
toca. Cada generación sustituye los avisos vigentes por los nuevos; los descartados se le pasan al modelo para que no
los repita si nada ha cambiado.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from django.db import transaction
from django.utils import timezone

from . import push
from .models import Notice, NoticeSettings

logger = logging.getLogger(__name__)

MAX_NOTICES = 8
DATA_CHARS = 6000  # por herramienta
TOTAL_DATA_CHARS = 24_000
STALE_RUN = timedelta(minutes=30)  # una generación «en marcha» más vieja se da por caída
UNITS = {"minutes": "minutes", "hours": "hours", "days": "days", "weeks": "weeks"}


@dataclass
class Config:
    tools: list[str] = field(default_factory=list)
    cadence: tuple[int, str] = (1, "days")
    focus: str = ""
    links: dict[str, str] = field(default_factory=dict)


CONFIG = Config()


def configure(*, tools: list[str], cadence: tuple[int, str] = (1, "days"), focus: str = "", links=None) -> None:
    if cadence[1] not in UNITS or cadence[0] < 1:
        raise ValueError(f"Cadencia no válida: {cadence}")
    CONFIG.tools, CONFIG.cadence, CONFIG.focus, CONFIG.links = list(tools), cadence, focus, dict(links or {})


def cadence_delta(value: int, unit: str) -> timedelta:
    return timedelta(**{UNITS[unit]: max(1, value)})


def settings_for(owner_sub: str) -> NoticeSettings:
    value, unit = CONFIG.cadence
    obj, _ = NoticeSettings.objects.get_or_create(
        owner_sub=owner_sub,
        defaults={"cadence_value": value, "cadence_unit": unit, "next_run_at": timezone.now()},
    )
    return obj


def _user(owner_sub: str):
    """El usuario tal como lo ven las herramientas (sin petición: se genera en el worker)."""
    from .auth import HubUser, profile_model

    profile = profile_model().objects.filter(sub=owner_sub).first()
    claims = {"preferred_username": getattr(profile, "username", ""), "name": getattr(profile, "name", "")}
    return HubUser(sub=owner_sub, claims=claims)


def collect_data(user) -> str:
    """Lo que devuelven las herramientas de lectura configuradas, recortado para que quepa en el contexto."""
    from .assistant import run_tool

    parts, total = [], 0
    for name in CONFIG.tools:
        text, is_error, _ = run_tool(user, name, {})
        if is_error:
            logger.warning("avisos: la herramienta %s falló: %s", name, text[:200])
            continue
        chunk = f"### {name}\n{text[:DATA_CHARS]}"
        if total + len(chunk) > TOTAL_DATA_CHARS:
            break
        parts.append(chunk)
        total += len(chunk)
    return "\n\n".join(parts)


SCHEMA = {
    "type": "object",
    "properties": {
        "notices": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "detail": {"type": "string"},
                    "level": {"type": "string", "enum": ["info", "warn", "neg"]},
                    "link": {"type": "string"},
                },
                "required": ["title", "detail", "level", "link"],
            },
        }
    },
    "required": ["notices"],
}


def build_messages(data: str, dismissed: list[str]) -> list[dict]:
    from django.conf import settings

    today = timezone.localdate()
    links = "\n".join(f"- {path}: {label}" for path, label in CONFIG.links.items()) or "- (ninguna)"
    rules = [
        f"Eres el sistema de avisos de la app {getattr(settings, 'APP_NAME', '')}. Hoy es {today:%d/%m/%Y}.",
        "Lee los datos del usuario y escribe solo los avisos que le sirvan para actuar: algo vencido o a punto de "
        "vencer, algo que se ha quedado sin hacer, un dato anómalo o una tendencia que conviene vigilar. "
        "Nada de avisos genéricos ni de felicitaciones. Si todo está en orden, devuelve una lista vacía.",
        "Una fecha a más de 30 días no es un aviso, salvo que ya haya pasado. No avises de lo que no existe "
        "(si no hay CVs, entrenos o registros, el aviso es que faltan, no que estén viejos). "
        "Si no puedes justificar un aviso con un dato concreto de abajo, no lo escribas. "
        "No avises de lo que ya está hecho: tareas completadas, recordatorios cumplidos o problemas resueltos.",
        "Cada aviso tiene que dejar algo que el usuario pueda hacer. No avises del funcionamiento normal de la app "
        "(algo que caduca o se renueva solo, una probabilidad, un dato sin acción posible). "
        "Las fechas, cópialas tal cual de los datos. Una antigüedad («hace 12 días») solo si la calculas con la "
        "fecha de hoy; si no, da la fecha. El título y el detalle no se contradicen.",
        f"Como mucho {MAX_NOTICES} avisos, ordenados de más a menos urgente. Escribe en español.",
        "level: neg si es urgente o ya está vencido, warn si conviene atenderlo pronto, info para el resto.",
        "title: una frase corta con el objeto concreto (p. ej. el vehículo o la tarea). detail: una o dos frases "
        "con las cifras o fechas de los datos que lo justifican. No te inventes datos. "
        "Los porcentajes, solo con la parte entera (4 %, no 4.27928 %). "
        "El título y el detalle dicen lo mismo: no pongas «vencido» en el título si el detalle da una fecha futura.",
        f"link: la pantalla donde resolverlo, una de estas rutas o vacío:\n{links}",
    ]
    if CONFIG.focus:
        rules.append(f"En esta app fíjate sobre todo en: {CONFIG.focus}")
    if dismissed:
        rules.append(
            "El usuario ya descartó estos avisos; no los repitas salvo que la situación haya empeorado:\n"
            + "\n".join(f"- {title}" for title in dismissed)
        )
    return [
        {"role": "system", "content": "\n\n".join(rules)},
        {"role": "user", "content": f"Datos del usuario:\n\n{data or '(sin datos registrados)'}"},
    ]


_PERCENT = re.compile(r"(\d+)[.,]\d+(\s*%)")


def _whole_percents(text: str) -> str:
    """4.27928 % → 4 %: el modelo copia los decimales de los datos aunque se le pida lo contrario."""
    return _PERCENT.sub(r"\1\2", text)


FAR_AHEAD = timedelta(days=30)
MONTHS = {
    m: i + 1
    for i, m in enumerate(
        "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split()
    )
}
_DMY = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})\b")
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})(?!\d)")  # también 2026-12-31T09:00
_WORDS = re.compile(r"\b(\d{1,2}) de (" + "|".join(MONTHS) + r")(?: de(?:l)? (\d{4}))?", re.IGNORECASE)
_DONE = re.compile(
    r"(?<!no )\b(?:ya )?(?:est[áa]n?|fue(?:ron)?|ha(?:n)? sido|se ha(?:n)?)\s+"
    r"(?:completad|terminad|finalizad|resuelt|cumplid|hech)[oa]s?\b",
    re.IGNORECASE,
)
_OVERDUE = re.compile(r"\b(?:vencid|caducad|atrasad|pasad)[oa]s?\b", re.IGNORECASE)
_AGO = re.compile(r"\b(?:hace|desde hace|llevas?|lleva[n]?)\s+(\d+)\s+d[ií]as\b", re.IGNORECASE)
_OVER_A_MONTH = re.compile(r"\bmás de (?:un mes|30 días|\d+ meses)\b", re.IGNORECASE)


def _dates(text: str, today: date) -> list[date]:
    """Las fechas que aparecen en el texto (31/12/2026, 2026-12-31, 31 de diciembre [de 2026])."""
    found = []
    for d, m, y in _DMY.findall(text):
        found.append((int(y) + (2000 if len(y) == 2 else 0), int(m), int(d)))
    found += [(int(y), int(m), int(d)) for y, m, d in _ISO.findall(text)]
    found += [(int(y) if y else today.year, MONTHS[m.lower()], int(d)) for d, m, y in _WORDS.findall(text)]
    out = []
    for y, m, d in found:
        try:
            out.append(date(y, m, d))
        except ValueError:
            continue
    return out


def _useless(title: str, detail: str, today: date) -> bool:
    """Lo que el modelo escribe aunque las reglas lo prohíben: todo a más de 30 días, algo ya hecho, o un título
    que contradice el detalle (vencido con todas las fechas en el futuro)."""
    text = f"{title} {detail}"
    if _DONE.search(text):
        return True
    dates = _dates(text, today)
    if dates and all(d > today + FAR_AHEAD for d in dates):
        return True
    return bool(dates and _OVERDUE.search(title) and all(d > today for d in dates))


def _unfounded(title: str, detail: str, today: date, data: str) -> bool:
    """Lo que el modelo (uno local y pequeño) se inventa aunque se le pida que no: una fecha que no está en los datos,
    un «hace N días» que no sale de ninguna fecha de los datos, o «más de un mes» con fechas de hace menos."""
    text = f"{title} {detail}"
    known = set(_dates(data, today))
    dates = _dates(text, today)
    if any(d not in known and d != today for d in dates):
        return True
    for match in _AGO.finditer(text):
        days = int(match.group(1))
        if not re.search(rf"\b{days}\s+d[ií]as", data) and not any(abs((today - d).days - days) <= 1 for d in known):
            return True
    return bool(_OVER_A_MONTH.search(text) and dates and all((today - d).days < 30 for d in dates))


def _clean(items, today: date | None = None, data: str | None = None) -> list[dict]:
    """Los avisos del modelo que se pueden justificar. Con `data` (lo que vio el modelo), además, sin fechas ni
    antigüedades inventadas."""
    today = today or timezone.localdate()
    out = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not str(item.get("title", "")).strip():
            continue
        title, detail = str(item["title"]), str(item.get("detail") or "")
        if _useless(title, detail, today) or (data is not None and _unfounded(title, detail, today, data)):
            continue
        level = item.get("level") if item.get("level") in Notice.Level.values else Notice.Level.INFO
        link = str(item.get("link") or "").strip()
        out.append(
            {
                "title": _whole_percents(str(item["title"]).strip())[:200],
                "detail": _whole_percents(str(item.get("detail") or "").strip()),
                "level": level,
                "link": link if link in CONFIG.links else "",
            }
        )
    return out[:MAX_NOTICES]


def generate(owner_sub: str, *, llm=None) -> list[Notice]:
    """Genera los avisos de un usuario ahora y deja programada la siguiente vez."""
    from assistant.usage import as_source, default_model

    from .llm import LLMBadResponse, LLMUnavailable, ask_json

    conf = settings_for(owner_sub)
    now = timezone.now()
    dismissed = list(
        Notice.objects.filter(owner_sub=owner_sub, dismissed_at__gte=now - timedelta(days=30))
        .values_list("title", flat=True)
        .distinct()[:30]
    )
    try:
        with as_source("avisos"):
            data = collect_data(_user(owner_sub))
            answer = ask_json(build_messages(data, dismissed), SCHEMA, llm=llm, temperature=0.2, model=default_model())
        items = _clean(answer.get("notices") if isinstance(answer, dict) else answer, data=data)
    except (LLMUnavailable, LLMBadResponse) as exc:
        conf.running, conf.last_error = False, str(exc)
        conf.next_run_at = now + min(cadence_delta(conf.cadence_value, conf.cadence_unit), timedelta(hours=1))
        conf.save(update_fields=["running", "last_error", "next_run_at"])
        raise
    with transaction.atomic():
        active = Notice.objects.filter(owner_sub=owner_sub, dismissed_at__isnull=True)
        before = set(active.values_list("title", flat=True))
        active.delete()
        created = [Notice.objects.create(owner_sub=owner_sub, **item) for item in items]
        for n in created:
            n.is_new = n.title not in before  # la tarea solo notifica los nuevos (common/tasks.py)
        conf.running, conf.last_error, conf.last_run_at = False, "", now
        conf.next_run_at = now + cadence_delta(conf.cadence_value, conf.cadence_unit)
        conf.save(update_fields=["running", "last_error", "last_run_at", "next_run_at"])
        # Push solo de los avisos nuevos: los que ya estaban se regeneran en cada vuelta y no se repiten
        push.notify_notices([n for n in created if n.is_new])
    return created


def due_owners(now=None) -> list[str]:
    """Usuarios a los que les toca generar. Se marcan «en marcha» para no encolarlos dos veces."""
    from .auth import profile_model

    now = now or timezone.now()
    for sub in profile_model().objects.values_list("sub", flat=True):
        settings_for(sub)
    due = NoticeSettings.objects.filter(enabled=True, next_run_at__lte=now).exclude(
        running=True, next_run_at__gt=now - STALE_RUN
    )
    owners = list(due.values_list("owner_sub", flat=True))
    NoticeSettings.objects.filter(owner_sub__in=owners).update(running=True)
    return owners
