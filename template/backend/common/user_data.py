"""Los datos de un usuario en esta app: exportarlos (JSON) y borrarlos.

Son suyas las filas de todos los modelos con `owner_sub` (y el perfil, por `sub`), más las de los modelos que cuelgan
de ellas por FK sin tener `owner_sub` propio, a cualquier profundidad (las líneas de algo suyo, los mensajes de una
conversación suya...). Lo compartido (catálogos, datos de mercado, resultados deportivos...) no es de nadie y no entra.

Exportar: `GET /api/me/export/` (el propio usuario) o `manage.py user_data export --sub <sub>`.
Borrar: solo `manage.py user_data delete --sub <sub> --yes` (un administrador, con copia de seguridad antes).

En la exportación no van secretos: de los dispositivos push solo el nombre y las fechas, sin sus claves, y ningún
campo que por su nombre sea un token, una clave de API o una contraseña (SECRET_NAME), ni los binarios cifrados.
"""

import json
import re
from collections.abc import Iterator

from django.apps import apps
from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models, transaction
from django.utils import timezone

# Campos que no salen nunca en la exportación (claves y secretos).
SECRET_FIELDS = {("common", "pushsubscription"): {"p256dh", "auth", "endpoint"}}
SECRET_NAME = re.compile(r"(token|api_key|password|secret|private_key|ssh_key)", re.I)
# Hasta cuántas FK de distancia de una fila con dueño se busca (perfil → conversación → mensaje → adjunto…).
MAX_DEPTH = 4


def _has_field(model, name: str) -> bool:
    return any(f.name == name for f in model._meta.concrete_fields)


def owned_models() -> list:
    """Modelos con `owner_sub` (o el perfil, con `sub`), sin proxies ni abstractos."""
    profile = apps.get_model(settings.HUB_PROFILE_MODEL)
    found = [m for m in apps.get_models() if not m._meta.proxy and _has_field(m, "owner_sub")]
    return [profile, *[m for m in found if m is not profile]]


def child_models(owned: list) -> list[tuple[object, list[str]]]:
    """(modelo, rutas del filtro) de los modelos sin `owner_sub` que cuelgan por FK de algo con dueño.

    Un modelo puede llegar por varias FK (un TODO cuelga de su nota y, si la tiene, de su tarea de Jira): una fila es
    del usuario si lo es por cualquiera. Si una ruta va solo por FK obligatorias basta con ella (la más corta); si no,
    se guardan todas. Orden: de lo más cercano al dueño a lo más lejano."""
    owned_set = set(owned)
    # modelo -> {ruta: va solo por FK obligatorias}
    paths: dict = {m: {"sub" if m is owned[0] else "owner_sub": True} for m in owned}
    changed = True
    while changed:
        changed = False
        for model in apps.get_models():
            if model in owned_set or model._meta.proxy:
                continue
            for f in model._meta.concrete_fields:
                if not isinstance(f, models.ForeignKey) or f.related_model is model or f.related_model not in paths:
                    continue
                for path, required in list(paths[f.related_model].items()):
                    candidate = f"{f.name}__{path}"
                    if candidate.count("__") <= MAX_DEPTH and candidate not in paths.setdefault(model, {}):
                        paths[model][candidate] = required and not f.null
                        changed = True
    children = []
    for model, found in paths.items():
        if model in owned_set:
            continue
        required = sorted((p for p, ok in found.items() if ok), key=lambda p: p.count("__"))
        children.append((model, required[:1] or sorted(found, key=lambda p: p.count("__"))))
    return sorted(children, key=lambda item: item[1][0].count("__"))


def _mine(model, paths: list[str], sub: str):
    """Las filas de `model` que son de `sub` por alguna de sus rutas (sin duplicados: sirve también para borrar)."""
    match = models.Q()
    for path in paths:
        match |= models.Q(**{path: sub})
    return model.objects.filter(pk__in=model.objects.filter(match).values("pk"))


def querysets(sub: str) -> Iterator[tuple[object, object]]:
    owned = owned_models()
    for model in owned:
        yield model, model.objects.filter(**{"sub" if model is owned[0] else "owner_sub": sub})
    for model, paths in child_models(owned):
        yield model, _mine(model, paths, sub)
    audit = apps.get_model("common", "AuditEvent")
    yield audit, audit.objects.filter(actor_sub=sub)


def _row(obj, hidden: set[str]) -> dict:
    row = {"id": obj.pk}
    for f in obj._meta.concrete_fields:
        # Los binarios son registros cifrados (la conversación del asistente): sin la clave del servidor no dicen nada
        if f.primary_key or f.name in hidden or SECRET_NAME.search(f.name) or isinstance(f, models.BinaryField):
            continue
        value = f.value_from_object(obj)
        if isinstance(f, models.FileField):
            value = value.name if value else ""
        row[f.attname if isinstance(f, models.ForeignKey) else f.name] = value
    return row


def export_chunks(sub: str) -> Iterator[str]:
    """El JSON por trozos (StreamingHttpResponse): algunas tablas tienen decenas de miles de filas."""
    head = {"app": settings.APP_NAME, "sub": sub, "exported_at": timezone.now()}
    yield json.dumps(head, cls=DjangoJSONEncoder, ensure_ascii=False)[:-1] + ', "models": {'
    first_model = True
    for model, queryset in querysets(sub):
        if not queryset.exists():
            continue
        hidden = SECRET_FIELDS.get((model._meta.app_label, model._meta.model_name), set())
        yield ("" if first_model else ", ") + json.dumps(model._meta.label) + ": ["
        first_model = False
        for i, obj in enumerate(queryset.order_by("pk").iterator(chunk_size=2000)):
            yield ("" if i == 0 else ", ") + json.dumps(_row(obj, hidden), cls=DjangoJSONEncoder, ensure_ascii=False)
        yield "]"
    yield "}}"


def counts(sub: str) -> dict[str, int]:
    return {model._meta.label: n for model, qs in querysets(sub) if (n := qs.count())}


def delete(sub: str) -> dict[str, int]:
    """Borra todo lo del usuario (las filas hijas primero; el registro de auditoría se queda: es del sistema)."""
    owned = owned_models()
    deleted: dict[str, int] = {}
    with transaction.atomic():
        # Lo más profundo primero: una FK protegida desde un nieto no frena el borrado del hijo
        for model, paths in reversed(child_models(owned)):
            _, by_model = _mine(model, paths, sub).delete()
            for label, count in by_model.items():
                if count:
                    deleted[label] = deleted.get(label, 0) + count
        for model in reversed(owned):
            n, by_model = model.objects.filter(**{"sub" if model is owned[0] else "owner_sub": sub}).delete()
            for label, count in by_model.items():
                if count:
                    deleted[label] = deleted.get(label, 0) + count
    return deleted
