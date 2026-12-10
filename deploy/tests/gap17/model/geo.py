"""Region geography and capacity RG naming (OQ-06, design §3, §6.3 ``rg-capacity-{geo}-{region}``).

Regions come from ``acrme_cost_model.catalogue`` (single source of truth). The catalogue splits the US into
``US`` and ``US3`` for DR pairing, but both sit in one data-residency boundary and share the ``us`` naming token
(``crg-us-cus-...``, ``rg-capacity-us-centralus``). That merge is an assumption to confirm with the owners.
"""

from __future__ import annotations

from typing import Final

from acrme_cost_model.catalogue import REGIONS_BY_ARM, Region

#: Catalogue geo -> (residency boundary, naming token).
_BOUNDARY: Final[dict[str, tuple[str, str]]] = {
    "US": ("US", "us"),
    "US3": ("US", "us"),
    "Europe": ("Europe", "eu"),
    "UK": ("UK", "uk"),
    "APAC": ("APAC", "apac"),
    "Middle East": ("Middle East", "me"),
}


class UnknownRegionError(KeyError):
    """The region is not in the CRG catalogue."""


def region(arm_name: str) -> Region:
    try:
        return REGIONS_BY_ARM[arm_name]
    except KeyError:
        raise UnknownRegionError(arm_name) from None


def residency_boundary(arm_name: str) -> str:
    return _BOUNDARY[region(arm_name).geo][0]


def geo_token(arm_name: str) -> str:
    return _BOUNDARY[region(arm_name).geo][1]


def is_cross_geo(home_region: str, failover_region: str) -> bool:
    """True when the failover CRG sits outside the home region's data-residency boundary."""
    return residency_boundary(home_region) != residency_boundary(failover_region)


def capacity_rg_name(failover_region: str) -> str:
    """The provider RG that hosts the failover region's shared-pool CRGs."""
    return f"rg-capacity-{geo_token(failover_region)}-{failover_region}"


def resource_group_of(arm_id: str) -> str:
    parts = arm_id.strip("/").split("/")
    lowered = [p.lower() for p in parts]
    try:
        return parts[lowered.index("resourcegroups") + 1]
    except (ValueError, IndexError):
        raise ValueError(f"not a resource-group-scoped ARM ID: {arm_id}") from None
