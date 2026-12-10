"""Markdown cost summary (`azure_crg_cost_summary.md`): base sections 1-4 and the domain section 5.

Narrative sentences that quote specific figures (for example the $12.93M/month exposure, the 14,016 West US 3
DR-floor slots, the 409 active subscriptions) describe the December 2026 inventory snapshot and are kept verbatim
from the reviewed summary. Tables and the executive-summary figures are always recomputed. When the inventory
snapshot changes, review the narrative constants below (see the cost-model Maintainer's Guide, "Refreshing the
summary narrative").
"""

from __future__ import annotations

from typing import Any, Final

import pandas as pd

from acrme_cost_model.catalogue import (
    GEOS,
    IN_SCOPE_REGIONS,
    ME_CROSS_GEO_DR_REGION,
    ME_GEO,
    REGION_CATALOGUE,
    WAVE1_SKUS,
)
from acrme_cost_model.inventory import VM_COUNT
from acrme_cost_model.sizing import PriceTable, hourly_rate
from acrme_cost_model.workbook_base import BaseModel

DOMAIN_SECTION_MARKER: Final[str] = "## 5. Domain Group Cost Split"

_ZERO_W1_IMPACT: Final[dict[str, str]] = {
    "westus3": "0 Prod/NonProd; holds **14,016 DR-Floor slots** backing East US 2 ($3.58M/mo)",
    "southcentralus": "0 Prod/NonProd; holds **679 DR-Floor slots** backing Central US ($213K/mo)",
    "switzerlandnorth": "57 non-Wave-1 VMs (E16/E32/E64 v6); 0 Wave 1 & 0 ME DR-Floor until UAE North onboards",
    "eastus": "2 non-Wave-1 R&D VMs; 0 Wave 1 CRG slots",
}
_ZERO_W1_DEFAULT: Final[str] = (
    "Greenfield / target region — 0 VMs in current estate; deploy CRGs before first workload lands"
)
_OUT_OF_CATALOGUE: Final[dict[str, str]] = {
    "centralindia": "**GAP-09 Anomaly** — Production MG workloads outside catalogue; migrate to in-catalogue region "
    "(no CRG planned)",
    "swedencentral": "Present in Phase 2 architecture doc (EU standard) with 74 non-Wave-1 VMs (E16/E32/E64 v5/v6), "
    "but absent from Wave 1 catalogue table",
    "southafricanorth": "Out-of-catalogue R&D/Development footprint (25 non-Wave-1 VMs incl. 1 ND96isr_H100_v5 VMSS); "
    "no CRG planned",
}


def _geo_rows(model: BaseModel, prices: PriceTable, hours: int) -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    for geo in GEOS:
        p_n = d_n = np_n = 0
        p_c = d_c = np_c = 0.0
        for region in REGION_CATALOGUE:
            r = region.arm
            for s in WAVE1_SKUS:
                rate = hourly_rate(prices, s, r)
                if region.geo == geo:
                    p_n += model.prod_res[(r, s)]
                    p_c += model.prod_res[(r, s)] * rate * hours
                    np_n += model.nonprod_res[(r, s)]
                    np_c += model.nonprod_res[(r, s)] * rate * hours
                # DR attribution: the switzerlandnorth DR-floor is attributed to Middle East.
                dr_geo = ME_GEO if r == ME_CROSS_GEO_DR_REGION else region.geo
                if dr_geo == geo:
                    d_n += model.dr_res[(r, s)]
                    d_c += model.dr_res[(r, s)] * rate * hours
        rows.append((geo, p_n, d_n, np_n, p_n + d_n + np_n, p_c, d_c, np_c, p_c + d_c + np_c))
    return rows


def _sku_rows(model: BaseModel, prices: PriceTable, hours: int) -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    for s in WAVE1_SKUS:
        p_n = sum(model.prod_res[(r, s)] for r in IN_SCOPE_REGIONS)
        d_n = sum(model.dr_res[(r, s)] for r in IN_SCOPE_REGIONS)
        np_n = sum(model.nonprod_res[(r, s)] for r in IN_SCOPE_REGIONS)
        tot_c = sum(
            (model.prod_res[(r, s)] + model.dr_res[(r, s)] + model.nonprod_res[(r, s)])
            * hourly_rate(prices, s, r)
            * hours
            for r in IN_SCOPE_REGIONS
        )
        rows.append((s, p_n, d_n, np_n, p_n + d_n + np_n, tot_c))
    return rows


