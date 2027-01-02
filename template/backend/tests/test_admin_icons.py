"""Cada sección y cada modelo del admin tienen icono (JAZZMIN_SETTINGS["icons"]) y el icono existe en la versión de
Font Awesome que trae Jazzmin: sin él, el menú enseña un círculo genérico."""

import re
from pathlib import Path

import jazzmin
from django.conf import settings
from django.contrib import admin

ICONS = {k.lower(): v for k, v in settings.JAZZMIN_SETTINGS["icons"].items()}


def test_every_admin_section_and_model_has_an_icon():
    missing = set()
    for model in admin.site._registry:
        missing |= {name for name in (model._meta.app_label, model._meta.label) if name.lower() not in ICONS}
    assert not missing, f"sin icono en JAZZMIN_SETTINGS['icons']: {sorted(missing)}"


def test_icons_exist_in_the_bundled_font_awesome():
    css = (Path(jazzmin.__file__).parent / "static/vendor/fontawesome-free/css/all.min.css").read_text()
    known = set(re.findall(r"\.fa-([a-z0-9-]+):+before", css))
    unknown = {
        key: value
        for key, value in settings.JAZZMIN_SETTINGS["icons"].items()
        if not {c.removeprefix("fa-") for c in value.split() if c.startswith("fa-")} <= known
    }
    assert not unknown, f"iconos que no existen en Font Awesome: {unknown}"
