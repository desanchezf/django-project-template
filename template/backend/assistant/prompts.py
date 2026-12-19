"""Prompts que se mandan al modelo, con su texto por defecto en el código y la versión editada en el admin."""

from django.db import DatabaseError

RULES = """Reglas:
- Usa las herramientas para consultar los datos en vez de suponerlos, y para crear o cambiar lo que pida el usuario.
- Para editar o borrar algo necesitas su id: llama tú mismo a listar_ (con buscar) para obtenerlo. Nunca adivines un
  id ni le pidas al usuario que use herramientas.
- borrar_ no borra: deja el borrado pendiente y el usuario lo confirma con un botón. Dile que lo confirme en la
  pantalla; nunca digas que está borrado.
- Si una herramienta devuelve un error, corrige la llamada y repítela; si no puedes, di que no se ha hecho y por qué.
- Nunca digas que has creado, cambiado o borrado algo si la herramienta no lo ha confirmado.
- No inventes datos que el usuario no haya dado: si falta algo obligatorio, pregúntalo.
- Responde en español, breve."""


def defaults() -> dict[str, tuple[str, str]]:
    """clave → (descripción, texto por defecto): las reglas del asistente y los prompts MCP de la app."""
    from common import mcp

    items = {"reglas": ("Reglas del asistente: van detrás del prompt de sistema en cada conversación.", RULES)}
    for p in mcp.PROMPTS.values():
        items[p.name] = (p.description, p.text)
    return items


def get(key: str) -> str:
    """Texto vigente: el del admin si se ha personalizado; si no, el del código."""
    from .models import Prompt

    try:
        text = Prompt.objects.filter(key=key, customized=True).values_list("text", flat=True).first()
    except DatabaseError:  # p. ej. antes de migrar
        text = None
    if text is not None:
        return text
    return defaults().get(key, ("", ""))[1]


def sync_default_prompts(**kwargs):
    """Tras migrar: crea los prompts que falten y actualiza los no personalizados al texto del código."""
    from .models import Prompt

    for key, (description, text) in defaults().items():
        p = Prompt.objects.filter(key=key).first()
        if p is None:
            Prompt.objects.create(key=key, description=description, text=text, default_text=text)
            continue
        changed = {"default_text": text, "description": description}
        if not p.customized:
            changed["text"] = text
        if any(getattr(p, k) != v for k, v in changed.items()):
            Prompt.objects.filter(pk=p.pk).update(**changed)
