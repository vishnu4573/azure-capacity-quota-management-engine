"""Structured JSON-lines logging with run and correlation IDs and secret redaction (binding rule 7)."""

from __future__ import annotations

import json
import re
import sys
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, TextIO

# Values that look like credentials wherever they appear.
_SECRET_VALUES: Final = (
    re.compile(r"(?i)bearer\s+[a-z0-9\-._~+/]+=*"),
    re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),  # JWT
    re.compile(r"(?i)\bsig=[^&\s\"']+"),  # SAS signature
    re.compile(r"(?i)(AccountKey|SharedAccessKey|Password)=[^;\s\"']+"),
)
REDACTED: Final = "***REDACTED***"


def redact_text(text: str) -> str:
    for pattern in _SECRET_VALUES:
        text = pattern.sub(REDACTED, text)
    return text


def redact(value: Any) -> Any:
    """Return a deep copy of ``value`` with secret-looking keys and values masked."""
    if isinstance(value, Mapping):
        return {str(k): (REDACTED if _is_secret_key(str(k)) else redact(v)) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def _is_secret_key(key: str) -> bool:
    """A key is secret when one of its word segments is a secret word (``clientSecret`` yes, ``signed`` no)."""
    segments = {s.lower() for s in re.split(r"[_\-.]|(?<=[a-z])(?=[A-Z])", key) if s}
    compact = key.lower().replace("-", "").replace("_", "")
    return bool(segments & _SECRET_WORDS or compact in _SECRET_COMPOUNDS)


_SECRET_WORDS: Final = frozenset({"authorization", "password", "secret", "sig", "signature", "cookie", "sas"})
_SECRET_COMPOUNDS: Final = frozenset({"accesstoken", "refreshtoken", "clientsecret", "connectionstring", "token"})


def new_correlation_id() -> str:
    return str(uuid.uuid4())


class JsonLogger:
    """Writes one JSON object per line to stderr and, optionally, to ``logs.jsonl`` in the run directory."""

    def __init__(self, run_id: str, *, file: Path | None = None, stream: TextIO | None = None) -> None:
        self.run_id = run_id
        self.correlation_id = new_correlation_id()
        self._file = file
        self._stream = stream if stream is not None else sys.stderr

    def attach_file(self, file: Path) -> None:
        self._file = file

    def child(self) -> JsonLogger:
        """Same sinks and run ID, new correlation ID (one per phase or logical operation)."""
        log = JsonLogger(self.run_id, file=self._file, stream=self._stream)
        return log

    def log(self, level: str, event: str, **fields: Any) -> None:
        record = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "level": level,
            "event": event,
            "run_id": self.run_id,
            "correlation_id": self.correlation_id,
            **redact(fields),
        }
        line = json.dumps(record, sort_keys=False, default=str)
        print(line, file=self._stream, flush=True)
        if self._file is not None:
            with self._file.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    def info(self, event: str, **fields: Any) -> None:
        self.log("INFO", event, **fields)

    def warning(self, event: str, **fields: Any) -> None:
        self.log("WARNING", event, **fields)

    def error(self, event: str, **fields: Any) -> None:
        self.log("ERROR", event, **fields)
