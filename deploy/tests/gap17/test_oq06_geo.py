"""OQ-06: 2-region geos and Middle East cross-geo DR (design §13, GAP-05; architecture §10.1).

The catalogue (``acrme_cost_model.catalogue``) resolves the capacity RG from the failover region, so a cross-geo
failover CRG is "the same flow with a different geo in the RG name". Cross-geo registrations log
``CrossGeoRegistration`` at INFO and set ``DataResidencyApprovalRequired=True``; they never block.

Note: the catalogue's only Middle East region is ``uaenorth``; ``saudiarabiacentral`` is not catalogued, so the
cross-geo case uses ``uaenorth -> switzerlandnorth`` (ME_CROSS_GEO_DR_REGION).
"""

from __future__ import annotations

import logging
from collections import defaultdict

import jsonschema
import pytest
from acrme_cost_model.catalogue import ME_CROSS_GEO_DR_REGION, REGIONS_BY_ARM

from .helpers import CRG_ID, Harness, Obj, crg_id_for, log_events, make_cr, make_spec, phase_of
from .model import admission, geo
from .model.phases import Phase
from .model.reconciler import DATA_RESIDENCY_CONDITION, Registration


def _two_region_pairs() -> list[tuple[str, str]]:
    by_geo: dict[str, list[str]] = defaultdict(list)
    for arm, region in REGIONS_BY_ARM.items():
        by_geo[region.geo].append(arm)
    return [(a, b) for regions in by_geo.values() if len(regions) == 2 for a, b in (regions, regions[::-1])]


def _spec_for(home: str, failover: str, *, crg_type: str = "shared", domain: str = "wms") -> Obj:
    token = geo.geo_token(failover)
    short = REGIONS_BY_ARM[failover].shortcode
    crg = crg_id_for(failover, geo.capacity_rg_name(failover), f"crg-{token}-{short}-{crg_type}-{domain}")
    return make_spec(homeRegion=home, failoverRegion=failover, sharedPoolCrgId=crg, domainGroup=domain)


def test_failover_different_from_home_is_accepted(harness: Harness, registration: Registration) -> None:
    assert admission.validate(registration.obj).allowed

    harness.reconciler.run_pending(registration)

    assert registration.phase is Phase.RBAC_GRANTED
    assert DATA_RESIDENCY_CONDITION not in registration.conditions


def test_failover_equal_to_home_is_rejected_vr04(harness: Harness) -> None:
    cr = make_cr(make_spec(homeRegion="centralus", failoverRegion="centralus"))

    verdict = admission.validate(cr)
    assert (verdict.allowed, verdict.rule) == (False, "VR-04")
    assert verdict.message.startswith("VR-04")

    reg = Registration(cr)
    harness.reconciler.run_pending(reg)
    assert reg.phase is Phase.BLOCKED
    assert reg.conditions["Ready"].reason == "VR-04"
    assert harness.rbac_client.calls == []


def test_cross_geo_me_to_switzerlandnorth_flags_residency_but_does_not_block(
    harness: Harness, caplog: pytest.LogCaptureFixture, crd_version_schema: Obj
) -> None:
    caplog.set_level(logging.INFO, logger="acrme.gap17")
    home, failover = "uaenorth", ME_CROSS_GEO_DR_REGION
    assert failover == "switzerlandnorth"
    reg = Registration(make_cr(_spec_for(home, failover, crg_type="drfloor", domain="genai")))

    harness.reconciler.run_pending(reg)

    assert reg.phase is Phase.RBAC_GRANTED
    cond = reg.conditions[DATA_RESIDENCY_CONDITION]
    assert (cond.status, cond.reason) == ("True", "CrossGeoFailoverCrg")
    ((level, payload),) = log_events(caplog.records, "CrossGeoRegistration")
    assert level == logging.INFO
    assert (payload["home_boundary"], payload["failover_boundary"]) == ("Middle East", "Europe")
    assert payload["correlation_id"] == reg.correlation_id

    harness.reconciler.run_share(reg)  # the flag never stops the flow
    assert phase_of(reg) is Phase.SHARED
    jsonschema.validate(reg.status(), crd_version_schema["properties"]["status"])


@pytest.mark.parametrize(("home", "failover"), _two_region_pairs())
def test_two_region_geo_is_a_standard_registration(home: str, failover: str, harness: Harness) -> None:
    assert not geo.is_cross_geo(home, failover)
    reg = Registration(make_cr(_spec_for(home, failover)))

    harness.reconciler.run_pending(reg)

    assert reg.phase is Phase.RBAC_GRANTED
    assert DATA_RESIDENCY_CONDITION not in reg.conditions


@pytest.mark.parametrize(
    ("failover", "expected"),
    [
        ("switzerlandnorth", "rg-capacity-eu-switzerlandnorth"),
        ("centralus", "rg-capacity-us-centralus"),
        ("ukwest", "rg-capacity-uk-ukwest"),
        ("uaenorth", "rg-capacity-me-uaenorth"),
    ],
)
def test_capacity_rg_name_uses_failover_geo(failover: str, expected: str, harness: Harness) -> None:
    assert geo.capacity_rg_name(failover) == expected
    if failover == "centralus":
        assert geo.resource_group_of(CRG_ID) == expected

    # The same CRG placed in an RG with the wrong geo token is a VR-02 block.
    wrong = expected.replace(f"-{geo.geo_token(failover)}-", "-xx-")
    spec = make_spec(homeRegion="eastus2", failoverRegion=failover, sharedPoolCrgId=crg_id_for(failover, wrong))
    reg = Registration(make_cr(spec))
    harness.reconciler.run_pending(reg)
    assert reg.phase is Phase.BLOCKED
    assert reg.conditions["Ready"].reason == "VR-02"
