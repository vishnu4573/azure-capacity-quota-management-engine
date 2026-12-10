"""Azure Retail Prices API client (public, unauthenticated) and price-record selection.

Rule 1 note: this is a read-only call to a public pricing endpoint; there is no Kubernetes CRD or
Azure resource that serves retail prices, so a REST call is the only option.
Rule 2 note: an agent performing a live refresh must use the Azure MCP ``pricing`` tool and write
its result to ``output/azure_retail_prices.json``; this client is for humans and CI.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Final

from acrme_cost_model.catalogue import IN_SCOPE_REGIONS, PRICED_SKUS
from acrme_cost_model.retry import RetryPolicy, call_with_retry

API_BASE: Final[str] = "https://prices.azure.com/api/retail/prices"
#: Pinned Retail Prices API version (Rule 11).
API_VERSION: Final[str] = "2023-01-01-preview"
USER_AGENT: Final[str] = "ACRME-Cost-Model/1.0"
REQUEST_TIMEOUT_S: Final[float] = 30.0
MAX_PAGES: Final[int] = 200

PriceRecord = dict[str, Any]
Fetcher = Callable[[str], Mapping[str, Any]]


def sku_query_url(sku: str) -> str:
    """First-page URL for all consumption meters of ``sku``."""
    flt = f"serviceName eq 'Virtual Machines' and priceType eq 'Consumption' and armSkuName eq '{sku}'"
    return f"{API_BASE}?api-version={API_VERSION}&$filter=" + urllib.parse.quote(flt)


def http_get_json(
    url: str, policy: RetryPolicy, on_retry: Callable[[int, float, BaseException], None]
) -> Mapping[str, Any]:
    """GET ``url`` and decode JSON, retrying transient failures with bounded backoff + jitter."""

    def _once() -> Mapping[str, Any]:
        if not url.startswith("https://"):
            raise ValueError(f"refusing non-https URL: {url}")
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310 - https enforced above
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_S) as resp:  # noqa: S310 - https enforced above
            data: Mapping[str, Any] = json.loads(resp.read().decode("utf-8"))
            return data

    return call_with_retry(_once, policy, on_retry=on_retry)


def fetch_items(sku: str, fetch: Fetcher) -> list[Mapping[str, Any]]:
    """Follow NextPageLink pagination for ``sku`` (bounded by MAX_PAGES)."""
    url: str | None = sku_query_url(sku)
    items: list[Mapping[str, Any]] = []
    pages = 0
    while url:
        pages += 1
        if pages > MAX_PAGES:
            raise RuntimeError(f"pagination for {sku} exceeded {MAX_PAGES} pages")
        data = fetch(url)
        items.extend(data.get("Items", []))
        next_link = data.get("NextPageLink")
        url = str(next_link) if next_link else None
    return items


def is_linux_payg_hourly_usd(item: Mapping[str, Any]) -> bool:
    """True for Linux pay-as-you-go, non-Spot/Low-Priority, USD, per-hour VM meters."""
    pname = str(item.get("productName", ""))
    sname = str(item.get("skuName", ""))
    mname = str(item.get("meterName", ""))
    if not pname.startswith("Virtual Machines "):
        return False
    if "Windows" in pname or "Cloud Services" in pname:
        return False
    if any(tag in field for tag in ("Spot", "Low Priority") for field in (sname, mname)):
        return False
    return item.get("currencyCode") == "USD" and item.get("unitOfMeasure") == "1 Hour"


def select_prices(
    items: Iterable[Mapping[str, Any]], regions: Iterable[str] = IN_SCOPE_REGIONS
) -> dict[str, PriceRecord]:
    """Keep the lowest-priced qualifying record per in-scope region."""
    wanted = set(regions)
    chosen: dict[str, PriceRecord] = {}
    for item in items:
        reg = str(item.get("armRegionName", "")).lower()
        if reg not in wanted or not is_linux_payg_hourly_usd(item):
            continue
        price = item.get("retailPrice", 999999)
        if reg not in chosen or price < chosen[reg]["retailPrice"]:
            chosen[reg] = {
                "retailPrice": item.get("retailPrice"),
                "productName": item.get("productName", ""),
                "skuName": item.get("skuName", ""),
                "meterName": item.get("meterName", ""),
                "meterId": item.get("meterId"),
                "effectiveStartDate": item.get("effectiveStartDate"),
            }
    return chosen


def fetch_all_prices(fetch: Fetcher, skus: Iterable[str] = PRICED_SKUS) -> dict[str, dict[str, PriceRecord]]:
    """Fetch and select prices for every SKU."""
    return {sku: select_prices(fetch_items(sku, fetch)) for sku in skus}


def missing_regions(prices: Mapping[str, Mapping[str, Any]], skus: Iterable[str] = PRICED_SKUS) -> dict[str, list[str]]:
    """SKU -> in-scope regions with no price (empty dict when complete)."""
    gaps: dict[str, list[str]] = {}
    for sku in skus:
        absent = [r for r in IN_SCOPE_REGIONS if r not in prices.get(sku, {})]
        if absent:
            gaps[sku] = absent
    return gaps
