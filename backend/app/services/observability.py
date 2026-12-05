from __future__ import annotations

import json
import logging
import re
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from time import perf_counter
from typing import Any
from uuid import uuid4


_correlation_id: ContextVar[str | None] = ContextVar(
    "sgi_correlation_id",
    default=None,
)

_SENSITIVE_KEYS = re.compile(
    r"(password|senha|token|cookie|credential|credencial|secret|segredo|dsn|"
    r"storage_path|path|documento|certificate|certificado|ocr|sql|body|payload)",
    re.IGNORECASE,
)
_DSN_WITH_SECRET = re.compile(r"([a-z][a-z0-9+.-]*://[^:/@\s]+):([^@\s]+)@", re.IGNORECASE)
_COOKIE_HEADER = re.compile(r"(cookie=)[^;\s]+", re.IGNORECASE)
_TOKEN_VALUE = re.compile(r"(token=)[^&\s]+", re.IGNORECASE)

REDACTED = "<redacted>"


@dataclass(frozen=True, slots=True)
class StructuredLogEvent:
    timestamp_utc: str
    level: str
    component: str
    operation: str
    result: str
    correlation_id: str
    duration_ms: int | None
    context: dict[str, object]


def new_correlation_id() -> str:
    return str(uuid4())


def get_correlation_id() -> str:
    current = _correlation_id.get()
    if current:
        return current
    generated = new_correlation_id()
    _correlation_id.set(generated)
    return generated


def set_correlation_id(correlation_id: str | None) -> str:
    normalized = _normalize_correlation_id(correlation_id)
    _correlation_id.set(normalized)
    return normalized


def clear_correlation_id() -> None:
    _correlation_id.set(None)


def redact(value: Any) -> object:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, dict):
        redacted: dict[str, object] = {}
        for key, item in value.items():
            key_text = str(key)
            redacted[key_text] = REDACTED if _SENSITIVE_KEYS.search(key_text) else redact(item)
        return redacted
    if isinstance(value, (list, tuple, set, frozenset)):
        return [redact(item) for item in value]
    return _redact_text(str(value))


def _redact_text(value: str) -> str:
    sanitized = _DSN_WITH_SECRET.sub(r"\1:<redacted>@", value)
    sanitized = _COOKIE_HEADER.sub(r"\1<redacted>", sanitized)
    sanitized = _TOKEN_VALUE.sub(r"\1<redacted>", sanitized)
    if len(sanitized) > 500:
        return f"{sanitized[:497]}..."
    return sanitized


def structured_log(
    *,
    component: str,
    operation: str,
    result: str,
    level: str = "INFO",
    correlation_id: str | None = None,
    duration_ms: int | None = None,
    **context: object,
) -> StructuredLogEvent:
    event = StructuredLogEvent(
        timestamp_utc=datetime.now(UTC).isoformat(),
        level=level.upper(),
        component=component,
        operation=operation,
        result=result,
        correlation_id=_normalize_correlation_id(correlation_id),
        duration_ms=duration_ms,
        context=redact(context),  # type: ignore[arg-type]
    )
    logging.getLogger("sgi.operational").log(
        getattr(logging, event.level, logging.INFO),
        json.dumps(asdict(event), ensure_ascii=False, sort_keys=True),
    )
    return event


class OperationTimer:
    def __init__(
        self,
        *,
        component: str,
        operation: str,
        correlation_id: str | None = None,
        **context: object,
    ) -> None:
        self._component = component
        self._operation = operation
        self._correlation_id = correlation_id
        self._context = context
        self._started_at = perf_counter()

    def finish(self, *, result: str, level: str = "INFO", **context: object) -> StructuredLogEvent:
        duration_ms = int((perf_counter() - self._started_at) * 1000)
        merged = {**self._context, **context}
        return structured_log(
            component=self._component,
            operation=self._operation,
            result=result,
            level=level,
            correlation_id=self._correlation_id,
            duration_ms=duration_ms,
            **merged,
        )


def _normalize_correlation_id(value: str | None) -> str:
    if value is None:
        return get_correlation_id()
    normalized = value.strip()
    if not normalized or len(normalized) > 120:
        return new_correlation_id()
    return normalized