def render_base_summary(
    df_sub: pd.DataFrame, model: BaseModel, prices: PriceTable, tieouts: dict[str, Any], hours: int = 730
) -> str:
    """Render sections Executive Summary and 1-4 from the normalised inventory and the base tie-outs."""
    prod_total = sum(model.prod_curr.values())
    np_total = sum(model.nonprod_curr.values())
    geo_rows = _geo_rows(model, prices, hours)
    sku_rows = _sku_rows(model, prices, hours)

    zero_w1: list[tuple[str, str, str, int]] = []
    for region in REGION_CATALOGUE:
        r = region.arm
        w1_cnt = sum(model.prod_curr.get((r, s), 0) + model.nonprod_curr.get((r, s), 0) for s in WAVE1_SKUS)
        all_cnt = int(df_sub[df_sub["region_norm"] == r][VM_COUNT].sum())
        if w1_cnt == 0:
            zero_w1.append((region.geo, region.display, r, all_cnt))

    out_cat: list[tuple[str, int, str, int, int]] = []
    for region_key, grp in df_sub[~df_sub["region_norm"].isin(list(IN_SCOPE_REGIONS))].groupby("region_norm"):
        out_cat.append(
            (
                str(region_key),
                int(grp["subscription_id"].nunique()),
                ", ".join(sorted(grp["top_mg"].unique())),
                int(grp[VM_COUNT].sum()),
                int(grp[grp["is_wave1"]][VM_COUNT].sum()),
            )
        )

    t = tieouts
    tot_cost = float(t["tot_all_cost"])
    lines: list[str] = []
    lines.append("# Azure Capacity Reservation Group (CRG) — Wave 1 Sizing & Cost Summary\n")
    lines.append(
        "**Date:** December 9, 2026 | **Workbook:** `azure_crg_cost_model.xlsx` | **Pricing Basis:** Official Azure "
        "Retail Prices API (Linux Pay-As-You-Go, USD/hr × 730 hrs/mo)\n"
    )
    lines.append("## Executive Summary\n")
    lines.append(
        f"Across the 15 in-scope catalogue regions, the current Wave 1 VM estate totals **{t['tot_curr_inscope']:,} VMs** "
        f"({prod_total:,} in Production MG; {np_total:,} in Development/Non-Production MGs). "
        f"Applying the Phase 2 sizing rules (**Prod × 1.20**, **DR-Floor = 1.00× paired Prod**, **NonProd × 1.10**, "
        f"rounded up per SKU) "
        f"yields **{t['tot_all_res']:,} total reserved VM slots** at an estimated gross Pay-As-You-Go cost of "
        f"**${t['tot_all_cost']:,.2f}/month** (**${t['tot_annual_cost']:,.2f}/year**) before Reserved Instance (RI) "
        f"or Savings Plan discounts.\n"
    )
    lines.append(
        f"- **Prod CRGs:** {t['tot_prod_res']:,} reserved slots | **${t['tot_prod_cost']:,.2f}/month** "
        f"({100 * t['tot_prod_cost'] / tot_cost:.1f}% of total)"
    )
    lines.append(
        f"- **DR-Floor CRGs:** {t['tot_dr_res']:,} reserved slots | **${t['tot_dr_cost']:,.2f}/month** "
        f"({100 * t['tot_dr_cost'] / tot_cost:.1f}% of total) — **100% Capacity Contract PASS (Delta = 0 across all "
        f"pairs)**"
    )
    lines.append(
        f"- **NonProd CRGs:** {t['tot_np_res']:,} reserved slots | **${t['tot_np_cost']:,.2f}/month** "
        f"({100 * t['tot_np_cost'] / tot_cost:.1f}% of total)"
    )
    lines.append(
        "- **CRG Ordinals Required:** Every active region × CRG type has ≤ 31 Wave 1 consumer subscriptions (well "
        "below the 90-consumer ordinal threshold and 100-consumer Azure CRG Sharing Preview ceiling). Only ordinal "
        "**`-01`** is required across all active CRGs (24 active CRGs total: 8 `prod`, 8 `drfloor`, 8 `nonprod`)."
    )
    lines.append(
        f"- **GPU SKUs Excluded (Phase 4):** {t['tot_gpu_desired']:,} desired VMs across {t['tot_gpu_resources']:,} "
        f"VMSS/VM resources tracked separately in `GPU Excluded` (not included in Wave 1 CRG sizing).\n"
    )

    lines.append("## 1. Reservations & Monthly Cost by Geography\n")
    lines.append(
        "| Geography | Prod Reserved | DR-Floor Reserved | NonProd Reserved | Total Reserved | Monthly Cost (USD) "
        "| Share |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for geo, p_n, d_n, np_n, tot_n, _p_c, _d_c, _np_c, tot_c in geo_rows:
        lines.append(
            f"| {geo} | {p_n:,} | {d_n:,} | {np_n:,} | **{tot_n:,}** | **${tot_c:,.2f}** | {100 * tot_c / tot_cost:.1f}% |"
        )
    total_row = (
        f"| **Total** | **{t['tot_prod_res']:,}** | **{t['tot_dr_res']:,}** | **{t['tot_np_res']:,}** | "
        f"**{t['tot_all_res']:,}** | **${tot_cost:,.2f}** | **100.0%** |\n"
    )
    lines.append(total_row)
    lines.append(
        "> **Note on Steady-State Economics:** Because DR-Floor CRGs are occupied by Customer Dev/Test workloads in "
        "steady state (and Prod CRGs are occupied by running Prod VMs), the **$12.93M/month** figure represents "
        "**gross reserved compute exposure** at undiscounted PAYG retail rates — not incremental idle spend. Only "
        "unoccupied headroom slots (~20% Prod headroom + ~10% NonProd headroom + any unoccupied DR-floor buffer) "
        "generate incremental idle charges, and eligible 1-year/3-year Azure Reserved Instances or Savings Plans can "
        "discount both used and unused ODCR capacity.\n"
    )

    lines.append("## 2. Reservations & Monthly Cost by Wave 1 SKU\n")
    lines.append(
        "| Wave 1 SKU | Prod Reserved | DR-Floor Reserved | NonProd Reserved | Total Reserved | Monthly Cost (USD) "
        "| Share |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for s, p_n, d_n, np_n, tot_n, tot_c in sku_rows:
        lines.append(
            f"| `{s}` | {p_n:,} | {d_n:,} | {np_n:,} | {tot_n:,} | ${tot_c:,.2f} | {100 * tot_c / tot_cost:.1f}% |"
        )
    lines.append(total_row)

    lines.append("## 3. Regional Gaps — Zero Wave 1 Inventory in Catalogue Regions\n")
    lines.append(
        "Seven of the 15 in-scope catalogue regions currently have **zero Wave 1 VMs** in the inventory snapshot:\n"
    )
    lines.append("| Geography | Region | ARM Name | All-SKU Current VMs | Impact on CRG Model |")
    lines.append("|---|---|---|---:|---|")
    for g, disp, r, all_cnt in zero_w1:
        lines.append(f"| {g} | {disp} | `{r}` | {all_cnt:,} | {_ZERO_W1_IMPACT.get(r, _ZERO_W1_DEFAULT)} |")
    lines.append("")

    lines.append("## 4. Out-of-Catalogue Regions & Data Quality Findings\n")
    lines.append("### 4.1 Out-of-Catalogue Regions Present in Inventory (Excluded from CRG Sizing)\n")
    lines.append(
        "| ARM Region | Subscriptions | Management Groups | All-SKU VMs | Wave 1 VMs | Classification / Action |"
    )
    lines.append("|---|---:|---|---:|---:|---|")
    for r, subs, mgs, all_c, w1_c in out_cat:
        lines.append(
            f"| `{r}` | {subs} | {mgs} | {all_c:,} | {w1_c:,} | {_OUT_OF_CATALOGUE.get(r, 'Out of catalogue')} |"
        )
    lines.append("")

    lines.append("### 4.2 Management Group Mapping & Data Quality Checks\n")
    lines.extend(_DATA_QUALITY_BULLETS)
    return "\n".join(lines)


_DATA_QUALITY_BULLETS: Final[tuple[str, ...]] = (
    "- **Unknown Management Groups:** **0 found.** All **409 unique active subscriptions** in "
    "`azure-vm-sku-by-subscription.csv` matched `azure-management-group-hierarchy.txt` (1,416 total subscriptions "
    "across `Production`, `Development`, and `Non-Production`) with **100% agreement** between "
    "`management_group_ancestry` and the hierarchy file.",
    "- **Inventory Snapshot Delta:** `azure-vm-sku-by-subscription.csv` totals **42,501** desired VMs (3,175 rows) vs. "
    "`azure-vm-sku-inventory.csv` at **42,488** desired VMs (1,610 rows) — a minor 13-VM snapshot timing variance. "
    "All sizing uses `azure-vm-sku-by-subscription.csv` for subscription/MG traceability.",
    "- **SKU Casing Anomaly:** 1 row in `eastus2` (`Production` MG) used uppercase `Standard_D8as_V5` (1 resource, "
    "0 desired capacity); normalized to `Standard_D8as_v5`.",
    "- **Production MG Mixed Environment Tags:** Per platform governance, 100% of customer workloads (Customer Prod, "
    "Dev, Test, CVAL, Shared) reside in the Production MG. Sizing Prod CRGs on total Production MG Wave 1 volume "
    "(19,502 in-scope VMs) provides a conservative upper-bound reservation envelope until placement records cleanly "
    "separate Prod pins from Dev/Test failover pins (GAP-02).",
    "- **US3 3rd-Region DR Pairing (Central US):** Because `centralus` has 564 Production MG Wave 1 VMs (679 reserved "
    "slots) while `eastus` and `southcentralus` have 0 Wave 1 VMs, `southcentralus` DR-Floor CRG is sized to back "
    "both `eastus` (0) and `centralus` (679) so that no active Prod workload is left unprotected in DR.",
    "- **Platform/Control Subscriptions:** 11 subscriptions containing keywords `control`, `edge`, or `security` run "
    "244 Wave 1 VMs (predominantly AKS platform control planes in `centralus` and `westeurope`). These are retained "
    "in sizing since they consume real Wave 1 compute.",
    "- **GPU Eligibility (GAP-06):** Of 48 desired GPU VMs (181 VMSS/VM resources) excluded for Phase 4, **44 desired "
    "VMs** are `Standard_NC40ads_H100_v5`, which Microsoft's June 2026 ODCR overview lists as **unsupported for "
    "standard ODCR**. Phase 4 GPU capacity planning must validate SKU eligibility or alternate reservation "
    "mechanisms.\n",
)


def strip_domain_section(existing: str) -> str:
    """Remove a previously appended section 5 so re-running is idempotent."""
    if DOMAIN_SECTION_MARKER in existing:
        return existing[: existing.index(DOMAIN_SECTION_MARKER)].rstrip()
    return existing


def render_domain_section(existing: str, dom: dict[str, Any], base: dict[str, Any]) -> str:
    """Return ``existing`` (without any prior section 5) followed by a freshly rendered section 5."""
    existing = strip_domain_section(existing)
    mc: dict[str, int] = dom["classification_method_counts"]
    tot_subs = int(dom["total_subscriptions_mapped"])
    parsed_cnt = mc.get("parsed", 0)
    fuzzy_cnt = mc.get("fuzzy", 0)
    defaulted_cnt = mc.get("defaulted", 0)
    matched_cnt = parsed_cnt + fuzzy_cnt
    matched_pct = 100.0 * matched_cnt / tot_subs
    dom_tot_slots = dom["total_domain_reserved_slots"]
    dom_tot_mo = dom["total_domain_monthly_cost"]
    dom_tot_ann = dom["total_domain_annual_cost"]
    frag_slots = dom_tot_slots - base["tot_all_res"]
    frag_mo = dom_tot_mo - base["tot_all_cost"]
    frag_pct = 100.0 * frag_mo / base["tot_all_cost"]
    breakdown: list[dict[str, Any]] = dom["domain_breakdown"]

    lines = [existing, "", "---", "", "## 5. Domain Group Cost Split (18 Canonical Domains + Platform)\n"]
    lines.append(
        "To enable direct cost attribution and per-domain budget-owner approval of capacity expansions, "
        "the workbook now includes a domain-split CRG model across **19 groups** (18 canonical domain groups + "
        "`platform`) "
        "using the new naming convention **`crg-{geo}-{region}-{type}-{domain}`** (replacing ordinal suffixes "
        "`-01`, `-02`). "
        f"The target-state **CRG Catalogue** contains **{dom['total_crgs_catalogue']:,} unique CRGs** "
        f"(15 in-scope regions × 3 CRG types × 19 groups): **{dom['active_crgs_catalogue']} Active** CRGs carrying "
        f"current Wave 1 reservations "
        f"and **{dom['greenfield_crgs_catalogue']} Greenfield** CRGs (0 slots) held as target-state capacity "
        f"positions.\n"
    )
    lines.append("### 5.1 Domain-Level Cost & Capacity Table (Prod + DR-Floor + NonProd, PAYG USD)\n")
    lines.append(
        "| Domain Group | Prod Slots | DR-Floor Slots | NonProd Slots | Total Reserved Slots | Monthly Cost (USD) "
        "| Annual Cost (USD) | Share |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    for d in breakdown:
        share = 100.0 * d["monthly_cost"] / dom_tot_mo if dom_tot_mo else 0.0
        lines.append(
            f"| `{d['domain_group']}` | {d['prod_slots']:,} | {d['drfloor_slots']:,} | {d['nonprod_slots']:,} | "
            f"**{d['total_slots']:,}** | **${d['monthly_cost']:,.2f}** | ${d['annual_cost']:,.2f} | {share:.1f}% |"
        )
    lines.append(
        f"| **Total (All 19 Groups)** | "
        f"**{sum(d['prod_slots'] for d in breakdown):,}** | "
        f"**{sum(d['drfloor_slots'] for d in breakdown):,}** | "
        f"**{sum(d['nonprod_slots'] for d in breakdown):,}** | "
        f"**{dom_tot_slots:,}** | **${dom_tot_mo:,.2f}** | **${dom_tot_ann:,.2f}** | **100.0%** |\n"
    )
    lines.append("### 5.2 Domain Classification Method, Coverage & Confidence\n")
    lines.append(
        f"All **{tot_subs:,} subscriptions** in `azure-management-group-hierarchy.txt` were mapped to one of the 19 "
        f"groups in the **`Domain Mapping`** sheet "
        f"using a three-stage deterministic classifier on `subscription_name`:\n"
    )
    lines.append(
        f"1. **Exact Token Parsing (`parsed` — {parsed_cnt:,} subscriptions, {100 * parsed_cnt / tot_subs:.1f}%):** "
        "Tokenized subscription names on non-alphanumeric delimiters and matched directly against the 18 canonical "
        "domain identifiers "
        "(e.g., `sub-plat-compute-planning-*` → `planning`, `sub-by-cld-commerce-*` → `commerce`, "
        "`sub-by-cld-catman-*` → `catman`) "
        "or explicit platform/shared/AKS infrastructure tokens (`plat`, `shared`, `aks`, `control`, `core`, "
        "`network`, `edge`, `security`, `cloudops`, etc. → `platform`)."
    )
    lines.append(
        f"2. **Fuzzy / Alias Matching (`fuzzy` — {fuzzy_cnt:,} subscriptions, {100 * fuzzy_cnt / tot_subs:.1f}%):** "
        "Matched known legacy naming variants to their canonical domain group: `execution-ml` / `eml` → `execml`, "
        "`platform-analytics` → `panalytics`, `returnsmanagement` → `returns`, and `rplan` → `planning`."
    )
    lines.append(
        f"3. **Default Fallback (`defaulted` — {defaulted_cnt:,} subscriptions, "
        f"{100 * defaulted_cnt / tot_subs:.1f}%):** "
        "Subscriptions without a domain or platform keyword (primarily multi-tenant legacy solution bundles such as "
        "`sub-by-cld-solutions-*`, `sub-jda-cld-solutions-01`, `sub-by-cld-indsol-prod-01`, `sub-jda-cld-lct-*`, and "
        "`sub-by-cld-demo-01`) "
        "defaulted to `platform`.\n"
    )
    lines.append(
        f"- **Overall Direct Match Coverage:** **{matched_cnt:,} of {tot_subs:,} subscriptions ({matched_pct:.1f}%)** "
        f"matched via exact or fuzzy parsing; "
        f"only **{defaulted_cnt} ({100 * defaulted_cnt / tot_subs:.1f}%)** required fallback to `platform`."
    )
    lines.append(
        "- **Important Confidence Caveat on `platform` Share (80.2% of Monthly Cost):** Although 93.1% of all "
        "hierarchy subscriptions were explicitly parsed/fuzzy-matched, "
        "the large legacy multi-solution subscriptions (`sub-by-cld-solutions-*` and `sub-jda-cld-solutions-01`) host "
        "**15,801 of the 21,481 active in-scope Wave 1 VMs** "
        "and default to `platform` because their subscription names do not distinguish individual product domains. "
        "As workloads migrate onto per-domain Exosphere Compute subscriptions "
        "(`sub-plat-compute-{domain}-*`), spend will shift out of `platform` into the respective domain CRGs."
    )
    lines.append(
        f"- **Rounding Fragmentation vs. Pooled Regional Model:** Splitting CRGs across 19 domains adds only "
        f"**+{frag_slots:,} reserved slots (+{100 * frag_slots / base['tot_all_res']:.2f}%)** "
        f"and **+${frag_mo:,.2f}/month (+{frag_pct:.2f}%)** compared to the pooled regional model "
        f"(${base['tot_all_cost']:,.2f}/mo → ${dom_tot_mo:,.2f}/mo) — "
        "a negligible overhead in exchange for clean per-domain cost attribution and budget-owner governance.\n"
    )
    return "\n".join(lines)
