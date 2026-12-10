"""Unit tests for the catalogue, classifier, hierarchy parser and sizing rules."""

from __future__ import annotations

import pytest

from acrme_cost_model.catalogue import (
    DR_BACKS,
    IN_SCOPE_REGIONS,
    REGIONS_BY_ARM,
    attribution_geo,
    validate_catalogue,
)
from acrme_cost_model.classifier import classify_subscription, top_mg_from_ancestry
from acrme_cost_model.hierarchy import parse_hierarchy_lines
from acrme_cost_model.sizing import SizingAssumptions, dr_reserved, hourly_rate, monthly_cost, reserve
from tests.conftest import HIERARCHY_TEXT


def test_catalogue_is_consistent() -> None:
    validate_catalogue()
    assert len(IN_SCOPE_REGIONS) == 15


def test_no_region_is_tied_to_one_environment() -> None:
    # Every in-scope region can host every CRG type: the catalogue carries no environment field.
    for region in REGIONS_BY_ARM.values():
        assert not hasattr(region, "environment")


@pytest.mark.parametrize(
    ("arm", "crg_type", "geo"),
    [
        ("switzerlandnorth", "drfloor", "Middle East"),
        ("switzerlandnorth", "prod", "Europe"),
        ("eastus2", "drfloor", "US"),
    ],
)
def test_attribution_geo(arm: str, crg_type: str, geo: str) -> None:
    assert attribution_geo(REGIONS_BY_ARM[arm], crg_type) == geo  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("name", "domain", "method", "detailed"),
    [
        ("sub-by-prd-execml-01", "execml", "parsed", "parsed"),
        ("sub-by-prd-exec-ml-01", "execml", "fuzzy", "fuzzy"),
        ("sub-by-prd-network-01", "platform", "parsed", "parsed (platform)"),
        ("sub-by-prd-mystery-01", "platform", "defaulted", "defaulted"),
    ],
)
def test_classifier(name: str, domain: str, method: str, detailed: str) -> None:
    result = classify_subscription(name)
    assert (result.domain, result.method, result.detailed_method) == (domain, method, detailed)


def test_top_mg_from_ancestry() -> None:
    assert top_mg_from_ancestry('[{"displayName":"Production","name":"x"}]') == "Production"
    assert top_mg_from_ancestry("[]") == "Unknown"


def test_parse_hierarchy_uses_top_level_mg() -> None:
    subs = parse_hierarchy_lines(HIERARCHY_TEXT.splitlines())
    assert [s.management_group for s in subs] == [
        "Production",
        "Production",
        "Production",
        "Development",
        "Non-Production",
    ]
    assert subs[0].subscription_id == "00000000-0000-0000-0000-000000000001"
    assert subs[1].detailed_method == "parsed (platform)"


@pytest.mark.parametrize(("current", "mult", "expected"), [(0, 1.2, 0), (10, 1.2, 12), (7, 1.1, 8), (5, 1.0, 5)])
def test_reserve_rounds_up(current: int, mult: float, expected: int) -> None:
    assert reserve(current, mult) == expected


def test_reserve_rejects_negative() -> None:
    with pytest.raises(ValueError, match=">= 0"):
        reserve(-1, 1.0)


def test_dr_reserved_sums_backed_home_regions() -> None:
    prod = {"eastus": 4, "centralus": 6, "eastus2": 9}
    assert dr_reserved(prod, "southcentralus") == 10
    assert dr_reserved(prod, "centralus") == 0
    assert dr_reserved(prod, "southcentralus", 0.55) == 6  # ROUNDUP(10 * 0.55)


def test_reserve_ignores_float_noise_like_excel_roundup() -> None:
    # 100 * 1.1 == 110.00000000000001 in binary floating point; Excel ROUNDUP gives 110.
    assert reserve(100, 1.1) == 110
    assert reserve(50, 1.1) == 55
    assert reserve(101, 1.1) == 112
    assert set(DR_BACKS) == set(IN_SCOPE_REGIONS)


def test_assumptions_validate() -> None:
    SizingAssumptions().validate()
    with pytest.raises(ValueError, match="drfloor_multiplier"):
        SizingAssumptions(drfloor_multiplier=-0.1).validate()
    with pytest.raises(ValueError, match=r"1\.\.100"):
        SizingAssumptions(ordinal_consumer_threshold=101).validate()


def test_hourly_rate_and_cost() -> None:
    prices = {"Standard_D4ads_v5": {"eastus2": {"retailPrice": 0.2}}}
    assert hourly_rate(prices, "Standard_D4ads_v5", "eastus2") == 0.2
    assert monthly_cost(10, 0.2, 730) == pytest.approx(1460.0)
    with pytest.raises(KeyError, match="westus3"):
        hourly_rate(prices, "Standard_D4ads_v5", "westus3")
