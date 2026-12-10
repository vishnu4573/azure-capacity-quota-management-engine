"""State machine (design §5, §5.1): every transition in the table, plus reconciler-driven paths."""

from __future__ import annotations

import pytest
import yaml

from .helpers import CRD_PATH, Harness, make_cr, phase_of
from .model.arm import ArmError
from .model.phases import RETRYABLE_PHASES, TRANSITIONS, Event, IllegalTransitionError, Phase, next_phase
from .model.reconciler import Registration

P, E = Phase, Event

# (from, event, to, design reference). Kept explicit so a change to the model must be mirrored here.
EXPECTED: list[tuple[Phase, Event, Phase, str]] = [
    (P.PENDING, E.VALIDATION_PASSED, P.RBAC_GRANTED, "all VRs pass, W3-W5 ok"),
    (P.PENDING, E.VALIDATION_HARD_FAIL, P.BLOCKED, "hard VR fail"),
    (P.BLOCKED, E.CAUSE_CLEARED, P.PENDING, "cause cleared"),
    (P.RBAC_GRANTED, E.SHARE_OK, P.SHARED, "W6 PUT ok + read-back"),
    (P.RBAC_GRANTED, E.VALIDATION_HARD_FAIL, P.BLOCKED, "§7.5 400 sharing limit (VR-07)"),
    (P.SHARED, E.ZONE_MAP_RECORDED, P.PROPAGATION_WAIT, "W7 zone map"),
    (P.PROPAGATION_WAIT, E.PROPAGATION_ELAPSED, P.VERIFYING, "propagationWaitMinutes elapsed"),
    (P.VERIFYING, E.VERIFY_PASS_QUOTA_OK, P.ACTIVE_STANDBY, "PR-a..PR-g pass"),
    (P.VERIFYING, E.VERIFY_PASS_QUOTA_SHORT, P.ACTIVE_STANDBY_DEGRADED, "PR-g fail"),
    (P.VERIFYING, E.VERIFY_FAIL, P.RETRY_BACKOFF, "PR-a..PR-f fail"),
    (P.VERIFYING, E.UAMI_ROLE_INSUFFICIENT, P.BLOCKED, "§7.7 probe, OQ-02"),
    (P.RETRY_BACKOFF, E.RETRIES_EXHAUSTED, P.FAILED, "n >= maxRetries"),
    (P.FAILED, E.RESET, P.PENDING, "T8/T10 reset"),
    (P.ACTIVE_STANDBY, E.DR_EVENT_ACTIVE, P.IN_USE, "ACRME DR_EVENT_ACTIVE"),
    (P.ACTIVE_STANDBY, E.DRIFT_DETECTED, P.PENDING, "drift"),
    (P.ACTIVE_STANDBY, E.DEREGISTER_TRIGGER, P.DEREGISTER_REQUESTED, "T7 deregister"),
    (P.ACTIVE_STANDBY, E.QUOTA_SHORT, P.ACTIVE_STANDBY_DEGRADED, "PR-g fail on a later pass (§5 diagram)"),
    (P.ACTIVE_STANDBY, E.UAMI_ROLE_INSUFFICIENT, P.BLOCKED, "periodic §7.7 probe"),
    (P.ACTIVE_STANDBY_DEGRADED, E.QUOTA_OK, P.ACTIVE_STANDBY, "PR-g passes later"),
    (P.IN_USE, E.FAILBACK_COMPLETE, P.ACTIVE_STANDBY, "STEADY_STATE after failback"),
    (P.DEREGISTER_REQUESTED, E.RB01_CLEAR, P.DEREGISTERING, "RB-01 clear"),
    (P.DEREGISTER_REQUESTED, E.RB01_ASSOCIATIONS_FOUND, P.DEREGISTER_HELD, "RB-01 fail"),
    (P.DEREGISTER_HELD, E.RB01_CLEAR, P.DEREGISTERING, "associations gone"),
    (P.DEREGISTERING, E.DEREGISTER_OK, P.DEREGISTERED, "success"),
]
EXPECTED += [(p, E.TRANSIENT_ERROR, P.RETRY_BACKOFF, "Azure 409/412/429/5xx") for p in sorted(RETRYABLE_PHASES)]
EXPECTED += [(p, E.IDENTITY_MISCONFIGURED, P.FAILED, "403 on CPO identity") for p in sorted(RETRYABLE_PHASES)]


@pytest.mark.parametrize(("src", "event", "dst", "ref"), EXPECTED, ids=[f"{s}-{e}" for s, e, _, _ in EXPECTED])
def test_transition(src: Phase, event: Event, dst: Phase, ref: str) -> None:
    assert next_phase(src, event) is dst, ref


def test_table_is_complete_and_matches_model() -> None:
    assert {(s, e): d for s, e, d, _ in EXPECTED} == TRANSITIONS


def test_phase_enum_matches_crd_and_every_phase_is_reachable() -> None:
    crd = yaml.safe_load(CRD_PATH.read_text("utf-8"))
    enum = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["status"]["properties"]["phase"][
        "enum"
    ]
    assert [p.value for p in Phase] == enum
    assert len(Phase) == 15
    reachable = {P.PENDING} | {d for _, _, d, _ in EXPECTED}
    assert reachable == set(Phase)


@pytest.mark.parametrize("resume", sorted(RETRYABLE_PHASES))
def test_retry_due_reenters_the_failed_step(resume: Phase) -> None:
    assert next_phase(P.RETRY_BACKOFF, E.RETRY_DUE, resume_phase=resume) is resume


@pytest.mark.parametrize(
    ("src", "event"),
    [
        (P.DEREGISTERED, E.RESET),  # terminal
        (P.BLOCKED, E.SHARE_OK),
        (P.IN_USE, E.DEREGISTER_TRIGGER),  # INV-2: no deregistration while DR is active
        (P.PROPAGATION_WAIT, E.TRANSIENT_ERROR),  # no Azure writes in this phase
        (P.RETRY_BACKOFF, E.RETRY_DUE),  # without a resume phase
    ],
)
def test_undefined_transitions_raise(src: Phase, event: Event) -> None:
    with pytest.raises(IllegalTransitionError):
        next_phase(src, event)


def test_any_azure_step_on_429_goes_to_retry_backoff_honouring_retry_after(harness: Harness) -> None:
    reg = Registration(make_cr())
    harness.reconciler.run_pending(reg)
    harness.crg.put_errors.append(ArmError(429, "TooManyRequests", "throttled", retry_after=42.0))

    delay = harness.reconciler.run_share(reg)

    assert reg.phase is P.RETRY_BACKOFF
    assert reg.resume_phase is P.RBAC_GRANTED
    assert delay == 42.0
    assert reg.retries == 1
    harness.reconciler.resume(reg)
    harness.reconciler.run_share(reg)
    assert phase_of(reg) is P.SHARED
    assert reg.retries == 0


def test_429_during_role_assignment_retries_pending(harness: Harness) -> None:
    reg = Registration(make_cr())
    harness.rbac_client.errors.append(ArmError(429, "TooManyRequests"))

    harness.reconciler.run_pending(reg)

    assert (reg.phase, reg.resume_phase) == (P.RETRY_BACKOFF, P.PENDING)
    harness.reconciler.resume(reg)
    harness.reconciler.run_pending(reg)
    assert reg.phase is P.RBAC_GRANTED
