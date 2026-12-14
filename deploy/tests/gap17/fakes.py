"""In-memory fakes for the reference model's ports. No network access is possible through them."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .model.arm import ArmError, ArmResponse
from .model.sharing import normalise_sub


def crg_response(
    subscription_ids: Iterable[str] = (),
    *,
    etag: str | None = 'W/"1"',
    location: str = "centralus",
    zones: tuple[str, ...] = ("1", "2", "3"),
    last_modified: str = "2026-12-10T00:00:00Z",
) -> ArmResponse:
    """Build a CRG GET response with or without an ETag header (OQ-01)."""
    body = {
        "location": location,
        "zones": list(zones),
        "properties": {"sharingProfile": {"subscriptionIds": [{"id": normalise_sub(s)} for s in subscription_ids]}},
        "systemData": {"lastModifiedAt": last_modified},
    }
    return ArmResponse(200, body, {"ETag": etag} if etag is not None else {})


@dataclass
class PutCall:
    crg_id: str
    body: Mapping[str, Any]
    if_match: str | None


class FakeCrgClient:
    """Stateful CRG: every successful PUT bumps the revision. Optionally emits ETags and enforces If-Match."""

    def __init__(self, subscription_ids: Iterable[str] = (), *, emit_etag: bool = True, put_delay: float = 0.0) -> None:
        self.subs = {normalise_sub(s) for s in subscription_ids}
        self.emit_etag = emit_etag
        self.revision = 1
        self.put_errors: list[ArmError] = []
        self.get_calls: list[str] = []
        self.put_calls: list[PutCall] = []
        self.put_delay = put_delay
        self.concurrent_writes_before_put = 0  # other writers that change the CRG between our GET and PUT
        self.max_in_flight = 0
        self._in_flight = 0
        self._mutex = threading.Lock()

    @property
    def etag(self) -> str:
        return f'W/"{self.revision}"'

    def bump_by_other_writer(self) -> None:
        """Simulate a concurrent writer: the ETag changes under us."""
        self.revision += 1

    def get(self, crg_id: str) -> ArmResponse:
        self.get_calls.append(crg_id)
        return crg_response(
            self.subs,
            etag=self.etag if self.emit_etag else None,
            last_modified=f"2026-12-10T00:00:{self.revision:02d}Z",
        )

    def put(self, crg_id: str, body: Mapping[str, Any], *, if_match: str | None) -> ArmResponse:
        with self._mutex:
            self._in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self._in_flight)
        try:
            self.put_calls.append(PutCall(crg_id, body, if_match))
            if self.put_delay:
                time.sleep(self.put_delay)
            if self.concurrent_writes_before_put:
                self.concurrent_writes_before_put -= 1
                self.bump_by_other_writer()
            if self.put_errors:
                raise self.put_errors.pop(0)
            if self.emit_etag and if_match is not None and if_match != self.etag:
                raise ArmError(412, "PreconditionFailed", "ETag mismatch", operation="PUT capacityReservationGroups")
            ids = body["properties"]["sharingProfile"]["subscriptionIds"]
            self.subs = {normalise_sub(str(i["id"])) for i in ids}
            self.revision += 1
            return crg_response(self.subs, etag=self.etag if self.emit_etag else None)
        finally:
            with self._mutex:
                self._in_flight -= 1


@dataclass
class RoleAssignmentPut:
    scope: str
    name: str
    body: Mapping[str, Any]


class FakeRoleAssignmentClient:
    def __init__(self) -> None:
        self.calls: list[RoleAssignmentPut] = []
        self.errors: list[ArmError] = []

    def put(self, scope: str, name: str, body: Mapping[str, Any]) -> ArmResponse:
        self.calls.append(RoleAssignmentPut(scope, name, body))
        if self.errors:
            raise self.errors.pop(0)
        return ArmResponse(201, {"name": name, **body})


class FakeResolver:
    """Resolves custom role names to deterministic definition IDs and records the lookups."""

    def __init__(self) -> None:
        self.lookups: list[tuple[str, str]] = []

    @staticmethod
    def guid_for(role_name: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{role_name}.roles.acrme.test"))

    def resolve(self, scope: str, role_name: str) -> str:
        self.lookups.append((scope, role_name))
        sub = scope.strip("/").split("/")[1]
        return f"/subscriptions/{sub}/providers/Microsoft.Authorization/roleDefinitions/{self.guid_for(role_name)}"


@dataclass
class Alert:
    name: str
    severity: int
    correlation_id: str
    fields: dict[str, Any]


@dataclass
class RecordingAlerts:
    alerts: list[Alert] = field(default_factory=list)

    def emit(self, alert: str, severity: int, correlation_id: str, **fields: Any) -> None:
        self.alerts.append(Alert(alert, severity, correlation_id, fields))


@dataclass
class StaticAcrme:
    states: dict[str, str] = field(default_factory=dict)

    def state(self, region: str) -> str:
        return self.states.get(region, "STEADY_STATE")


@dataclass
class FakeProbe:
    error: ArmError | None = None
    calls: list[tuple[str, str]] = field(default_factory=list)

    def associate(self, crg_id: str, cluster_id: str) -> None:
        self.calls.append((crg_id, cluster_id))
        if self.error is not None:
            raise self.error


@dataclass
class RecordingRng:
    """``uniform`` returns ``fraction`` of the window and records each (a, b)."""

    fraction: float = 1.0
    calls: list[tuple[float, float]] = field(default_factory=list)

    def uniform(self, a: float, b: float) -> float:
        self.calls.append((a, b))
        return a + (b - a) * self.fraction
