"""Parámetros de la app que se cambian desde «Ajustes» (frontal) sin tocar el .env ni reiniciar.

Cada app declara los suyos (en su AppConfig.ready(), o en un módulo que importe):

    app_settings.register(
        app_settings.Param("GYM_DIET_AUTOPLAN", "Planificar la dieta de la semana", "bool", group="Dieta"),
    )

y los lee con `app_settings.get("GYM_DIET_AUTOPLAN")` en lugar de `settings.GYM_DIET_AUTOPLAN`. El valor es el
guardado en «Ajustes» (modelo AppSetting) o, si nadie lo ha cambiado, el de settings (variable de entorno o su
valor por defecto): `override_settings` en los tests sigue valiendo.

Son de la app (valen para todos sus usuarios): solo un administrador del hub los cambia. Cada proceso guarda los
valores unos segundos (TTL) para no consultar la base de datos en cada lectura.
"""

import time
from dataclasses import asdict, dataclass

from django.conf import settings

TTL = 30  # segundos que un proceso reutiliza los valores guardados

KINDS = ("int", "float", "percent", "bool")


@dataclass(frozen=True)
class Param:
    key: str
    label: str
    kind: str  # int, float, percent (se guarda como fracción: 0.03 = 3 %) o bool
    group: str = "General"
    help: str = ""
    min: float | None = None
    max: float | None = None
    unit: str = ""
    # Solo si settings no define `key`.
    default: object = None

    def __post_init__(self):
        if self.kind not in KINDS:
            raise ValueError(f"Tipo de parámetro desconocido: {self.kind}")


REGISTRY: dict[str, Param] = {}
_cache: dict = {"at": None, "values": {}}


def register(*params: Param) -> None:
    for p in params:
        REGISTRY[p.key] = p


def clear_cache() -> None:
    _cache["at"] = None


def _overrides() -> dict:
    now = time.monotonic()
    if _cache["at"] is None or now - _cache["at"] > TTL:
        from .models import AppSetting

        try:
            values = dict(AppSetting.objects.values_list("key", "value"))
        except Exception:  # noqa: BLE001 — sin base de datos (arranque, migraciones, tests sin BD): los de settings
            values = {}
        _cache.update(at=now, values=values)
    return _cache["values"]


def default(key: str):
    param = REGISTRY.get(key)
    return getattr(settings, key, param.default if param else None)


def get(key: str):
    overrides = _overrides()
    return overrides[key] if key in overrides else default(key)


def clean(param: Param, value):
    """Valor del frontal -> valor guardado (o ValueError con el motivo, para el usuario)."""
    if param.kind == "bool":
        if not isinstance(value, bool):
            raise ValueError("Tiene que ser sí o no.")
        return value
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("Tiene que ser un número.")
    if param.kind == "int":
        if value != int(value):
            raise ValueError("Tiene que ser un número entero.")
        value = int(value)
    else:
        value = float(value)
    if param.min is not None and value < param.min:
        raise ValueError(f"Como mínimo {_show(param, param.min)}.")
    if param.max is not None and value > param.max:
        raise ValueError(f"Como máximo {_show(param, param.max)}.")
    return value


def _show(param: Param, value) -> str:
    if param.kind == "percent":
        return f"{value * 100:g} %"
    return f"{value:g}{f' {param.unit}' if param.unit else ''}"


def describe() -> list[dict]:
    """Parámetros por grupo, con su valor actual, el de settings y si se ha cambiado."""
    overrides = _overrides()
    groups: dict[str, list[dict]] = {}
    for param in REGISTRY.values():
        row = {k: v for k, v in asdict(param).items() if k not in ("group", "default")}
        row |= {"value": get(param.key), "default": default(param.key), "overridden": param.key in overrides}
        groups.setdefault(param.group, []).append(row)
    return [{"name": name, "params": params} for name, params in groups.items()]


def update(changes: dict, *, by: str = "") -> None:
    """{clave: valor} guarda el valor; {clave: None} vuelve al de settings. Valida todo antes de guardar nada."""
    from .models import AppSetting

    errors, clean_values = {}, {}
    for key, value in changes.items():
        param = REGISTRY.get(key)
        if param is None:
            errors[key] = "Parámetro desconocido."
            continue
        if value is None:
            clean_values[key] = None
            continue
        try:
            clean_values[key] = clean(param, value)
        except ValueError as exc:
            errors[key] = str(exc)
    if errors:
        raise InvalidSettings(errors)
    for key, value in clean_values.items():
        if value is None:
            AppSetting.objects.filter(key=key).delete()
        else:
            AppSetting.objects.update_or_create(key=key, defaults={"value": value, "updated_by": by[:255]})
    clear_cache()


class InvalidSettings(Exception):
    def __init__(self, errors: dict[str, str]):
        super().__init__(errors)
        self.errors = errors


# Comunes a todas las apps (retención de datos y auditoría: common/retention.py, common/audit.py).
register(
    Param(
        "NOTIFICATION_RETENTION_DAYS",
        "Conservar notificaciones y avisos descartados",
        "int",
        group="Datos",
        help="Días; 0 = no borrarlos nunca.",
        min=0,
        max=3650,
        unit="días",
        default=90,
    ),
    Param(
        "AUDIT_RETENTION_DAYS",
        "Conservar el registro de actividad",
        "int",
        group="Datos",
        help="Días; 0 = no borrarlo nunca.",
        min=0,
        max=3650,
        unit="días",
        default=365,
    ),
    Param(
        "PUSH_STALE_DAYS",
        "Quitar dispositivos push sin envíos correctos",
        "int",
        group="Datos",
        help="Días sin ningún envío que llegue; 0 = no quitarlos.",
        min=0,
        max=3650,
        unit="días",
        default=60,
    ),
    Param(
        "AUDIT_ENABLED",
        "Registrar la actividad",
        "bool",
        group="Datos",
        help="Quién cambia qué desde la app, el admin o el asistente (Mi cuenta › Actividad).",
        default=True,
    ),
)
