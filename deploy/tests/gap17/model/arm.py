"""ARM port: the minimal CRG GET/PUT surface the controller needs (design §7.1, W6)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Protocol

#: Pinned API versions (design §7.1a). The real controller passes these to the SDK clients.
CRG_API_VERSION: Final[str] = "2024-03-01"
ROLE_ASSIGNMENT_API_VERSION: Final[str] = "2022-04-01"


@dataclass(frozen=True, slots=True)
class ArmResponse:
    """A decoded ARM response."""

    status: int
    body: Mapping[str, Any]
    headers: Mapping[str, str] = field(default_factory=dict)

    def etag(self) -> str | None:
        """Return the ``ETag`` header (case-insensitive), or None when ARM did not send one (OQ-01)."""
        for key, value in self.headers.items():
            if key.lower() == "etag":
                return value
        return None

    def last_modified(self) -> str | None:
        """``systemData.lastModifiedAt``: the revision fallback when there is no ETag (CRD comment, OQ-01)."""
        system = self.body.get("systemData")
        if isinstance(system, Mapping):
            value = system.get("lastModifiedAt")
            return str(value) if value is not None else None
        return None


class ArmError(Exception):
    """A non-2xx ARM response."""

    def __init__(
        self, status: int, code: str, message: str = "", *, retry_after: float | None = None, operation: str = ""
    ) -> None:
        super().__init__(f"{status} {code}: {message}".rstrip(": "))
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after
        self.operation = operation


class CrgClient(Protocol):
    """CRG resource operations. ``if_match=None`` means no ``If-Match`` header is sent."""

    def get(self, crg_id: str) -> ArmResponse: ...

    def put(self, crg_id: str, body: Mapping[str, Any], *, if_match: str | None) -> ArmResponse: ...
