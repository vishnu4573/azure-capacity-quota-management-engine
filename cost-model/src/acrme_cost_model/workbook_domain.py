"""Domain-split CRG model: the 5 domain sheets appended to the base workbook, and their tie-outs."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Final, cast

import pandas as pd
from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from acrme_cost_model.catalogue import (
    ALL_DOMAINS,
    CRG_TYPES,
    DR_BACKS,
    GEOS,
    IN_SCOPE_REGIONS,
    PLATFORM_DOMAIN,
    PRODUCTION_MG,
    REGION_CATALOGUE,
    WAVE1_SKUS,
    CrgType,
    attribution_geo,
)
from acrme_cost_model.hierarchy import HierarchySubscription
from acrme_cost_model.inventory import VM_COUNT
from acrme_cost_model.sizing import PriceTable, SizingAssumptions, dr_reserved, hourly_rate, reserve
from acrme_cost_model.styles import (
    AL_CENTER,
    AL_LEFT,
    AL_RIGHT,
    B_CELL,
    B_TOTAL,
    F_DATA,
    F_INPUT,
    F_LINK,
    F_SEC,
    F_TOTAL,
    FILL_SEC,
    FILL_SUBHDR,
    FILL_ZEBRA,
    FMT_CURR,
    FMT_INT,
    FMT_PCT,
    FMT_RATE,
    set_widths,
    style_banner,
    style_header_row,
    style_total_row,
)

DOMAIN_SHEETS: Final[tuple[str, ...]] = (
    "Domain Summary",
    "CRG Catalogue",
    "Domain Mapping",
    "Domain CRG Sizing",
    "Domain CRG Pricing",
)
DATA_START: Final[int] = 5
OWNER_PROD: Final[str] = "Production"
OWNER_NONPROD: Final[str] = "Development / Non-Production"

RegionDomSku = tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class CatalogueEntry:
    """One domain CRG and the Domain CRG Sizing rows (one per Wave 1 SKU) that make it up."""

    crg_name: str
    geo: str
    region: str
    crg_type: CrgType
    domain: str
    owner_mg: str
    start_row: int
    end_row: int


@dataclass(slots=True)
class DomainModel:
    """Domain-level aggregates and independent reservation arithmetic."""

    hierarchy: list[HierarchySubscription]
    active_w1_vms: dict[str, int]
    prod_curr: dict[RegionDomSku, int]
    nonprod_curr: dict[RegionDomSku, int]
    prod_res: dict[RegionDomSku, int] = field(default_factory=dict)
    dr_res: dict[RegionDomSku, int] = field(default_factory=dict)
    nonprod_res: dict[RegionDomSku, int] = field(default_factory=dict)


def crg_name(geo_code: str, shortcode: str, crg_type: CrgType, domain: str) -> str:
    """Domain-split naming convention ``crg-{geo}-{region}-{type}-{domain}``."""
    return f"crg-{geo_code}-{shortcode}-{crg_type}-{domain}"


def _grouped_counts(frame: pd.DataFrame) -> dict[RegionDomSku, int]:
    grouped = frame.groupby(["region_norm", "domain_group", "sku_norm"])[VM_COUNT].sum()
    out: dict[RegionDomSku, int] = {}
    for key, v in grouped.items():
        k = cast("tuple[object, object, object]", key)
        out[(str(k[0]), str(k[1]), str(k[2]))] = int(v)
    return out


def compute_domain_model(
    df_sub: pd.DataFrame, hierarchy: list[HierarchySubscription], a: SizingAssumptions
) -> DomainModel:
    """Attach domain groups to the inventory and size every (region, domain, SKU) cell."""
    sub_to_dom = {s.subscription_id: s.domain_group for s in hierarchy}
    frame = df_sub.copy()
    frame["domain_group"] = frame["sub_id_lower"].map(sub_to_dom).fillna(PLATFORM_DOMAIN)
    w1 = frame[frame["is_wave1"] & frame["region_norm"].isin(list(IN_SCOPE_REGIONS))]
    active = {str(k): int(v) for k, v in w1.groupby("sub_id_lower")[VM_COUNT].sum().items()}
    is_prod = w1["top_mg"] == PRODUCTION_MG
    model = DomainModel(
        hierarchy=hierarchy,
        active_w1_vms=active,
        prod_curr=_grouped_counts(w1[is_prod]),
        nonprod_curr=_grouped_counts(w1[~is_prod]),
    )
    for reg in IN_SCOPE_REGIONS:
        for dom in ALL_DOMAINS:
            for sku in WAVE1_SKUS:
                key = (reg, dom, sku)
                model.prod_res[key] = reserve(model.prod_curr.get(key, 0), a.prod_headroom)
                model.nonprod_res[key] = reserve(model.nonprod_curr.get(key, 0), a.nonprod_headroom)
    for reg in IN_SCOPE_REGIONS:
        for dom in ALL_DOMAINS:
            for sku in WAVE1_SKUS:
                prod_by_region = {h: model.prod_res[(h, dom, sku)] for h in DR_BACKS[reg]}
                model.dr_res[(reg, dom, sku)] = dr_reserved(prod_by_region, reg, a.drfloor_multiplier)
    return model


def build_catalogue() -> tuple[list[CatalogueEntry], dict[tuple[str, CrgType, str, str], int]]:
    """Lay out the Domain CRG Sizing rows: region -> CRG type -> domain -> SKU."""
    entries: list[CatalogueEntry] = []
    row_map: dict[tuple[str, CrgType, str, str], int] = {}
    cursor = DATA_START
    for region in REGION_CATALOGUE:
        for crg_type in CRG_TYPES:
            for dom in ALL_DOMAINS:
                start = cursor
                for sku in WAVE1_SKUS:
                    row_map[(region.arm, crg_type, dom, sku)] = cursor
                    cursor += 1
                entries.append(
                    CatalogueEntry(
                        crg_name=crg_name(region.geo_code, region.shortcode, crg_type, dom),
                        geo=attribution_geo(region, crg_type),
                        region=region.arm,
                        crg_type=crg_type,
                        domain=dom,
                        owner_mg=OWNER_NONPROD if crg_type == "nonprod" else OWNER_PROD,
                        start_row=start,
                        end_row=cursor - 1,
                    )
                )
    return entries, row_map


def _write_mapping(ws: Worksheet, model: DomainModel) -> None:
    count = len(model.hierarchy)
    style_banner(
        ws,
        f"Subscription to Domain Group Mapping (All {count:,} MG Hierarchy Subscriptions)",
        "Source: azure-management-group-hierarchy.txt | Classification: exact token parsed -> fuzzy alias -> "
        "platform keyword -> defaulted to platform",
        6,
    )
    style_header_row(
        ws,
        4,
        [
            "subscription_id",
            "subscription_name",
            "management_group",
            "domain_group",
            "classification_method",
            "active_wave1_vms_in_scope",
        ],
    )
    for i, sub in enumerate(model.hierarchy):
        row = DATA_START + i
        vals: list[Any] = [
            sub.subscription_id,
            sub.subscription_name,
            sub.management_group,
            sub.domain_group,
            sub.classification_method,
            model.active_w1_vms.get(sub.subscription_id, 0),
        ]
        for c_idx, value in enumerate(vals, 1):
            cell = ws.cell(row, c_idx, value)
            cell.font = F_DATA
            cell.border = B_CELL
            if i % 2 == 1:
                cell.fill = FILL_ZEBRA
            if c_idx == 6:
                cell.alignment = AL_RIGHT
                cell.number_format = FMT_INT
            elif c_idx in (3, 4, 5):
                cell.alignment = AL_CENTER
            else:
                cell.alignment = AL_LEFT
    end = DATA_START + count - 1
    tot = end + 1
    ws.cell(tot, 1, "Total Subscriptions")
    ws.cell(tot, 2, f"=COUNTA(A{DATA_START}:A{end})").number_format = FMT_INT
    ws.cell(tot, 6, f"=SUM(F{DATA_START}:F{end})").number_format = FMT_INT
    style_total_row(ws, tot, 6, right_cols=(2, 6))
    ws.freeze_panes = "A5"


def _write_sizing(
    ws: Worksheet,
    model: DomainModel,
    a: SizingAssumptions,
    row_map: dict[tuple[str, CrgType, str, str], int],
) -> int:
    style_banner(
        ws,
        f"Domain-Level CRG Reservation Sizing ({len(REGION_CATALOGUE)} Regions x {len(CRG_TYPES)} Types x "
        f"{len(ALL_DOMAINS)} Domains x {len(WAVE1_SKUS)} Wave 1 SKUs)",
        f"Prod = ROUNDUP(Prod_MG * {a.prod_headroom:.2f}, 0) | DR-Floor = {a.drfloor_multiplier:.2f}x paired Home "
        f"Prod Reserved (direct link) | NonProd = ROUNDUP((Dev+NonProd_MG) * {a.nonprod_headroom:.2f}, 0)",
        9,
    )
    style_header_row(
        ws,
        4,
        [
            "Geography",
            "Region",
            "CRG Type",
            "Domain Group",
            "SKU",
            "CRG Name",
            "Current Count",
            "Formula Applied",
            "Reserved Count",
        ],
    )
    for region in REGION_CATALOGUE:
        reg = region.arm
        for crg_type in CRG_TYPES:
            for dom in ALL_DOMAINS:
                name = crg_name(region.geo_code, region.shortcode, crg_type, dom)
                geo = attribution_geo(region, crg_type)
                for sku in WAVE1_SKUS:
                    r = row_map[(reg, crg_type, dom, sku)]
                    for c_idx, value in enumerate((geo, reg, crg_type, dom, sku, name), 1):
                        ws.cell(r, c_idx, value)
                    if crg_type == "prod":
                        ws.cell(r, 7, model.prod_curr.get((reg, dom, sku), 0))
                        ws.cell(r, 8, f"ROUNDUP(Current * {a.prod_headroom:.2f}, 0)")
                        ws.cell(r, 9, f"=IF(G{r}=0,0,ROUNDUP(G{r}*Summary!$C$5,0))")
                    elif crg_type == "drfloor":
                        ws.cell(r, 7, 0)
                        backed = DR_BACKS[reg]
                        if not backed:
                            ws.cell(r, 8, "No paired home region (0 slots)")
                            ws.cell(r, 9, 0)
                        else:
                            refs = [f"I{row_map[(h, 'prod', dom, sku)]}" for h in backed]
                            ws.cell(r, 8, f"{a.drfloor_multiplier:.2f}x Prod Reserved from " + " + ".join(backed))
                            ws.cell(r, 9, f"=ROUNDUP(({' + '.join(refs)})*Summary!$C$6,0)")
                    else:
                        ws.cell(r, 7, model.nonprod_curr.get((reg, dom, sku), 0))
                        ws.cell(r, 8, f"ROUNDUP(Current * {a.nonprod_headroom:.2f}, 0)")
                        ws.cell(r, 9, f"=IF(G{r}=0,0,ROUNDUP(G{r}*Summary!$C$7,0))")
                    for c_idx in range(1, 10):
                        cell = ws.cell(r, c_idx)
                        cell.border = B_CELL
                        cell.font = F_INPUT if (c_idx == 7 and crg_type != "drfloor") else F_DATA
                        if c_idx in (7, 9):
                            cell.alignment = AL_RIGHT
                            cell.number_format = FMT_INT
                        elif c_idx in (3, 4):
                            cell.alignment = AL_CENTER
                        else:
                            cell.alignment = AL_LEFT
    end = max(row_map.values())
    tot = end + 1
    ws.cell(tot, 1, "Total (All Domains, Regions, Types, Wave 1 SKUs)")
    ws.cell(tot, 7, f"=SUM(G{DATA_START}:G{end})").number_format = FMT_INT
    ws.cell(tot, 9, f"=SUM(I{DATA_START}:I{end})").number_format = FMT_INT
    style_total_row(ws, tot, 9, right_cols=(7, 9))
    ws.freeze_panes = "A5"
    return end


def _write_pricing(ws: Worksheet, end: int) -> None:
    style_banner(
        ws,
        "Domain-Level CRG Monthly & Annualized Pricing (Azure Retail PAYG, USD)",
        "Links directly to Domain CRG Sizing and Wave1 SKUs hourly rate table (Linux PAYG, USD/hr x 730 hrs/mo)",
        11,
    )
    style_header_row(
        ws,
        4,
        [
            "Geography",
            "Region",
            "CRG Type",
            "Domain Group",
            "SKU",
            "CRG Name",
            "Reserved Count",
            "Hourly Rate ($/hr)",
            "Hours / Month",
            "Monthly Cost ($)",
            "Annualized Cost ($)",
        ],
    )
    for r in range(DATA_START, end + 1):
        for c_idx, col in enumerate("ABCDEF", 1):
            ws.cell(r, c_idx, f"='Domain CRG Sizing'!{col}{r}")
        ws.cell(r, 7, f"='Domain CRG Sizing'!I{r}")
        ws.cell(
            r,
            8,
            f"=INDEX('Wave1 SKUs'!$H$5:$V$9,MATCH(E{r},'Wave1 SKUs'!$A$5:$A$9,0),MATCH(B{r},'Wave1 SKUs'!$H$4:$V$4,0))",
        )
        ws.cell(r, 9, "=Summary!$C$8")
        ws.cell(r, 10, f"=G{r}*H{r}*I{r}")
        ws.cell(r, 11, f"=J{r}*12")
        for c_idx in range(1, 12):
            cell = ws.cell(r, c_idx)
            cell.border = B_CELL
            cell.font = F_LINK if c_idx <= 9 else F_DATA
            if c_idx in (7, 9):
                cell.alignment = AL_RIGHT
                cell.number_format = FMT_INT
            elif c_idx == 8:
                cell.alignment = AL_RIGHT
                cell.number_format = FMT_RATE
            elif c_idx in (10, 11):
                cell.alignment = AL_RIGHT
                cell.number_format = FMT_CURR
            elif c_idx in (3, 4):
                cell.alignment = AL_CENTER
            else:
                cell.alignment = AL_LEFT
    tot = end + 1
    ws.cell(tot, 1, "Total (All Domain CRGs)")
    ws.cell(tot, 7, f"=SUM(G{DATA_START}:G{end})").number_format = FMT_INT
    ws.cell(tot, 10, f"=SUM(J{DATA_START}:J{end})").number_format = FMT_CURR
    ws.cell(tot, 11, f"=SUM(K{DATA_START}:K{end})").number_format = FMT_CURR
    style_total_row(ws, tot, 11, right_cols=(7, 10, 11))
    ws.freeze_panes = "A5"


def _write_catalogue(ws: Worksheet, entries: list[CatalogueEntry]) -> int:
    n = len(entries)
    style_banner(
        ws,
        f"Target-State CRG Catalogue \u2014 Domain-Split Naming Convention ({n:,} Unique CRGs)",
        f"Naming: crg-{{geo}}-{{region}}-{{type}}-{{domain}} | {len(REGION_CATALOGUE)} Regions x {len(CRG_TYPES)} "
        f"CRG Types x {len(ALL_DOMAINS)} Domain Groups | Zero-slot CRGs retained as greenfield capacity positions",
        10,
    )
    style_header_row(
        ws,
        4,
        [
            "crg_name",
            "geo",
            "region",
            "crg_type",
            "domain_group",
            "capacity_status",
            "total_reserved_slots",
            "estimated_monthly_cost",
            "estimated_annual_cost",
            "subscription_owner_mg",
        ],
    )
    for i, e in enumerate(entries):
        r = DATA_START + i
        for c_idx, value in enumerate((e.crg_name, e.geo, e.region, e.crg_type, e.domain), 1):
            ws.cell(r, c_idx, value)
        ws.cell(r, 6, f'=IF(G{r}>0,"Active","Greenfield (0 slots)")')
        ws.cell(r, 7, f"=SUM('Domain CRG Pricing'!G{e.start_row}:G{e.end_row})")
        ws.cell(r, 8, f"=SUM('Domain CRG Pricing'!J{e.start_row}:J{e.end_row})")
        ws.cell(r, 9, f"=H{r}*12")
        ws.cell(r, 10, e.owner_mg)
        for c_idx in range(1, 11):
            cell = ws.cell(r, c_idx)
            cell.border = B_CELL
            if i % 2 == 1:
                cell.fill = FILL_ZEBRA
            cell.font = F_LINK if c_idx in (7, 8) else F_DATA
            if c_idx == 7:
                cell.alignment = AL_RIGHT
                cell.number_format = FMT_INT
            elif c_idx in (8, 9):
                cell.alignment = AL_RIGHT
                cell.number_format = FMT_CURR
            elif c_idx in (4, 5, 6):
                cell.alignment = AL_CENTER
            else:
                cell.alignment = AL_LEFT
    end = DATA_START + n - 1
    tot = end + 1
    ws.cell(tot, 1, f"Total CRG Catalogue ({n:,} CRGs)")
    ws.cell(
        tot,
        6,
        f'=COUNTIF(F{DATA_START}:F{end},"Active") & " Active / " & '
        f'COUNTIF(F{DATA_START}:F{end},"Greenfield*") & " Greenfield"',
    )
    ws.cell(tot, 7, f"=SUM(G{DATA_START}:G{end})").number_format = FMT_INT
    ws.cell(tot, 8, f"=SUM(H{DATA_START}:H{end})").number_format = FMT_CURR
    ws.cell(tot, 9, f"=SUM(I{DATA_START}:I{end})").number_format = FMT_CURR
    style_total_row(ws, tot, 10, right_cols=(7, 8, 9), center_cols=(6,))
    ws.freeze_panes = "A5"
    return end


def _cat(col: str, end: int) -> str:
    return f"'CRG Catalogue'!${col}${DATA_START}:${col}${end}"


def _style_row(
    ws: Worksheet,
    r: int,
    i: int,
    links: tuple[int, ...],
    ints: tuple[int, ...],
    currs: tuple[int, ...],
    pcts: tuple[int, ...] = (),
) -> None:
    for c_idx in range(1, 12):
        cell = ws.cell(r, c_idx)
        cell.border = B_CELL
        if i % 2 == 1:
            cell.fill = FILL_ZEBRA
        cell.font = F_LINK if c_idx in links else F_DATA
        if c_idx in ints:
            cell.alignment = AL_RIGHT
            cell.number_format = FMT_INT
        elif c_idx in currs:
            cell.alignment = AL_RIGHT
            cell.number_format = FMT_CURR
        elif c_idx in pcts:
            cell.alignment = AL_RIGHT
            cell.number_format = FMT_PCT
        else:
            cell.alignment = AL_LEFT


def _total_row(
    ws: Worksheet, start: int, tot: int, ints: tuple[int, ...], currs: tuple[int, ...], pcts: tuple[int, ...] = ()
) -> None:
    ws.cell(tot, 1, f"Total (All {len(ALL_DOMAINS)} Domain Groups)")
    for c_idx in range(2, 12):
        col = get_column_letter(c_idx)
        ws.cell(tot, c_idx, f"=SUM({col}{start}:{col}{tot - 1})")
    fmts = {**dict.fromkeys(ints, FMT_INT), **dict.fromkeys(currs, FMT_CURR), **dict.fromkeys(pcts, FMT_PCT)}
    style_total_row(ws, tot, 11, right_cols=(*ints, *currs, *pcts), formats=fmts)


def _write_summary(ws: Worksheet, cat_end: int) -> None:
    style_banner(
        ws,
        f"Domain Group Cost & Capacity Summary ({len(ALL_DOMAINS) - 1} Domains + Platform)",
        "Direct monthly cost attribution by Domain Group x Geography (Prod + DR-Floor + NonProd, USD PAYG) | "
        "Driven dynamically from CRG Catalogue",
        11,
    )
    e, b, d, g, h = (_cat(c, cat_end) for c in "EBDGH")
    f_col = _cat("F", cat_end)

    # Table 1: domain x geography monthly cost pivot.
    ws.cell(4, 1, "1. Monthly Cost by Domain Group x Geography (Prod + DR-Floor + NonProd, USD)").font = F_SEC
    style_header_row(
        ws,
        5,
        [
            "Domain Group",
            *GEOS,
            "Total Reserved Slots",
            "Total Monthly Cost ($)",
            "Annualized Cost ($)",
            "Share of Cost",
        ],
    )
    t1_start = 6
    t1_tot = t1_start + len(ALL_DOMAINS)
    for i, dom in enumerate(ALL_DOMAINS):
        r = t1_start + i
        ws.cell(r, 1, dom)
        for g_idx in range(len(GEOS)):
            c_idx = 2 + g_idx
            ws.cell(r, c_idx, f"=SUMIFS({h},{e},$A{r},{b},{get_column_letter(c_idx)}$5)")
        ws.cell(r, 8, f"=SUMIFS({g},{e},$A{r})")
        ws.cell(r, 9, f"=SUM(B{r}:G{r})")
        ws.cell(r, 10, f"=I{r}*12")
        ws.cell(r, 11, f"=IF($I${t1_tot}=0,0,I{r}/$I${t1_tot})")
        _style_row(ws, r, i, links=(2, 3, 4, 5, 6, 7, 8), ints=(8,), currs=(2, 3, 4, 5, 6, 7, 9, 10), pcts=(11,))
    _total_row(ws, t1_start, t1_tot, ints=(8,), currs=(2, 3, 4, 5, 6, 7, 9, 10), pcts=(11,))

    # Table 2: domain x CRG type breakdown.
    t2_title = t1_tot + 2
    ws.cell(t2_title, 1, "2. Domain Group Breakdown by CRG Type (Prod, DR-Floor, NonProd)").font = F_SEC
    style_header_row(
        ws,
        t2_title + 1,
        [
            "Domain Group",
            "Active CRGs",
            "Prod Slots",
            "DR-Floor Slots",
            "NonProd Slots",
            "Total Slots",
            "Prod Monthly ($)",
            "DR-Floor Monthly ($)",
            "NonProd Monthly ($)",
            "Total Monthly ($)",
            "Annualized ($)",
        ],
    )
    t2_start = t2_title + 2
    t2_tot = t2_start + len(ALL_DOMAINS)
    for i, dom in enumerate(ALL_DOMAINS):
        r = t2_start + i
        ws.cell(r, 1, dom)
        ws.cell(r, 2, f'=COUNTIFS({e},$A{r},{f_col},"Active")')
        for offset, crg_type in enumerate(CRG_TYPES):
            ws.cell(r, 3 + offset, f'=SUMIFS({g},{e},$A{r},{d},"{crg_type}")')
            ws.cell(r, 7 + offset, f'=SUMIFS({h},{e},$A{r},{d},"{crg_type}")')
        ws.cell(r, 6, f"=SUM(C{r}:E{r})")
        ws.cell(r, 10, f"=SUM(G{r}:I{r})")
        ws.cell(r, 11, f"=J{r}*12")
        _style_row(ws, r, i, links=(2, 3, 4, 5, 7, 8, 9), ints=(2, 3, 4, 5, 6), currs=(7, 8, 9, 10, 11))
    _total_row(ws, t2_start, t2_tot, ints=(2, 3, 4, 5, 6), currs=(7, 8, 9, 10, 11))

    # Table 3: reconciliation against the pooled regional model.
    t3_title = t2_tot + 2
    ws.cell(
        t3_title,
        1,
        "3. Reconciliation: Domain-Split CRGs vs. Pooled Regional CRGs (Rounding Fragmentation Impact)",
    ).font = F_SEC
    hdr = t3_title + 1
    style_header_row(
        ws, hdr, ["Model Basis", "Total Reserved Slots", "Monthly Cost ($)", "Annualized Cost ($)", "Notes"]
    )
    ws.merge_cells(start_row=hdr, start_column=5, end_row=hdr, end_column=11)
    for c in range(5, 12):
        ws.cell(hdr, c).fill = FILL_SUBHDR
        ws.cell(hdr, c).border = B_CELL
    r_dom, r_pool, r_delta, r_pct = hdr + 1, hdr + 2, hdr + 3, hdr + 4
    rows = (
        (
            f"Domain-Split CRG Model ({len(ALL_DOMAINS)} Groups)",
            f"=H{t1_tot}",
            f"=I{t1_tot}",
            f"=J{t1_tot}",
            "Per-domain ROUNDUP(Current * multiplier, 0) for direct chargeback & budget owner approval",
        ),
        (
            "Pooled Regional CRG Model (Prior)",
            "=Summary!I6",
            "=Summary!I7",
            "=Summary!I8",
            "Single regional pool per CRG type (Summary sheet)",
        ),
        (
            "Fragmentation Overhead (Delta)",
            f"=B{r_dom}-B{r_pool}",
            f"=C{r_dom}-C{r_pool}",
            f"=D{r_dom}-D{r_pool}",
            "Incremental slots/cost from independent per-domain ceiling rounding",
        ),
        (
            "Fragmentation Overhead (%)",
            f"=IF(B{r_pool}=0,0,B{r_delta}/B{r_pool})",
            f"=IF(C{r_pool}=0,0,C{r_delta}/C{r_pool})",
            f"=IF(D{r_pool}=0,0,D{r_delta}/D{r_pool})",
            "Negligible (<0.2%) rounding overhead in exchange for full domain budget isolation",
        ),
    )
    for idx, (label, f_s, f_m, f_a, note) in enumerate(rows, r_dom):
        for c_idx, value in enumerate((label, f_s, f_m, f_a, note), 1):
            ws.cell(idx, c_idx, value)
        ws.merge_cells(start_row=idx, start_column=5, end_row=idx, end_column=11)
        is_pct = idx == r_pct
        is_bold = idx in (r_delta, r_pct)
        for c_idx in range(1, 12):
            cell = ws.cell(idx, c_idx)
            cell.border = B_TOTAL if is_pct else B_CELL
            if is_bold:
                cell.font = F_TOTAL
                cell.fill = FILL_SEC
            else:
                cell.font = F_LINK if c_idx in (2, 3, 4) else F_DATA
            if c_idx == 2:
                cell.alignment = AL_RIGHT
                cell.number_format = FMT_PCT if is_pct else FMT_INT
            elif c_idx in (3, 4):
                cell.alignment = AL_RIGHT
                cell.number_format = FMT_PCT if is_pct else FMT_CURR
            else:
                cell.alignment = AL_LEFT
    ws.freeze_panes = "A6"


def render_domain_sheets(wb: Workbook, model: DomainModel, a: SizingAssumptions) -> list[CatalogueEntry]:
    """(Re)create the 5 domain sheets in ``wb``; idempotent because existing domain sheets are replaced."""
    for name in DOMAIN_SHEETS:
        if name in wb.sheetnames:
            del wb[name]
    ws_sum, ws_cat, ws_map, ws_siz, ws_prc = (wb.create_sheet(name) for name in DOMAIN_SHEETS)
    for ws in (ws_sum, ws_cat, ws_map, ws_siz, ws_prc):
        ws.views.sheetView[0].showGridLines = True

    entries, row_map = build_catalogue()
    _write_mapping(ws_map, model)
    siz_end = _write_sizing(ws_siz, model, a, row_map)
    _write_pricing(ws_prc, siz_end)
    cat_end = _write_catalogue(ws_cat, entries)
    _write_summary(ws_sum, cat_end)

    set_widths(
        ws_sum, {"A": 28, "B": 16, "C": 16, "D": 16, "E": 16, "F": 16, "G": 16, "H": 20, "I": 22, "J": 22, "K": 16}
    )
    set_widths(ws_cat, {"A": 32, "B": 14, "C": 20, "D": 12, "E": 16, "F": 22, "G": 20, "H": 22, "I": 22, "J": 28})
    set_widths(ws_map, {"A": 38, "B": 48, "C": 18, "D": 16, "E": 20, "F": 24})
    set_widths(ws_siz, {"A": 14, "B": 20, "C": 12, "D": 16, "E": 22, "F": 32, "G": 16, "H": 40, "I": 16})
    set_widths(
        ws_prc, {"A": 14, "B": 20, "C": 12, "D": 16, "E": 22, "F": 32, "G": 16, "H": 18, "I": 14, "J": 18, "K": 20}
    )
    return entries


def domain_tieouts(
    model: DomainModel, entries: list[CatalogueEntry], prices: PriceTable, a: SizingAssumptions
) -> dict[str, Any]:
    """Independent (non-Excel) domain totals. Summation order matches the original script exactly."""
    summary: list[dict[str, Any]] = []
    tot_slots = 0
    tot_monthly = 0.0
    active = 0
    for dom in ALL_DOMAINS:
        p_slots = dr_slots = np_slots = 0
        p_cost = dr_cost = np_cost = 0.0
        for reg in IN_SCOPE_REGIONS:
            p_s = sum(model.prod_res[(reg, dom, s)] for s in WAVE1_SKUS)
            dr_s = sum(model.dr_res[(reg, dom, s)] for s in WAVE1_SKUS)
            np_s = sum(model.nonprod_res[(reg, dom, s)] for s in WAVE1_SKUS)
            active += sum(1 for v in (p_s, dr_s, np_s) if v > 0)
            for s in WAVE1_SKUS:
                rate_month = hourly_rate(prices, s, reg) * a.hours_per_month
                p_cost += model.prod_res[(reg, dom, s)] * rate_month
                dr_cost += model.dr_res[(reg, dom, s)] * rate_month
                np_cost += model.nonprod_res[(reg, dom, s)] * rate_month
            p_slots += p_s
            dr_slots += dr_s
            np_slots += np_s
        d_slots = p_slots + dr_slots + np_slots
        d_monthly = p_cost + dr_cost + np_cost
        tot_slots += d_slots
        tot_monthly += d_monthly
        summary.append(
            {
                "domain_group": dom,
                "prod_slots": p_slots,
                "drfloor_slots": dr_slots,
                "nonprod_slots": np_slots,
                "total_slots": d_slots,
                "monthly_cost": round(d_monthly, 2),
                "annual_cost": round(d_monthly * 12, 2),
            }
        )
    methods = pd.Series([s.classification_method for s in model.hierarchy]).value_counts()
    return {
        "total_crgs_catalogue": len(entries),
        "active_crgs_catalogue": active,
        "greenfield_crgs_catalogue": len(entries) - active,
        "total_subscriptions_mapped": len(model.hierarchy),
        "classification_method_counts": {str(k): int(v) for k, v in methods.items()},
        "total_domain_reserved_slots": tot_slots,
        "total_domain_monthly_cost": round(tot_monthly, 2),
        "total_domain_annual_cost": round(tot_monthly * 12, 2),
        "domain_breakdown": sorted(summary, key=lambda x: x["monthly_cost"], reverse=True),
    }


def detailed_method_counts(
    hierarchy: list[HierarchySubscription], active_only: dict[str, int] | None = None
) -> Counter[str]:
    """4-way classification split (parsed / parsed (platform) / fuzzy / defaulted), optionally active subs only."""
    return Counter(
        s.detailed_method for s in hierarchy if active_only is None or active_only.get(s.subscription_id, 0) > 0
    )
