"""Reservation sizing and cost arithmetic (independent of the workbook formulas, used for tie-outs).

The multipliers are model inputs, not policy: the architecture states no fixed DR percentage. The
defaults reproduce the committed model; override them per run to model other scenarios.
"""

from __future__ import annotations

import math
from collections.abc import Hashable, Iterable, Mapping
from dataclasses import dataclass
from typing import TypeVar

from acrme_cost_model.catalogue import DR_BACKS

K = TypeVar("K", bound=Hashable)
PriceTable = Mapping[str, Mapping[str, Mapping[str, object]]]


@dataclass(frozen=True, slots=True)
class SizingAssumptions:
    """Model inputs written to Summary!C5:C10 of the workbook."""

    prod_headroom: float = 1.20
    drfloor_multiplier: float = 1.00
    nonprod_headroom: float = 1.10
    hours_per_month: int = 730
    ordinal_consumer_threshold: int = 90
    domain_group_ceiling: int = 18

    def validate(self) -> None:
        """Raise ValueError for values that cannot produce a meaningful model."""
        for name in ("prod_headroom", "drfloor_multiplier", "nonprod_headroom"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be >= 0")
        if self.hours_per_month <= 0:
            raise ValueError("hours_per_month must be > 0")
        if not 1 <= self.ordinal_consumer_threshold <= 100:
            raise ValueError("ordinal_consumer_threshold must be within 1..100 (Azure sharing limit)")
        if self.domain_group_ceiling <= 0:
            raise ValueError("domain_group_ceiling must be > 0")


def reserve(current: int, multiplier: float) -> int:
    """Reserved slots for ``current`` VMs: ROUNDUP(current * multiplier, 0), zero stays zero.

    The product is rounded to 9 decimals before ``ceil`` so binary floating-point noise
    (e.g. ``100 * 1.1 == 110.00000000000001``) does not add a slot that Excel's ROUNDUP would not.
    """
    if current < 0:
        raise ValueError("current VM count must be >= 0")
    return math.ceil(round(current * multiplier, 9)) if current > 0 else 0


def dr_reserved(prod_reserved_by_region: Mapping[str, int], failover_region: str, multiplier: float = 1.0) -> int:
    """DR-floor slots in ``failover_region``: ROUNDUP(sum of Prod reserved in the backed home regions * multiplier)."""
    return reserve(sum(prod_reserved_by_region.get(home, 0) for home in DR_BACKS[failover_region]), multiplier)


def hourly_rate(prices: PriceTable, sku: str, region: str) -> float:
    """Return the retail hourly rate for ``sku`` in ``region``; KeyError with context if missing."""
    try:
        value = prices[sku][region]["retailPrice"]
    except KeyError as exc:
        raise KeyError(f"no retail price for sku={sku} region={region}") from exc
    if not isinstance(value, (int, float)):
        raise TypeError(f"retailPrice for sku={sku} region={region} is not numeric: {value!r}")
    return float(value)


def monthly_cost(slots: int, rate: float, hours_per_month: int) -> float:
    """Monthly cost of ``slots`` reserved VMs at ``rate`` USD/hour."""
    return slots * rate * hours_per_month


def sum_values(values: Iterable[int]) -> int:
    """Typed integer sum helper."""
    return sum(values)


def add_count(target: dict[K, int], key: K, value: int) -> None:
    """Accumulate ``value`` into ``target[key]``."""
    target[key] = target.get(key, 0) + value
