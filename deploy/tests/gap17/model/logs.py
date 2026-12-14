"""Structured JSON log events with correlation IDs and redaction (Rule 7)."""

from __future__ import annotations

import json
import logging
from typing import Any, Final

LOGGER_NAME: Final[str] = "acrme.gap17"
_REDACT_KEYS: Final[frozenset[str]] = frozenset(
    {"token", "access_token", "secret", "client_secret", "password", "authorization", "connection_string"}
)
REDACTED: Final[str] = "***REDACTED***"


def redact(fields: dict[str, Any]) -> dict[str, Any]:
    """Replace values whose key names a credential."""
    return {k: (REDACTED if k.lower() in _REDACT_KEYS else v) for k, v in fields.items()}


def log_event(logger: logging.Logger, level: int, event: str, correlation_id: str, **fields: Any) -> None:
    """Emit one JSON line; ``event`` / ``correlation_id`` / ``fields`` are also set on the LogRecord."""
    safe = redact(fields)
    payload = {"event": event, "correlation_id": correlation_id, **safe}
    logger.log(
        level,
        json.dumps(payload, sort_keys=True, default=str),
        extra={"event": event, "correlation_id": correlation_id, "fields": safe},
    )
