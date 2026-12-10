"""Shared fixtures: a tiny synthetic cost-model root (no real inventory data is ever used here)."""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

import pytest

COST_MODEL_DIR = Path(__file__).resolve().parents[1]
COMMITTED_PRICES = COST_MODEL_DIR / "output" / "azure_retail_prices.json"


def _ancestry(top: str) -> str:
    return json.dumps(
        [{"displayName": f"{top}-Child", "name": "mg-child"}, {"displayName": top, "name": "mg-top"}],
        separators=(",", ":"),
    )


# (sub name, sub id, top MG, region, sku, count)
SYNTHETIC_ROWS: tuple[tuple[str, str, str, str, str, int], ...] = (
    ("sub-by-prd-execml-01", "00000000-0000-0000-0000-000000000001", "Production", "eastus2", "Standard_D8ads_v5", 10),
    ("sub-by-prd-execml-01", "00000000-0000-0000-0000-000000000001", "Production", "westus3", "Standard_D4ads_v5", 4),
    ("sub-by-prd-network-01", "00000000-0000-0000-0000-000000000002", "Production", "uaenorth", "Standard_E8ads_v5", 3),
    (
        "sub-by-prd-mystery-01",
        "00000000-0000-0000-0000-000000000003",
        "Production",
        "westeurope",
        "Standard_E4ads_v5",
        7,
    ),
    ("sub-by-dev-planning-01", "00000000-0000-0000-0000-000000000004", "Development", "eastus2", "Standard_D8as_v5", 5),
    (
        "sub-by-np-planning-01",
        "00000000-0000-0000-0000-000000000005",
        "Non-Production",
        "eastus2",
        "Standard_D8as_v5",
        2,
    ),
    (
        "sub-by-prd-execml-01",
        "00000000-0000-0000-0000-000000000001",
        "Production",
        "brazilsouth",
        "Standard_D8ads_v5",
        9,
    ),
    ("sub-by-prd-execml-01", "00000000-0000-0000-0000-000000000001", "Production", "eastus2", "Standard_B2s", 6),
)

HIERARCHY_TEXT = """Tenant Root Group [root]
  Production [mg-prd-01]
    Prod-Child [mg-prd-child]
      Subscription: sub-by-prd-execml-01 [00000000-0000-0000-0000-000000000001]
      Subscription: sub-by-prd-network-01 [00000000-0000-0000-0000-000000000002]
      Subscription: sub-by-prd-mystery-01 [00000000-0000-0000-0000-000000000003]
  Development [mg-dev-01]
    Subscription: sub-by-dev-planning-01 [00000000-0000-0000-0000-000000000004]
  Non-Production [mg-np-01]
    Subscription: sub-by-np-planning-01 [00000000-0000-0000-0000-000000000005]
"""


@pytest.fixture
def synthetic_root(tmp_path: Path) -> Path:
    """A cost-model root with synthetic inventory, hierarchy and the committed (public) price cache."""
    data = tmp_path / "data"
    output = tmp_path / "output"
    data.mkdir()
    output.mkdir()
    with (data / "azure-vm-sku-by-subscription.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "region",
                "subscription_id",
                "subscription_name",
                "management_group_ancestry",
                "resource_environment_tag",
                "subscription_environment_tag",
                "resource_type",
                "vm_sku",
                "resource_count",
                "vm_count_or_vmss_desired_capacity",
            ]
        )
        for name, sub_id, top, region, sku, count in SYNTHETIC_ROWS:
            writer.writerow([region, sub_id, name, _ancestry(top), "", "", "VM", sku, count, count])
    (data / "azure-management-group-hierarchy.txt").write_text(HIERARCHY_TEXT, encoding="utf-8")
    shutil.copy(COMMITTED_PRICES, output / "azure_retail_prices.json")
    return tmp_path
