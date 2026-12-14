"""OQ-01: does ARM return and honour ETag / If-Match on capacityReservationGroups PUT? (design §7.3, §7.4, §13)

Offline tests pin both branches of the design: If-Match when an ETag is present, lease + read-back when not.
The azure_live test answers the open question against a sandbox CRG (read-only unless writes are allowed).
"""

from __future__ import annotations

import os
from collections.abc import Callable

import pytest

from .helpers import CRG_ID, PROD_SUB, Harness, phase_of
from .model.arm import CRG_API_VERSION
from .model.phases import Phase
from .model.reconciler import Registration
from .model.sharing import normalise_sub


def _to_rbac_granted(h: Harness, reg: Registration) -> None:
    assert h.reconciler.run_pending(reg) is None
    assert reg.phase is Phase.RBAC_GRANTED


def test_etag_present_is_stored_and_sent_as_if_match(harness: Harness, registration: Registration) -> None:
    _to_rbac_granted(harness, registration)
    etag_at_get = harness.crg.etag

    assert harness.reconciler.run_share(registration) is None

    assert registration.phase is Phase.SHARED
    assert harness.crg.put_calls[0].if_match == etag_at_get
    # Revision stored = ETag of the read-back after our PUT.
    assert registration.observed_crg_revision == harness.crg.etag
    assert registration.status()["observedCrgRevision"] == harness.crg.etag

    # The next RMW on the same CRG (another Prod sub) sends If-Match with the stored revision.
    second = Registration(registration.obj | {"spec": registration.spec | {"prodSubscriptionId": PROD_SUB[:-2] + "bb"}})
    second.phase = Phase.RBAC_GRANTED
    harness.reconciler.run_share(second)
    assert harness.crg.put_calls[1].if_match == registration.observed_crg_revision


def test_no_etag_falls_back_to_lease_and_read_back(
    harness_factory: Callable[..., Harness], registration: Registration
) -> None:
    h = harness_factory(emit_etag=False)
    _to_rbac_granted(h, registration)

    assert h.reconciler.run_share(registration) is None

    assert registration.phase is Phase.SHARED
    assert [c.if_match for c in h.crg.put_calls] == [None]
    # GET (read) + GET (read-back) around the single PUT; the read-back shows our entry.
    assert h.crg.get_calls == [CRG_ID, CRG_ID]
    assert normalise_sub(PROD_SUB) in h.crg.subs
    # Revision falls back to systemData.lastModifiedAt; the lease is released afterwards.
    assert registration.observed_crg_revision is not None
    assert registration.observed_crg_revision.startswith("2026-12-10T")
    assert not h.leases.holds(CRG_ID, h.reconciler.holder)


def test_412_moves_to_retry_backoff_then_rereads_and_retries_with_new_etag(
    harness: Harness, registration: Registration
) -> None:
    _to_rbac_granted(harness, registration)
    stale = harness.crg.etag
    harness.crg.concurrent_writes_before_put = 1  # another writer changes the CRG between our GET and PUT

    delay = harness.reconciler.run_share(registration)

    assert registration.phase is Phase.RETRY_BACKOFF
    assert registration.resume_phase is Phase.RBAC_GRANTED
    assert registration.etag_conflicts == 1
    assert registration.retries == 0  # §7.4: ETag conflicts do not count against maxRetries
    assert delay is not None and delay >= 0

    harness.reconciler.resume(registration)
    assert phase_of(registration) is Phase.RBAC_GRANTED
    harness.reconciler.run_share(registration)

    assert phase_of(registration) is Phase.SHARED
    first, second = harness.crg.put_calls
    assert first.if_match == stale
    assert second.if_match == 'W/"2"' != stale  # the ETag re-read after the other writer's change
    assert len(harness.crg.get_calls) == 3  # read -> PUT 412 -> re-read -> PUT -> read-back
    assert registration.observed_crg_revision == harness.crg.etag == 'W/"3"'
    assert registration.etag_conflicts == 0  # reset after success


@pytest.mark.azure_live
def test_live_crg_get_exposes_etag_and_put_honours_if_match(live_env: dict[str, str]) -> None:
    """Sandbox only. Read-only by default; set ACRME_LIVE_ALLOW_WRITES=1 to also send a stale If-Match.

    Rule 2 scope: engineers and agents run live checks through the Azure MCP server. This skeleton is for a human
    or a sandbox CI job using Workload Identity / DefaultAzureCredential; it never reads a secret from the repo.
    """
    identity = pytest.importorskip("azure.identity")
    compute = pytest.importorskip("azure.mgmt.compute")
    crg_id = live_env["ACRME_LIVE_CRG_ID"]
    parts = crg_id.strip("/").split("/")
    sub, rg, name = parts[1], parts[3], parts[-1]
    client = compute.ComputeManagementClient(identity.DefaultAzureCredential(), sub, api_version=CRG_API_VERSION)

    headers: dict[str, str] = {}
    group = client.capacity_reservation_groups.get(
        rg, name, cls=lambda resp, obj, _h: (headers.update(resp.http_response.headers), obj)[1]
    )
    etag = next((v for k, v in headers.items() if k.lower() == "etag"), None)
    print(f"OQ-01 result: ETag on CRG GET = {etag!r}")  # recorded in the test log for the OQ write-up
    assert group is not None

    if os.environ.get("ACRME_LIVE_ALLOW_WRITES") != "1" or etag is None:
        return
    with pytest.raises(Exception, match=r"412|Precondition"):
        client.capacity_reservation_groups.update(
            rg, name, {"tags": group.tags or {}}, headers={"If-Match": 'W/"stale-by-design"'}
        )
