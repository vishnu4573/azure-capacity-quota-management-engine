"""Load and normalise the VM inventory export and the retail price cache."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

import pandas as pd

from acrme_cost_model.catalogue import IN_SCOPE_REGIONS, WAVE1_MAP, WAVE1_SKUS
from acrme_cost_model.classifier import top_mg_from_ancestry

REQUIRED_COLUMNS: Final[frozenset[str]] = frozenset(
    {
        "region",
        "subscription_id",
        "subscription_name",
        "management_group_ancestry",
        "resource_type",
        "vm_sku",
        "resource_count",
        "vm_count_or_vmss_desired_capacity",
    }
)
GPU_SKU_PATTERN: Final[str] = r"^Standard_N[CDV]"
VM_COUNT: Final[str] = "vm_count_or_vmss_desired_capacity"


class InputSchemaError(ValueError):
    """An input file does not have the expected shape."""


def normalise_inventory(df: pd.DataFrame) -> pd.DataFrame:
    """Add derived columns: top_mg, region_norm, sku_norm, is_wave1, is_gpu, sub_id_lower."""
    missing = REQUIRED_COLUMNS - set(df.columns)
    if missing:
        raise InputSchemaError(f"inventory CSV missing columns: {sorted(missing)}")
    out = df.copy()
    out["top_mg"] = out["management_group_ancestry"].apply(top_mg_from_ancestry)
    out["region_norm"] = out["region"].str.lower().str.strip()
    lowered = out["vm_sku"].str.lower()
    out["sku_norm"] = lowered.map(WAVE1_MAP).fillna(out["vm_sku"])
    out["is_wave1"] = lowered.isin(list(WAVE1_MAP.keys()))
    out["is_gpu"] = out["vm_sku"].str.match(GPU_SKU_PATTERN, case=False, na=False)
    out["sub_id_lower"] = out["subscription_id"].str.lower()
    return out


def load_inventory(path: Path) -> pd.DataFrame:
    """Read and normalise ``azure-vm-sku-by-subscription.csv``."""
    return normalise_inventory(pd.read_csv(path))


def load_prices(path: Path) -> dict[str, Any]:
    """Load the retail price cache and check every Wave 1 SKU has every in-scope region."""
    with path.open("r", encoding="utf-8") as handle:
        prices: dict[str, Any] = json.load(handle)
    gaps = {sku: [r for r in IN_SCOPE_REGIONS if r not in prices.get(sku, {})] for sku in WAVE1_SKUS}
    gaps = {k: v for k, v in gaps.items() if v}
    if gaps:
        raise InputSchemaError(f"price cache missing Wave 1 regions: {gaps}")
    return prices


def write_json(path: Path, payload: Any) -> None:
    """Write JSON atomically (temp file + replace) so a failed run never leaves a partial file."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
    tmp.replace(path)


def write_text(path: Path, text: str) -> None:
    """Write text atomically."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
