"""Invariants (design §5.1): INV-1 no sharingProfile delete outside DEREGISTERING, INV-3 write-freeze during
INCIDENT_HOLD, INV-4 at most one in-flight mutation per CRG."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import pytest

from .helpers import CRG_ID, PROD_SUB, Harness, make_cr, make_spec
from .model.lease import LeaseNotHeldError
from .model.phases import Phase
from .model.reconciler import BREAK_GLASS_ANNOTATION, Registration, WriteFrozenError
from .model.sharing import GuardrailViolationError, normalise_sub

OTHER_CONSUMER = "cccccccc-0000-0000-0000-000000000001"


# -- INV-1 --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("phase", [p for p in Phase if p is not Phase.DEREGISTERING])
def test_inv1_remove_is_refused_outside_deregistering(phase: Phase, harness: Harness) -> None:
    with harness.leases.hold(CRG_ID, harness.reconciler.holder), pytest.raises(GuardrailViolationError, match="INV-1"):
        harness.reconciler.sharing.remove_consumer(
            CRG_ID, OTHER_CONSUMER, phase=phase, owned=[OTHER_CONSUMER], correlation_id="corr-inv1"
        )
    assert harness.crg.put_calls == []
    assert normalise_sub(OTHER_CONSUMER) in harness.crg.subs


def test_inv1_deregistering_removes_only_owned_ids(harness_factory: Callable[..., Harness]) -> None:
    h = harness_factory(existing_consumers=(OTHER_CONSUMER, PROD_SUB))
    sharing, holder = h.reconciler.sharing, h.reconciler.holder
    with h.leases.hold(CRG_ID, holder):
        with pytest.raises(GuardrailViolationError, match="GR-2"):
            sharing.remove_consumer(
                CRG_ID, OTHER_CONSUMER, phase=Phase.DEREGISTERING, owned=[PROD_SUB], correlation_id="c"
            )
        result = sharing.remove_consumer(
            CRG_ID, PROD_SUB, phase=Phase.DEREGISTERING, owned=[PROD_SUB], correlation_id="c"
        )
    assert result.changed
    assert h.crg.subs == {normalise_sub(OTHER_CONSUMER)}


def test_inv1_registration_flow_never_drops_existing_consumers(harness: Harness, registration: Registration) -> None:
    harness.reconciler.run_pending(registration)
    harness.reconciler.run_share(registration)
    assert harness.crg.subs == {normalise_sub(OTHER_CONSUMER), normalise_sub(PROD_SUB)}


# -- INV-3 --------------------------------------------------------------------------------------------------
def test_inv3_incident_hold_freezes_writes_but_allows_verify(harness: Harness, registration: Registration) -> None:
    harness.reconciler.run_pending(registration)
    rbac_writes = len(harness.rbac_client.calls)
    harness.acrme.states["centralus"] = "INCIDENT_HOLD"

    with pytest.raises(WriteFrozenError, match="INV-3"):
        harness.reconciler.run_share(registration)
    with pytest.raises(WriteFrozenError):
        harness.reconciler.run_pending(Registration(make_cr()))

    assert harness.crg.put_calls == []
    assert len(harness.rbac_client.calls) == rbac_writes
    assert registration.phase is Phase.RBAC_GRANTED
    assert harness.reconciler.verify_only(registration) is False  # read-only check still runs


def test_inv3_break_glass_and_other_regions_are_not_frozen(harness: Harness) -> None:
    harness.acrme.states["centralus"] = "INCIDENT_HOLD"
    cr = make_cr()
    cr["metadata"]["annotations"] = {BREAK_GLASS_ANNOTATION: "2026-12-10T00:00:00Z"}
    reg = Registration(cr)
    harness.reconciler.run_pending(reg)
    harness.reconciler.run_share(reg)
    assert reg.phase is Phase.SHARED

    harness.acrme.states.clear()
    harness.acrme.states["westus3"] = "INCIDENT_HOLD"
    other = Registration(make_cr())
    harness.reconciler.run_pending(other)
    assert other.phase is Phase.RBAC_GRANTED


# -- INV-4 --------------------------------------------------------------------------------------------------
def test_inv4_write_without_lease_is_refused(harness: Harness) -> None:
    with pytest.raises(LeaseNotHeldError, match="INV-4"):
        harness.reconciler.sharing.add_consumer(CRG_ID, PROD_SUB, correlation_id="corr-inv4")
    assert harness.crg.put_calls == []


def test_inv4_busy_lease_requeues_without_writing(harness: Harness, registration: Registration) -> None:
    harness.reconciler.run_pending(registration)
    assert harness.leases.try_acquire(CRG_ID, "capacity-expansion-controller")

    delay = harness.reconciler.run_share(registration)

    assert delay == harness.reconciler.policy.base_backoff_seconds
    assert registration.phase is Phase.RBAC_GRANTED  # not a failure, no retry counted
    assert registration.retries == 0
    assert harness.crg.put_calls == []


def test_inv4_concurrent_registrations_never_overlap_on_one_crg(harness_factory: Callable[..., Harness]) -> None:
    h = harness_factory(put_delay=0.02)
    subs = [f"00000000-0000-0000-0000-0000000001{i:02d}" for i in range(6)]
    regs = [Registration(make_cr(make_spec(prodSubscriptionId=s), name=f"prereg-{i}")) for i, s in enumerate(subs)]
    for reg in regs:
        h.reconciler.run_pending(reg)
    barrier = threading.Barrier(len(regs))
    errors: list[BaseException] = []

    def worker(reg: Registration) -> None:
        try:
            barrier.wait()
            for _ in range(200):  # requeue on LEASE_BUSY, like kopf would
                if reg.phase is Phase.RETRY_BACKOFF:
                    h.reconciler.resume(reg)
                h.reconciler.run_share(reg)
                if reg.phase is Phase.SHARED:
                    return
                time.sleep(0.005)  # scaled-down stand-in for the requeue delay
        except BaseException as exc:  # surface thread failures in the main thread
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(r,)) for r in regs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert errors == []
    assert h.crg.max_in_flight == 1
    assert all(r.phase is Phase.SHARED for r in regs)
    assert {normalise_sub(s) for s in subs} <= h.crg.subs
    assert normalise_sub(OTHER_CONSUMER) in h.crg.subs  # no lost update
