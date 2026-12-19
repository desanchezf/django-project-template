"""Registro y resumen de las llamadas al modelo (`LLMRequest`)."""

import contextvars
import json
import logging
from contextlib import contextmanager
from datetime import timedelta

from django.conf import settings
from django.db.models import Avg, Count, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from common import context

from . import crypto
from .models import LLMModel, LLMRequest

logger = logging.getLogger(__name__)

source: contextvars.ContextVar[str] = contextvars.ContextVar("assistant_source", default="")


@contextmanager
def as_source(name: str):
    """Marca las llamadas al modelo de un bloque con la función que las hace (p. ej. «asistente»)."""
    token = source.set(name)
    try:
        yield
    finally:
        source.reset(token)


def default_model(kind: str = LLMModel.Kind.CHAT) -> str:
    """El predeterminado del admin para ese tipo; si no hay, LLM_MODEL o LLM_VISION_MODEL."""
    name = (
        LLMModel.objects.filter(kind=kind, is_active=True)
        .order_by("-is_default", "position", "name")
        .values_list("name", flat=True)
        .first()
    )
    if name:
        return name
    return settings.LLM_VISION_MODEL if kind == LLMModel.Kind.VISION else settings.LLM_MODEL


def _ms(ns) -> int | None:
    return round(ns / 1_000_000) if ns else None


def record(
    *, endpoint: str, model: str, body: dict, data: dict | None, latency_s: float, error: str = "", http_status=None
):
    """Guarda una llamada. Nunca rompe la llamada al modelo: si falla, solo se registra en el log."""
    try:
        data = data or {}
        eval_count = data.get("eval_count")
        eval_ns = data.get("eval_duration")
        request_raw = json.dumps(body, ensure_ascii=False, default=str)
        response_raw = json.dumps(data, ensure_ascii=False, default=str) if data else ""
        LLMRequest.objects.create(
            user_sub=context.user_sub.get() or "",
            source=source.get()[:50],
            endpoint=endpoint,
            model=model,
            status=LLMRequest.Status.FAILED if error else LLMRequest.Status.COMPLETED,
            http_status=http_status,
            error=error[:300],
            request_enc=crypto.encrypt(body),
            response_enc=crypto.encrypt(data) if data else None,
            request_bytes=len(request_raw.encode()),
            response_bytes=len(response_raw.encode()) if data else None,
            latency_ms=round(latency_s * 1000),
            ollama_total_ms=_ms(data.get("total_duration")),
            ollama_load_ms=_ms(data.get("load_duration")),
            prompt_tokens=data.get("prompt_eval_count"),
            completion_tokens=eval_count,
            tokens_per_second=round(eval_count / (eval_ns / 1e9), 2) if eval_count and eval_ns else None,
        )
    except Exception:  # noqa: BLE001 — el registro no puede tumbar la función que usa el modelo
        logger.exception("asistente: no se pudo registrar la llamada al modelo")


def summary(queryset, days: int = 30) -> dict:
    """Totales, por día, por modelo y por origen de las llamadas de los últimos `days` días."""
    since = timezone.now() - timedelta(days=days)
    qs = queryset.filter(created_at__gte=since)
    failed = Q(status=LLMRequest.Status.FAILED)
    totals = qs.aggregate(
        requests=Count("id"),
        failed=Count("id", filter=failed),
        prompt_tokens=Sum("prompt_tokens"),
        completion_tokens=Sum("completion_tokens"),
        avg_latency_ms=Avg("latency_ms"),
        avg_tokens_per_second=Avg("tokens_per_second"),
    )
    by_day = (
        qs.annotate(day=TruncDate("created_at"))
        .values("day")
        .annotate(requests=Count("id"), failed=Count("id", filter=failed), tokens=Sum("completion_tokens"))
        .order_by("day")
    )
    by_model = (
        qs.values("model")
        .annotate(
            requests=Count("id"),
            failed=Count("id", filter=failed),
            prompt_tokens=Sum("prompt_tokens"),
            completion_tokens=Sum("completion_tokens"),
            avg_latency_ms=Avg("latency_ms"),
        )
        .order_by("-requests")
    )
    by_source = qs.values("source").annotate(requests=Count("id")).order_by("-requests")
    recent = qs.values(
        "id", "created_at", "source", "model", "status", "error", "latency_ms", "prompt_tokens", "completion_tokens"
    )[:20]
    rnd = lambda v: round(v) if v is not None else None  # noqa: E731
    return {
        "days": days,
        "totals": {
            **{k: totals[k] or 0 for k in ("requests", "failed", "prompt_tokens", "completion_tokens")},
            "avg_latency_ms": rnd(totals["avg_latency_ms"]),
            "avg_tokens_per_second": round(totals["avg_tokens_per_second"], 1)
            if totals["avg_tokens_per_second"]
            else None,
        },
        "by_day": [{**d, "day": d["day"].isoformat(), "tokens": d["tokens"] or 0} for d in by_day],
        "by_model": [
            {
                **m,
                "prompt_tokens": m["prompt_tokens"] or 0,
                "completion_tokens": m["completion_tokens"] or 0,
                "avg_latency_ms": rnd(m["avg_latency_ms"]),
            }
            for m in by_model
        ],
        "by_source": [{"source": s["source"] or "app", "requests": s["requests"]} for s in by_source],
        "recent": list(recent),
    }
