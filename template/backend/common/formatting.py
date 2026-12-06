"""Fechas y horas legibles para personas (DD/MM/AAAA, HH:MM). Las APIs siguen en ISO 8601."""

from datetime import date, datetime

from django.utils import timezone
from django.utils.formats import date_format


def fmt_date(value: date | None) -> str:
    if value is None:
        return "-"
    if isinstance(value, datetime):
        value = timezone.localtime(value) if timezone.is_aware(value) else value
    return date_format(value, "SHORT_DATE_FORMAT")


def fmt_datetime(value: datetime | None) -> str:
    if value is None:
        return "-"
    if timezone.is_aware(value):
        value = timezone.localtime(value)
    return date_format(value, "SHORT_DATETIME_FORMAT")
