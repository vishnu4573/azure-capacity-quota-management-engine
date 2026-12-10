"""Static reference data for the CRG cost model: regions, DR pairing, SKUs and domain groups.

This module is the single source of truth for catalogue data that the scripts previously duplicated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

CrgType = Literal["prod", "drfloor", "nonprod"]
CRG_TYPES: Final[tuple[CrgType, ...]] = ("prod", "drfloor", "nonprod")


@dataclass(frozen=True, slots=True)
class Region:
    """An in-scope Azure region in the CRG catalogue."""

    geo: str
    geo_code: str
    arm: str
    display: str
    shortcode: str


@dataclass(frozen=True, slots=True)
class DrPair:
    """One row of the explicit DR pairing table (home region fails over to failover region)."""

    geo: str
    home: str
    failover: str
    notes: str


@dataclass(frozen=True, slots=True)
class SkuSpec:
    """Specification row for a Wave 1 SKU."""

    sku: str
    family: str
    vcpu: int
    ram_gib: int
    temp_disk: str
    workload_class: str
    priority: str


WAVE1_SKUS: Final[tuple[str, ...]] = (
    "Standard_D8ads_v5",
    "Standard_D4ads_v5",
    "Standard_E8ads_v5",
    "Standard_E4ads_v5",
    "Standard_D8as_v5",
)
WAVE1_MAP: Final[dict[str, str]] = {s.lower(): s for s in WAVE1_SKUS}

#: SKUs fetched from the Azure Retail Prices API (Wave 1 plus the GPU SKU tracked for Phase 4).
PRICED_SKUS: Final[tuple[str, ...]] = (*WAVE1_SKUS, "Standard_NC40ads_H100_v5")

SKU_META: Final[tuple[SkuSpec, ...]] = (
    SkuSpec("Standard_D8ads_v5", "DADSv5", 8, 32, "Yes (NVMe)", "General compute", "P1 (Highest)"),
    SkuSpec("Standard_D4ads_v5", "DADSv5", 4, 16, "Yes (NVMe)", "General compute (smaller)", "P1"),
    SkuSpec("Standard_E8ads_v5", "EADSv5", 8, 64, "Yes (NVMe)", "Memory-optimised", "P2"),
    SkuSpec("Standard_E4ads_v5", "EADSv5", 4, 32, "Yes (NVMe)", "Memory-optimised (smaller)", "P2"),
    SkuSpec("Standard_D8as_v5", "DASv5", 8, 32, "No", "General compute (alt)", "P3"),
)

REGION_CATALOGUE: Final[tuple[Region, ...]] = (
    Region("US", "us", "eastus2", "East US 2", "eus2"),
    Region("US", "us", "westus3", "West US 3", "wus3"),
    Region("US3", "us3", "eastus", "East US", "eus"),
    Region("US3", "us3", "centralus", "Central US", "cus"),
    Region("US3", "us3", "southcentralus", "South Central US", "scus"),
    Region("Europe", "eu", "westeurope", "West Europe", "weu"),
    Region("Europe", "eu", "northeurope", "North Europe", "neu"),
    Region("Europe", "eu", "switzerlandnorth", "Switzerland North", "swn"),
    Region("UK", "uk", "uksouth", "UK South", "uks"),
    Region("UK", "uk", "ukwest", "UK West", "ukw"),
    Region("APAC", "apac", "australiaeast", "Australia East", "aue"),
    Region("APAC", "apac", "australiasoutheast", "Australia Southeast", "ause"),
    Region("APAC", "apac", "southeastasia", "Southeast Asia", "sea"),
    Region("APAC", "apac", "eastasia", "East Asia", "ea"),
    Region("Middle East", "me", "uaenorth", "UAE North", "uaen"),
)
REGIONS_BY_ARM: Final[dict[str, Region]] = {r.arm: r for r in REGION_CATALOGUE}
IN_SCOPE_REGIONS: Final[tuple[str, ...]] = tuple(r.arm for r in REGION_CATALOGUE)
GEOS: Final[tuple[str, ...]] = ("US", "US3", "Europe", "UK", "APAC", "Middle East")

#: failover region -> home regions whose Prod reservation it backs.
DR_BACKS: Final[dict[str, tuple[str, ...]]] = {
    "eastus2": ("westus3",),
    "westus3": ("eastus2",),
    "eastus": ("southcentralus",),
    "centralus": (),  # 3rd US3 region; its Prod is backed in southcentralus
    "southcentralus": ("eastus", "centralus"),
    "westeurope": ("northeurope",),
    "northeurope": ("westeurope",),
    "switzerlandnorth": ("uaenorth",),  # ME cross-geo DR-floor
    "uksouth": ("ukwest",),
    "ukwest": ("uksouth",),
    "australiaeast": ("australiasoutheast",),
    "australiasoutheast": ("australiaeast",),
    "southeastasia": ("eastasia",),
    "eastasia": ("southeastasia",),
    "uaenorth": (),  # DR-floor lives in Switzerland North
}

DR_PAIR_ROWS: Final[tuple[DrPair, ...]] = (
    DrPair("US", "eastus2", "westus3", "US bidirectional pair (East US 2 -> West US 3)"),
    DrPair("US", "westus3", "eastus2", "US bidirectional pair (West US 3 -> East US 2)"),
    DrPair("US3", "eastus", "southcentralus", "US3 primary pair (East US -> South Central US)"),
    DrPair("US3", "southcentralus", "eastus", "US3 primary pair (South Central US -> East US)"),
    DrPair("US3", "centralus", "southcentralus", "US3 3rd region (Central US Prod backed in South Central US)"),
    DrPair("Europe", "westeurope", "northeurope", "Europe bidirectional pair (West Europe -> North Europe)"),
    DrPair("Europe", "northeurope", "westeurope", "Europe bidirectional pair (North Europe -> West Europe)"),
    DrPair("UK", "uksouth", "ukwest", "UK bidirectional pair (UK South -> UK West)"),
    DrPair("UK", "ukwest", "uksouth", "UK bidirectional pair (UK West -> UK South)"),
    DrPair("APAC", "australiaeast", "australiasoutheast", "APAC-AU pair (Australia East -> Australia Southeast)"),
    DrPair("APAC", "australiasoutheast", "australiaeast", "APAC-AU pair (Australia Southeast -> Australia East)"),
    DrPair("APAC", "southeastasia", "eastasia", "APAC-SEA pair (Southeast Asia -> East Asia)"),
    DrPair("APAC", "eastasia", "southeastasia", "APAC-SEA pair (East Asia -> Southeast Asia)"),
    DrPair(
        "Middle East", "uaenorth", "switzerlandnorth", "ME cross-geo DR (UAE North -> Switzerland North, tagged ME)"
    ),
)

CANONICAL_DOMAINS: Final[tuple[str, ...]] = (
    "scpo",
    "catman",
    "oby",
    "wms",
    "commerce",
    "tms",
    "pexos",
    "pfnd",
    "pdc",
    "ux",
    "devx",
    "genai",
    "execml",
    "panalytics",
    "wfm",
    "planning",
    "returns",
    "e2efnd",
)
PLATFORM_DOMAIN: Final[str] = "platform"
ALL_DOMAINS: Final[tuple[str, ...]] = (*CANONICAL_DOMAINS, PLATFORM_DOMAIN)

TOP_MANAGEMENT_GROUPS: Final[tuple[str, ...]] = ("Production", "Development", "Non-Production")
PRODUCTION_MG: Final[str] = "Production"

#: Cost attribution: the Switzerland North DR-floor backs UAE North and is attributed to Middle East.
ME_CROSS_GEO_DR_REGION: Final[str] = "switzerlandnorth"
ME_GEO: Final[str] = "Middle East"


def attribution_geo(region: Region, crg_type: CrgType) -> str:
    """Return the geography a CRG's cost is attributed to (architecture section 10.1)."""
    if region.arm == ME_CROSS_GEO_DR_REGION and crg_type == "drfloor":
        return ME_GEO
    return region.geo


def validate_catalogue() -> None:
    """Raise ValueError if the static catalogue is internally inconsistent."""
    if set(DR_BACKS) != set(IN_SCOPE_REGIONS):
        raise ValueError("DR_BACKS keys must equal the in-scope region set")
    for failover, homes in DR_BACKS.items():
        unknown = [h for h in homes if h not in REGIONS_BY_ARM]
        if unknown:
            raise ValueError(f"DR_BACKS[{failover}] references unknown regions: {unknown}")
    for pair in DR_PAIR_ROWS:
        if pair.home not in REGIONS_BY_ARM or pair.failover not in REGIONS_BY_ARM:
            raise ValueError(f"DR pair references unknown region: {pair}")
    if {r.geo for r in REGION_CATALOGUE} != set(GEOS):
        raise ValueError("GEOS must list exactly the geographies used by REGION_CATALOGUE")
    if tuple(s.sku for s in SKU_META) != WAVE1_SKUS:
        raise ValueError("SKU_META must list WAVE1_SKUS in the same order")
