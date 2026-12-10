"""Structured JSON logging with correlation IDs and secret/PII redaction."""

from __future__ import annotations

import json
import logging
import re
import sys
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final

LOGGER_NAME: Final[str] = "acrme.cost_model"
REDACTED: Final[str] = "***REDACTED***"

_SENSITIVE_KEYS: Final[re.Pattern[str]] = re.compile(
    r"(token|secret|password|passwd|authorization|api[_-]?key|connection[_-]?string|sas|credential)",
    re.IGNORECASE,
)
_INLINE_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"(?i)bearer\s+[a-z0-9._~+/=-]+"),
    re.compile(r"(?i)(sig|sv|se|sp)=[^&\s]+"),  # SAS query parameters
    re.compile(r"(?i)(accountkey|sharedaccesskey)=[^;\s]+"),
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),  # e-mail addresses (PII)
)


def redact_text(value: str) -> str:
    """Mask bearer tokens, SAS signatures, account keys and e-mail addresses inside free text."""
    for pattern in _INLINE_PATTERNS:
        value = pattern.sub(REDACTED, value)
    return value


def redact(value: Any, key: str | None = None) -> Any:
    """Recursively redact values whose key looks sensitive and secrets embedded in strings."""
    if key is not None and _SENSITIVE_KEYS.search(key):
        return REDACTED
    if isinstance(value, Mapping):
        return {str(k): redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def new_correlation_id() -> str:
    """Return a fresh correlation ID for one CLI invocation."""
    return str(uuid.uuid4())


class JsonFormatter(logging.Formatter):
    """Render records as one JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": redact_text(record.getMessage()),
            "correlation_id": getattr(record, "correlation_id", None),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, Mapping):
            payload.update(redact(dict(fields)))
        if record.exc_info:
            payload["error"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str, sort_keys=False)


class CorrelatedLogger(logging.LoggerAdapter[logging.Logger]):
    """Logger adapter that stamps every record with a correlation ID and structured fields."""

    def process(self, msg: Any, kwargs: Any) -> tuple[Any, Any]:
        fields = kwargs.pop("fields", None) or {}
        extra = dict(kwargs.get("extra") or {})
        extra["correlation_id"] = (self.extra or {}).get("correlation_id")
        extra["fields"] = fields
        kwargs["extra"] = extra
        return msg, kwargs

    def event(self, name: str, level: int = logging.INFO, **fields: Any) -> None:
        """Log a named event with structured fields."""
        self.log(level, name, fields=fields)


def configure_logging(level: str = "INFO", correlation_id: str | None = None) -> CorrelatedLogger:
    """Configure the package logger to emit JSON on stderr and return a correlated adapter."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.handlers.clear()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    logger.setLevel(level.upper())
    logger.propagate = False
    return CorrelatedLogger(logger, {"correlation_id": correlation_id or new_correlation_id()})
