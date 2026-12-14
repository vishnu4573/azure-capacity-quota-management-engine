"""Registration state machine (design §5, §5.1)."""

from __future__ import annotations

from enum import StrEnum
from typing import Final


class Phase(StrEnum):
    """``status.phase`` values; must equal the CRD enum."""

    PENDING = "PENDING"
    BLOCKED = "BLOCKED"
    RBAC_GRANTED = "RBAC_GRANTED"
    SHARED = "SHARED"
    PROPAGATION_WAIT = "PROPAGATION_WAIT"
    VERIFYING = "VERIFYING"
    RETRY_BACKOFF = "RETRY_BACKOFF"
    FAILED = "FAILED"
    ACTIVE_STANDBY = "ACTIVE_STANDBY"
    ACTIVE_STANDBY_DEGRADED = "ACTIVE_STANDBY_DEGRADED"
    IN_USE = "IN_USE"
    DEREGISTER_REQUESTED = "DEREGISTER_REQUESTED"
    DEREGISTER_HELD = "DEREGISTER_HELD"
    DEREGISTERING = "DEREGISTERING"
    DEREGISTERED = "DEREGISTERED"


class Event(StrEnum):
    """Inputs that drive a phase change. Names follow the §5.1 'exit transitions' column."""

    VALIDATION_PASSED = "VALIDATION_PASSED"  # all VRs pass and W3-W5 succeeded
    VALIDATION_HARD_FAIL = "VALIDATION_HARD_FAIL"
    CAUSE_CLEARED = "CAUSE_CLEARED"
    SHARE_OK = "SHARE_OK"  # W6 PUT ok and read-back contains the ID
    ZONE_MAP_RECORDED = "ZONE_MAP_RECORDED"  # W7
    PROPAGATION_ELAPSED = "PROPAGATION_ELAPSED"
    VERIFY_PASS_QUOTA_OK = "VERIFY_PASS_QUOTA_OK"  # noqa: S105 - event name, not a secret
    VERIFY_PASS_QUOTA_SHORT = "VERIFY_PASS_QUOTA_SHORT"  # noqa: S105 - event name, not a secret
    VERIFY_FAIL = "VERIFY_FAIL"
    TRANSIENT_ERROR = "TRANSIENT_ERROR"  # 409/412/429/5xx, read-back mismatch
    RETRY_DUE = "RETRY_DUE"
    RETRIES_EXHAUSTED = "RETRIES_EXHAUSTED"
    IDENTITY_MISCONFIGURED = "IDENTITY_MISCONFIGURED"  # 403 AuthorizationFailed on the CPO identity (§7.5)
    UAMI_ROLE_INSUFFICIENT = "UAMI_ROLE_INSUFFICIENT"  # OQ-02 synthetic probe: LinkedAuthorizationFailed
    RESET = "RESET"  # T8 / T10 reset of FAILED
    DR_EVENT_ACTIVE = "DR_EVENT_ACTIVE"
    FAILBACK_COMPLETE = "FAILBACK_COMPLETE"
    DRIFT_DETECTED = "DRIFT_DETECTED"
    QUOTA_SHORT = "QUOTA_SHORT"
    QUOTA_OK = "QUOTA_OK"
    DEREGISTER_TRIGGER = "DEREGISTER_TRIGGER"  # T2 old pin, T5 old domain, T7
    RB01_CLEAR = "RB01_CLEAR"
    RB01_ASSOCIATIONS_FOUND = "RB01_ASSOCIATIONS_FOUND"
    DEREGISTER_OK = "DEREGISTER_OK"


#: Phases that perform Azure writes; a transient error there moves to RETRY_BACKOFF and is resumed later.
RETRYABLE_PHASES: Final[frozenset[Phase]] = frozenset(
    {Phase.PENDING, Phase.RBAC_GRANTED, Phase.SHARED, Phase.VERIFYING, Phase.DEREGISTERING}
)

TERMINAL_PHASES: Final[frozenset[Phase]] = frozenset({Phase.DEREGISTERED})

