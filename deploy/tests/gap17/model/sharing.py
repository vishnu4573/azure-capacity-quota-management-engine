"""sharingProfile read-modify-write (design §7.3) with guardrails GR-1/GR-2, INV-1 and INV-4.

OQ-01: when ARM returns an ``ETag`` the PUT carries ``If-Match``; when it does not, the writer relies on the
per-CRG lease plus a mandatory read-back. The read-back runs in both cases (§7.3 ``readBack``).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .arm import ArmResponse, CrgClient
from .lease import CrgLeaseRegistry, LeaseNotHeldError
from .logs import LOGGER_NAME, log_event
from .phases import Phase


class GuardrailViolationError(RuntimeError):
    """A write that would break GR-1, GR-2, the empty-list guard or INV-1."""

    def __init__(self, rule: str, message: str) -> None:
        super().__init__(f"{rule}: {message}")
        self.rule = rule


class SharingLimitExceededError(RuntimeError):
    """Adding the consumer would exceed ``hardConsumerLimit`` (VR-07, hard)."""


class ReadBackMismatchError(RuntimeError):
    """The post-PUT GET does not show the intended set (treated as a transient verify failure)."""


@dataclass(frozen=True, slots=True)
class ShareResult:
    changed: bool
    before: frozenset[str]
    after: frozenset[str]
    if_match_sent: str | None
    revision: str | None  # ETag of the read-back, else systemData.lastModifiedAt


def normalise_sub(value: str) -> str:
    """``/subscriptions/{guid}`` in lower case, from a bare GUID or a full ID."""
    v = value.strip().lower().rstrip("/")
    return v if v.startswith("/subscriptions/") else f"/subscriptions/{v}"


def consumer_set(resp: ArmResponse) -> frozenset[str]:
    props = resp.body.get("properties", {})
    profile = props.get("sharingProfile", {}) if isinstance(props, Mapping) else {}
    ids = profile.get("subscriptionIds", []) if isinstance(profile, Mapping) else []
    return frozenset(normalise_sub(str(item["id"])) for item in ids)


def _revision(resp: ArmResponse) -> str | None:
    return resp.etag() or resp.last_modified()


class SharingProfileWriter:
    """Applies ADD_CONSUMER / REMOVE_CONSUMER to one CRG under the caller's lease."""

    def __init__(
        self,
        client: CrgClient,
        leases: CrgLeaseRegistry,
        holder: str,
        *,
        hard_consumer_limit: int = 100,
        allow_empty_sharing_profile: bool = False,
        logger: logging.Logger | None = None,
    ) -> None:
        self._client = client
        self._leases = leases
        self._holder = holder
        self._limit = hard_consumer_limit
        self._allow_empty = allow_empty_sharing_profile
        self._log = logger or logging.getLogger(LOGGER_NAME)

    def add_consumer(self, crg_id: str, sub_id: str, *, correlation_id: str) -> ShareResult:
        self._require_lease(crg_id)
        resp = self._client.get(crg_id)
        cur = consumer_set(resp)
        target = normalise_sub(sub_id)
        if target in cur:
            return ShareResult(False, cur, cur, None, _revision(resp))
        if len(cur) + 1 > self._limit:
            raise SharingLimitExceededError(f"VR-07: {crg_id} has {len(cur)} consumers (limit {self._limit})")
        return self._write(crg_id, resp, cur, cur | {target}, owned=frozenset(), correlation_id=correlation_id)

    def remove_consumer(
        self, crg_id: str, sub_id: str, *, phase: Phase, owned: Iterable[str], correlation_id: str
    ) -> ShareResult:
        if phase is not Phase.DEREGISTERING:
            raise GuardrailViolationError(
                "INV-1", f"sharingProfile removal is only allowed from DEREGISTERING, not {phase}"
            )
        self._require_lease(crg_id)
        resp = self._client.get(crg_id)
        cur = consumer_set(resp)
        target = normalise_sub(sub_id)
        if target not in cur:
            return ShareResult(False, cur, cur, None, _revision(resp))
        owned_set = frozenset(normalise_sub(o) for o in owned)
        return self._write(crg_id, resp, cur, cur - {target}, owned=owned_set, correlation_id=correlation_id)

    def _require_lease(self, crg_id: str) -> None:
        if not self._leases.holds(crg_id, self._holder):
            raise LeaseNotHeldError(f"INV-4: {self._holder} does not hold the lease for {crg_id}")

    def _write(
        self,
        crg_id: str,
        resp: ArmResponse,
        cur: frozenset[str],
        new: frozenset[str],
        *,
        owned: frozenset[str],
        correlation_id: str,
    ) -> ShareResult:
        removed = cur - new
        if removed and not removed <= owned:
            raise GuardrailViolationError(
                "GR-2", f"would remove IDs not owned by this operation: {sorted(removed - owned)}"
            )
        if len(new) < len(cur) and not removed:
            raise GuardrailViolationError("GR-1", "resulting set is smaller than the read set")
        if not new and not self._allow_empty:
            raise GuardrailViolationError("GR-EMPTY", "an empty sharingProfile would unshare every consumer")
        body: dict[str, Any] = {
            "location": resp.body.get("location"),
            "zones": resp.body.get("zones", []),
            "properties": {"sharingProfile": {"subscriptionIds": [{"id": x} for x in sorted(new)]}},
        }
        etag = resp.etag()
        self._client.put(crg_id, body, if_match=etag)
        read_back = self._client.get(crg_id)
        if consumer_set(read_back) != new:
            raise ReadBackMismatchError(f"read-back of {crg_id} does not match the written set")
        log_event(
            self._log,
            logging.INFO,
            "SHARING_PROFILE_UPDATED",
            correlation_id,
            crg_id=crg_id,
            before=sorted(cur),
            after=sorted(new),
            if_match=etag is not None,
        )
        return ShareResult(True, cur, new, etag, _revision(read_back))