_P, _E = Phase, Event
TRANSITIONS: Final[dict[tuple[Phase, Event], Phase]] = {
    (_P.PENDING, _E.VALIDATION_PASSED): _P.RBAC_GRANTED,
    (_P.PENDING, _E.VALIDATION_HARD_FAIL): _P.BLOCKED,
    (_P.BLOCKED, _E.CAUSE_CLEARED): _P.PENDING,
    (_P.RBAC_GRANTED, _E.SHARE_OK): _P.SHARED,
    (_P.RBAC_GRANTED, _E.VALIDATION_HARD_FAIL): _P.BLOCKED,  # §7.5: 400 sharing limit at W6 -> BLOCKED (VR-07)
    (_P.SHARED, _E.ZONE_MAP_RECORDED): _P.PROPAGATION_WAIT,
    (_P.PROPAGATION_WAIT, _E.PROPAGATION_ELAPSED): _P.VERIFYING,
    (_P.VERIFYING, _E.VERIFY_PASS_QUOTA_OK): _P.ACTIVE_STANDBY,
    (_P.VERIFYING, _E.VERIFY_PASS_QUOTA_SHORT): _P.ACTIVE_STANDBY_DEGRADED,
    (_P.VERIFYING, _E.VERIFY_FAIL): _P.RETRY_BACKOFF,
    (_P.VERIFYING, _E.UAMI_ROLE_INSUFFICIENT): _P.BLOCKED,
    (_P.RETRY_BACKOFF, _E.RETRIES_EXHAUSTED): _P.FAILED,
    (_P.FAILED, _E.RESET): _P.PENDING,
    (_P.ACTIVE_STANDBY, _E.DR_EVENT_ACTIVE): _P.IN_USE,
    (_P.ACTIVE_STANDBY, _E.DRIFT_DETECTED): _P.PENDING,
    (_P.ACTIVE_STANDBY, _E.DEREGISTER_TRIGGER): _P.DEREGISTER_REQUESTED,
    (_P.ACTIVE_STANDBY, _E.QUOTA_SHORT): _P.ACTIVE_STANDBY_DEGRADED,  # §5 diagram (PR-g fail)
    (_P.ACTIVE_STANDBY, _E.UAMI_ROLE_INSUFFICIENT): _P.BLOCKED,  # periodic synthetic probe (§7.7)
    (_P.ACTIVE_STANDBY_DEGRADED, _E.QUOTA_OK): _P.ACTIVE_STANDBY,
    (_P.IN_USE, _E.FAILBACK_COMPLETE): _P.ACTIVE_STANDBY,
    (_P.DEREGISTER_REQUESTED, _E.RB01_CLEAR): _P.DEREGISTERING,
    (_P.DEREGISTER_REQUESTED, _E.RB01_ASSOCIATIONS_FOUND): _P.DEREGISTER_HELD,
    (_P.DEREGISTER_HELD, _E.RB01_CLEAR): _P.DEREGISTERING,
    (_P.DEREGISTERING, _E.DEREGISTER_OK): _P.DEREGISTERED,
}
for _phase in RETRYABLE_PHASES:
    TRANSITIONS[(_phase, _E.TRANSIENT_ERROR)] = _P.RETRY_BACKOFF
    TRANSITIONS[(_phase, _E.IDENTITY_MISCONFIGURED)] = _P.FAILED


class IllegalTransitionError(ValueError):
    """Raised when an event is not defined for the current phase."""

    def __init__(self, current: Phase, event: Event) -> None:
        super().__init__(f"no transition from {current} on {event}")
        self.current = current
        self.event = event


def next_phase(current: Phase, event: Event, *, resume_phase: Phase | None = None) -> Phase:
    """Return the phase after ``event``. ``RETRY_DUE`` re-enters the step that failed (``resume_phase``)."""
    if current is Phase.RETRY_BACKOFF and event is Event.RETRY_DUE:
        if resume_phase is None or resume_phase not in RETRYABLE_PHASES:
            raise IllegalTransitionError(current, event)
        return resume_phase
    try:
        return TRANSITIONS[(current, event)]
    except KeyError:
        raise IllegalTransitionError(current, event) from None
