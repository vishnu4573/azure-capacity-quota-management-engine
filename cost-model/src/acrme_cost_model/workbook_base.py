"""Regional (pooled) CRG cost model: the 7 base sheets and their independent tie-outs."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Final

import pandas as pd
from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from acrme_cost_model.catalogue import (
    CRG_TYPES,
    DR_BACKS,
    DR_PAIR_ROWS,
    GEOS,
    IN_SCOPE_REGIONS,
    PRODUCTION_MG,
    REGION_CATALOGUE,
    REGIONS_BY_ARM,
    SKU_META,
    WAVE1_SKUS,
    attribution_geo,
)
from acrme_cost_model.inventory import VM_COUNT
from acrme_cost_model.sizing import PriceTable, SizingAssumptions, add_count, dr_reserved, hourly_rate, reserve
from acrme_cost_model.styles import (
    AL_CENTER,
    AL_LEFT,
    AL_RIGHT,
    B_CELL,
    B_KPI,
    F_DATA,
    F_INPUT,
    F_KPI_LBL,
    F_KPI_VAL,
    F_LINK,
    F_NOTE,
    F_PASS,
    F_SEC,
    F_WARN,
    FILL_INPUT,
    FILL_KPI,
    FILL_PASS,
    FILL_SEC,
    FILL_WARN,
    FILL_ZEBRA,
    FMT_CURR,
    FMT_INT,
    FMT_MULT,
    FMT_PCT,
    FMT_RATE,
    autofit_columns,
    set_widths,
    style_banner,
    style_header_row,
    style_total_row,
)

DATA_START: Final[int] = 5
SIZING_ROWS: Final[int] = len(REGION_CATALOGUE) * len(CRG_TYPES) * len(WAVE1_SKUS)
SIZING_END: Final[int] = DATA_START + SIZING_ROWS - 1  # 229 for 15 regions x 3 types x 5 SKUs
PRICE_DATE: Final[str] = "2026-12-09"

RegionSku = tuple[str, str]


@dataclass(slots=True)
class BaseModel:
    """Aggregates and independent reservation arithmetic for the pooled regional model."""

    estate_agg: pd.DataFrame
    gpu_agg: pd.DataFrame
    subs_prod: dict[str, int]
    subs_nonprod: dict[str, int]
    prod_curr: dict[RegionSku, int] = field(default_factory=dict)
    nonprod_curr: dict[RegionSku, int] = field(default_factory=dict)
    prod_res: dict[RegionSku, int] = field(default_factory=dict)
    dr_res: dict[RegionSku, int] = field(default_factory=dict)
    nonprod_res: dict[RegionSku, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RowRefs:
    """Workbook rows other sheets and the tie-outs refer to."""

    est_start: int
    est_end: int
    est_inscope_tot: int
    prc_tot: int
    dr_tot: int
    gpu_tot: int


def compute_base_model(df_sub: pd.DataFrame, assumptions: SizingAssumptions) -> BaseModel:
    """Aggregate the normalised inventory and size Prod / DR-floor / NonProd per region and SKU."""
    w1_df = df_sub[df_sub["is_wave1"]].copy()
    estate = w1_df.groupby(["region_norm", "top_mg", "sku_norm"], as_index=False).agg(
        distinct_subs=("subscription_id", "nunique"),
        resource_count=("resource_count", "sum"),
        current_vms=(VM_COUNT, "sum"),
    )
    estate["geo"] = estate["region_norm"].map(
        lambda r: REGIONS_BY_ARM[r].geo if r in REGIONS_BY_ARM else "Out of Scope"
    )
    estate["in_scope"] = estate["region_norm"].map(lambda r: "Yes" if r in REGIONS_BY_ARM else "No (GAP-09)")
    estate["mapped_crg"] = estate["top_mg"].map(lambda m: "prod / drfloor" if m == PRODUCTION_MG else "nonprod")
    estate = estate.sort_values(
        ["in_scope", "geo", "region_norm", "top_mg", "sku_norm"], ascending=[False, True, True, True, True]
    ).reset_index(drop=True)

    is_prod = w1_df["top_mg"] == PRODUCTION_MG
    subs_prod = {str(k): int(v) for k, v in w1_df[is_prod].groupby("region_norm")["subscription_id"].nunique().items()}
    subs_nonprod = {
        str(k): int(v) for k, v in w1_df[~is_prod].groupby("region_norm")["subscription_id"].nunique().items()
    }

    gpu_agg = (
        df_sub[df_sub["is_gpu"]]
        .groupby(["region_norm", "top_mg", "vm_sku", "resource_type"], as_index=False)
        .agg(
            distinct_subs=("subscription_id", "nunique"),
            resource_count=("resource_count", "sum"),
            desired_capacity=(VM_COUNT, "sum"),
        )
        .sort_values(["region_norm", "top_mg", "vm_sku"])
        .reset_index(drop=True)
    )

    model = BaseModel(estate_agg=estate, gpu_agg=gpu_agg, subs_prod=subs_prod, subs_nonprod=subs_nonprod)
    for rec in estate[estate["in_scope"] == "Yes"].to_dict("records"):
        key = (str(rec["region_norm"]), str(rec["sku_norm"]))
        target = model.prod_curr if rec["top_mg"] == PRODUCTION_MG else model.nonprod_curr
        add_count(target, key, int(rec["current_vms"]))

    for reg in IN_SCOPE_REGIONS:
        for sku in WAVE1_SKUS:
            model.prod_res[(reg, sku)] = reserve(model.prod_curr.get((reg, sku), 0), assumptions.prod_headroom)
            model.nonprod_res[(reg, sku)] = reserve(model.nonprod_curr.get((reg, sku), 0), assumptions.nonprod_headroom)
    for reg in IN_SCOPE_REGIONS:
        for sku in WAVE1_SKUS:
            prod_by_region = {h: model.prod_res[(h, sku)] for h in DR_BACKS[reg]}
            model.dr_res[(reg, sku)] = dr_reserved(prod_by_region, reg, assumptions.drfloor_multiplier)
    return model


def _pct_note(multiplier: float) -> str:
    return f"{round((multiplier - 1) * 100):.0f}%"


def _write_estate(ws: Worksheet, model: BaseModel) -> tuple[int, int, int]:
    style_banner(
        ws,
        "Current VM Estate — Wave 1 SKUs (Cleaned Inventory)",
        "Source: azure-vm-sku-by-subscription.csv cross-validated with azure-management-group-hierarchy.txt"
        " | Metric: vm_count_or_vmss_desired_capacity",
        9,
    )
    style_header_row(
        ws,
        4,
        [
            "Region",
            "Geography",
            "In-Scope",
            "Management Group",
            "Mapped CRG Type",
            "SKU",
            "Distinct Subscriptions",
            "Resource Count",
            "Current VM Count",
        ],
    )
    start = DATA_START
    for i, rec in enumerate(model.estate_agg.to_dict("records")):
        row = start + i
        in_scope = rec["in_scope"] == "Yes"
        vals = [
            rec["region_norm"],
            rec["geo"],
            rec["in_scope"],
            rec["top_mg"],
            rec["mapped_crg"],
            rec["sku_norm"],
            int(rec["distinct_subs"]),
            int(rec["resource_count"]),
            int(rec["current_vms"]),
        ]
        for c_idx, value in enumerate(vals, 1):
            cell = ws.cell(row, c_idx, value)
            cell.font = F_DATA if in_scope else F_WARN
            cell.border = B_CELL
            if not in_scope:
                cell.fill = FILL_WARN
            elif i % 2 == 1:
                cell.fill = FILL_ZEBRA
            if c_idx >= 7:
                cell.alignment = AL_RIGHT
                cell.number_format = FMT_INT
            else:
                cell.alignment = AL_CENTER if c_idx == 3 else AL_LEFT
    end = start + len(model.estate_agg) - 1
    tot = end + 1
    ws.cell(tot, 1, "Total (All Observed Wave 1)")
    ws.cell(tot, 8, f"=SUM(H{start}:H{end})").number_format = FMT_INT
    ws.cell(tot, 9, f"=SUM(I{start}:I{end})").number_format = FMT_INT
    style_total_row(ws, tot, 9, right_cols=range(7, 10))
    inscope_tot = tot + 1
    ws.cell(inscope_tot, 1, "Total (In-Scope Regions Only)")
    ws.cell(inscope_tot, 8, f'=SUMIF(C{start}:C{end},"Yes",H{start}:H{end})').number_format = FMT_INT
    ws.cell(inscope_tot, 9, f'=SUMIF(C{start}:C{end},"Yes",I{start}:I{end})').number_format = FMT_INT
    style_total_row(ws, inscope_tot, 9, right_cols=range(7, 10), fill=FILL_SEC)
    ws.freeze_panes = "A5"
    return start, end, inscope_tot


def _write_skus(ws: Worksheet, prices: PriceTable) -> None:
    style_banner(
        ws,
        "Wave 1 SKU Specifications & Official Azure Retail Hourly Rates (USD/hr)",
        "Source: Azure Retail Prices API (api-version=2023-01-01-preview, Linux Pay-As-You-Go, USD/hr,"
        f" retrieved {PRICE_DATE})."
        " ODCR inherits underlying on-demand VM rate.",
        7 + len(IN_SCOPE_REGIONS),
    )
    style_header_row(
        ws, 4, ["SKU", "Family", "vCPU", "RAM (GiB)", "Temp Disk", "Workload Class", "Priority", *IN_SCOPE_REGIONS]
    )
    for i, spec in enumerate(SKU_META):
        row = 5 + i
        vals: tuple[str | int | float, ...] = (
            spec.sku,
            spec.family,
            spec.vcpu,
            spec.ram_gib,
            spec.temp_disk,
            spec.workload_class,
            spec.priority,
        )
        for c_idx, value in enumerate(vals, 1):
            cell = ws.cell(row, c_idx, value)
            cell.font = F_DATA
            cell.border = B_CELL
            cell.alignment = AL_CENTER if c_idx in (2, 3, 4, 5, 7) else AL_LEFT
            if i % 2 == 1:
                cell.fill = FILL_ZEBRA
        for r_idx, reg in enumerate(IN_SCOPE_REGIONS):
            cell = ws.cell(row, 8 + r_idx, hourly_rate(prices, spec.sku, reg))
            cell.font = F_INPUT
            cell.border = B_CELL
            cell.alignment = AL_RIGHT
            cell.number_format = FMT_RATE
            if i % 2 == 1:
                cell.fill = FILL_ZEBRA

    prem_hdr_row = 12
    ws.cell(prem_hdr_row - 1, 1, "Regional Pricing Premium vs. East US 2 Base Rate (%)").font = F_SEC
    style_header_row(ws, prem_hdr_row, ["SKU", "East US 2 Base ($/hr)", *IN_SCOPE_REGIONS])
    for i in range(len(SKU_META)):
        row = prem_hdr_row + 1 + i
        src_row = 5 + i
        c1 = ws.cell(row, 1, f"=A{src_row}")
        c2 = ws.cell(row, 2, f"=H{src_row}")
        c1.font, c1.border, c1.alignment = F_DATA, B_CELL, AL_LEFT
        c2.font, c2.border, c2.alignment, c2.number_format = F_DATA, B_CELL, AL_RIGHT, FMT_RATE
        for r_idx in range(len(IN_SCOPE_REGIONS)):
            src_col = get_column_letter(8 + r_idx)
            cell = ws.cell(row, 3 + r_idx, f"=IF($B{row}=0,0,({src_col}{src_row}-$B{row})/$B{row})")
            cell.font, cell.border, cell.alignment, cell.number_format = F_DATA, B_CELL, AL_RIGHT, FMT_PCT
            if i % 2 == 1:
                cell.fill = FILL_ZEBRA
    ws.freeze_panes = "B5"


def _write_sizing(ws: Worksheet, model: BaseModel, a: SizingAssumptions, est_start: int, est_end: int) -> int:
    style_banner(
        ws,
        "CRG Reservation Sizing by Region, CRG Type, and Wave 1 SKU",
        f"Formulas: Prod = ROUNDUP(Prod_MG * {a.prod_headroom:.2f}, 0)"
        f" | DR-Floor = {a.drfloor_multiplier:.2f}x paired Prod"
        f" Reserved | NonProd = ROUNDUP((Dev+NonProd_MG) * {a.nonprod_headroom:.2f}, 0) | Ordinal threshold ="
        f" {a.ordinal_consumer_threshold} consumers",
        12,
    )
    style_header_row(
        ws,
        4,
        [
            "Geography",
            "Region",
            "Shortcode",
            "CRG Type",
            "CRG Name",
            "SKU",
            "Current Count",
            "Sizing Formula / Basis",
            "Reserved Count",
            "Active Consumers (Subs)",
            "Ordinal",
            "CRGs Needed",
        ],
    )
    est = f"Estate!$I${est_start}:$I${est_end},Estate!$A${est_start}:$A${est_end}"
    mg_col = f"Estate!$D${est_start}:$D${est_end}"
    sku_col = f"Estate!$F${est_start}:$F${est_end}"
    rng = f"{DATA_START}:$"
    row = DATA_START
    for region in REGION_CATALOGUE:
        reg = region.arm
        for crg_type in CRG_TYPES:
            if reg == "switzerlandnorth" and crg_type == "drfloor":
                crg_name = "crg-eu-swn-drfloor-me-01"
            else:
                crg_name = f"crg-{region.geo_code}-{region.shortcode}-{crg_type}-01"
            row_geo = attribution_geo(region, crg_type)
            backed = DR_BACKS[reg]
            if crg_type == "prod":
                consumers = model.subs_prod.get(reg, 0)
                basis = f"ROUNDUP(Prod MG * {a.prod_headroom:.2f}, 0)"
            elif crg_type == "drfloor":
                consumers = sum(model.subs_prod.get(h, 0) for h in backed)
                basis = (
                    (f"{a.drfloor_multiplier:.2f}x Prod Reserved from " + " + ".join(backed))
                    if backed
                    else ("No paired home region (DR in sibling/EU)")
                )
            else:
                consumers = model.subs_nonprod.get(reg, 0)
                basis = f"ROUNDUP((Dev + NonProd MG) * {a.nonprod_headroom:.2f}, 0)"

            for sku in WAVE1_SKUS:
                for c_idx, value in enumerate((row_geo, reg, region.shortcode, crg_type, crg_name, sku), 1):
                    ws.cell(row, c_idx, value)
                if crg_type == "prod":
                    ws.cell(row, 7, f'=SUMIFS({est},B{row},{mg_col},"Production",{sku_col},F{row})')
                    ws.cell(row, 9, f"=IF(G{row}=0,0,ROUNDUP(G{row}*Summary!$C$5,0))")
                elif crg_type == "drfloor":
                    ws.cell(row, 7, 0)  # steady-state DR-floor occupied by Dev/Test; sized off paired Prod
                    if not backed:
                        ws.cell(row, 9, 0)
                    else:
                        terms = [
                            f'SUMIFS($I${rng}I${SIZING_END},$B${rng}B${SIZING_END},"{h}",'
                            f'$D${rng}D${SIZING_END},"prod",$F${rng}F${SIZING_END},F{row})'
                            for h in backed
                        ]
                        ws.cell(row, 9, f"=ROUNDUP(({' + '.join(terms)})*Summary!$C$6,0)")
                else:
                    ws.cell(
                        row,
                        7,
                        f'=SUMIFS({est},B{row},{mg_col},"Development",{sku_col},F{row})'
                        f'+SUMIFS({est},B{row},{mg_col},"Non-Production",{sku_col},F{row})',
                    )
                    ws.cell(row, 9, f"=IF(G{row}=0,0,ROUNDUP(G{row}*Summary!$C$7,0))")
                ws.cell(row, 8, basis)
                ws.cell(row, 10, consumers)
                ws.cell(
                    row,
                    11,
                    f'=IF(I{row}=0,"N/A",IF(J{row}<=Summary!$C$9,"-01","-01 to -" & '
                    f'TEXT(ROUNDUP(J{row}/Summary!$C$9,0),"00")))',
                )
                ws.cell(row, 12, f"=IF(I{row}=0,0,MAX(1,ROUNDUP(J{row}/Summary!$C$9,0)))")
                for c_idx in range(1, 13):
                    cell = ws.cell(row, c_idx)
                    cell.border = B_CELL
                    if (row - DATA_START) % 2 == 1:
                        cell.fill = FILL_ZEBRA
                    if c_idx == 7 and crg_type in ("prod", "nonprod"):
                        cell.font = F_LINK
                    elif c_idx == 10:
                        cell.font = F_INPUT
                    else:
                        cell.font = F_DATA
                    if c_idx in (7, 9, 10, 12):
                        cell.alignment = AL_RIGHT
                        cell.number_format = FMT_INT
                    else:
                        cell.alignment = AL_CENTER if c_idx in (3, 4, 11) else AL_LEFT
                row += 1
    siz_end = row - 1
    if siz_end != SIZING_END:
        raise AssertionError(f"expected sizing end row {SIZING_END}, got {siz_end}")
    tot = siz_end + 1
    ws.cell(tot, 1, "Total (All In-Scope Regions & CRG Types)")
    ws.cell(tot, 7, f"=SUM(G5:G{siz_end})").number_format = FMT_INT
    ws.cell(tot, 9, f"=SUM(I5:I{siz_end})").number_format = FMT_INT
    style_total_row(ws, tot, 12, right_cols=(7, 9, 10, 12))
    ws.freeze_panes = "A5"
    return siz_end


def _write_pricing(ws: Worksheet, a: SizingAssumptions, siz_end: int) -> int:
    style_banner(
        ws,
        "CRG Monthly & Annualized Cost Model (Azure Retail Pay-As-You-Go, USD)",
        f"Formula: Monthly Cost = Reserved Count * Regional Hourly Rate * {a.hours_per_month} hrs/mo | Hourly rates"
        " dynamically looked up from Wave1 SKUs sheet (Linux PAYG, USD)",
        10,
    )
    style_header_row(
        ws,
        4,
        [
            "Geography",
            "Region",
            "CRG Type",
            "CRG Name",
            "SKU",
            "Reserved Count",
            "Hourly Rate ($/hr)",
            "Hours / Month",
            "Monthly Cost ($)",
            "Annualized Cost ($)",
        ],
    )
    for idx in range(DATA_START, siz_end + 1):
        for c_idx, src in enumerate(("A", "B", "D", "E", "F", "I"), 1):
            ws.cell(idx, c_idx, f"='CRG Sizing'!{src}{idx}")
        ws.cell(
            idx,
            7,
            f"=INDEX('Wave1 SKUs'!$H$5:$V$9,MATCH(E{idx},'Wave1 SKUs'!$A$5:$A$9,0),"
            f"MATCH(B{idx},'Wave1 SKUs'!$H$4:$V$4,0))",
        )
        ws.cell(idx, 8, "=Summary!$C$8")
        ws.cell(idx, 9, f"=F{idx}*G{idx}*H{idx}")
        ws.cell(idx, 10, f"=I{idx}*12")
        for c_idx in range(1, 11):
            cell = ws.cell(idx, c_idx)
            cell.border = B_CELL
            if (idx - DATA_START) % 2 == 1:
                cell.fill = FILL_ZEBRA
            cell.font = F_LINK if c_idx <= 8 else F_DATA
            if c_idx in (6, 8):
                cell.alignment, cell.number_format = AL_RIGHT, FMT_INT
            elif c_idx == 7:
                cell.alignment, cell.number_format = AL_RIGHT, FMT_RATE
            elif c_idx in (9, 10):
                cell.alignment, cell.number_format = AL_RIGHT, FMT_CURR
            else:
                cell.alignment = AL_CENTER if c_idx == 3 else AL_LEFT
    tot = siz_end + 1
    ws.cell(tot, 1, "Total (All In-Scope CRGs)")
    ws.cell(tot, 6, f"=SUM(F5:F{siz_end})").number_format = FMT_INT
    ws.cell(tot, 9, f"=SUM(I5:I{siz_end})").number_format = FMT_CURR
    ws.cell(tot, 10, f"=SUM(J5:J{siz_end})").number_format = FMT_CURR
    style_total_row(ws, tot, 10, right_cols=(6, 9, 10))
    ws.freeze_panes = "A5"
    return tot


def _write_dr_pairs(ws: Worksheet, siz_end: int) -> int:
    style_banner(
        ws,
        "DR Geography Pairing & Capacity Contract Verification",
        "Capacity Contract: Failover DR-Floor Reserved >= Home Prod Reserved (Delta >= 0) | Note: South Central US"
        " DR-Floor backs both East US and Central US Prod.",
        10,
    )
    style_header_row(
        ws,
        4,
        [
            "Geography",
            "Home Region",
            "Failover Region",
            "Pairing Notes",
            "Home Prod Current",
            "Home Prod Reserved",
            "Failover DR-Floor Reserved",
            "Delta (DR-Floor - Prod)",
            "Contract Status",
            "Failover DR-Floor Monthly ($)",
        ],
    )
    siz = f"'CRG Sizing'!$B$5:$B${siz_end}"
    typ = f"'CRG Sizing'!$D$5:$D${siz_end}"
    start = DATA_START
    for i, pair in enumerate(DR_PAIR_ROWS):
        r = start + i
        for c_idx, value in enumerate((pair.geo, pair.home, pair.failover, pair.notes), 1):
            ws.cell(r, c_idx, value)
        ws.cell(r, 5, f"=SUMIFS('CRG Sizing'!$G$5:$G${siz_end},{siz},B{r},{typ},\"prod\")")
        ws.cell(r, 6, f"=SUMIFS('CRG Sizing'!$I$5:$I${siz_end},{siz},B{r},{typ},\"prod\")")
        if pair.failover == "southcentralus" and pair.home == "eastus":
            # East US has no Prod; its share of the southcentralus DR-floor is its own Prod reserved.
            ws.cell(r, 7, f"=SUMIFS('CRG Sizing'!$I$5:$I${siz_end},{siz},B{r},{typ},\"prod\")*Summary!$C$6")
            ws.cell(r, 10, 0)
        else:
            ws.cell(r, 7, f"=SUMIFS('CRG Sizing'!$I$5:$I${siz_end},{siz},C{r},{typ},\"drfloor\")")
            ws.cell(
                r,
                10,
                f"=SUMIFS('CRG Pricing'!$I$5:$I${siz_end},'CRG Pricing'!$B$5:$B${siz_end},C{r},"
                f"'CRG Pricing'!$C$5:$C${siz_end},\"drfloor\")",
            )
        ws.cell(r, 8, f"=G{r}-F{r}")
        ws.cell(r, 9, f'=IF(H{r}>=0,"PASS","VIOLATION")')
        for c_idx in range(1, 11):
            cell = ws.cell(r, c_idx)
            cell.border = B_CELL
            if i % 2 == 1:
                cell.fill = FILL_ZEBRA
            if c_idx in (5, 6, 7, 10):
                cell.font, cell.alignment = F_LINK, AL_RIGHT
                cell.number_format = FMT_CURR if c_idx == 10 else FMT_INT
            elif c_idx == 8:
                cell.font, cell.alignment, cell.number_format = F_DATA, AL_RIGHT, FMT_INT
            elif c_idx == 9:
                cell.font, cell.fill, cell.alignment = F_PASS, FILL_PASS, AL_CENTER
            else:
                cell.font, cell.alignment = F_DATA, AL_LEFT
    end = start + len(DR_PAIR_ROWS) - 1
    tot = end + 1
    ws.cell(tot, 1, "Total (All DR Pairs)")
    for col in "EFG":
        ws.cell(tot, " ABCDEFGHIJ".index(col), f"=SUM({col}{start}:{col}{end})").number_format = FMT_INT
    ws.cell(tot, 8, f"=G{tot}-F{tot}").number_format = FMT_INT
    ws.cell(tot, 9, f'=IF(H{tot}>=0,"ALL PASS","CHECK")')
    ws.cell(tot, 10, f"=SUM(J{start}:J{end})").number_format = FMT_CURR
    style_total_row(ws, tot, 10, right_cols=(5, 6, 7, 8, 10), center_cols=(9,))
    ws.freeze_panes = "A5"
    return tot


def gpu_note(sku: str) -> str:
    """ODCR / Phase 4 note for a GPU SKU (GAP-06)."""
    if "H100" in sku or sku.startswith("Standard_ND"):
        return "Deferred Phase 4 — Listed unsupported for standard ODCR (GAP-06)"
    if "A10" in sku or "T4" in sku:
        return "Deferred Phase 4 — Series listed ODCR-supported; verify SKU/zone"
    return "Deferred Phase 4 — Verify ODCR eligibility"


def _write_gpu(ws: Worksheet, model: BaseModel) -> int:
    style_banner(
        ws,
        "GPU VM Inventory — Excluded from Wave 1 CRG Sizing (Deferred to Phase 4)",
        "Tracked for Phase 4 planning only. Note: Standard_NC40ads_H100_v5 / NCads H100 v5-series & ND-series are"
        " listed as unsupported for standard ODCR in Microsoft docs (GAP-06).",
        9,
    )
    style_header_row(
        ws,
        4,
        [
            "Region",
            "In-Scope Region?",
            "Management Group",
            "GPU SKU",
            "Resource Type",
            "Distinct Subscriptions",
            "Resource Count (VMSS/VM)",
            "Desired Capacity (VMs)",
            "ODCR / Phase 4 Notes",
        ],
    )
    start = DATA_START
    for i, rec in enumerate(model.gpu_agg.to_dict("records")):
        row = start + i
        sku = str(rec["vm_sku"])
        in_sc = "Yes" if rec["region_norm"] in REGIONS_BY_ARM else "No (Out of Catalogue)"
        vals = [
            rec["region_norm"],
            in_sc,
            rec["top_mg"],
            sku,
            rec["resource_type"],
            int(rec["distinct_subs"]),
            int(rec["resource_count"]),
            int(rec["desired_capacity"]),
            gpu_note(sku),
        ]
        for c_idx, value in enumerate(vals, 1):
            cell = ws.cell(row, c_idx, value)
            cell.font, cell.border = F_DATA, B_CELL
            if i % 2 == 1:
                cell.fill = FILL_ZEBRA
            if c_idx in (6, 7, 8):
                cell.alignment, cell.number_format = AL_RIGHT, FMT_INT
            else:
                cell.alignment = AL_CENTER if c_idx in (2, 5) else AL_LEFT
    end = start + len(model.gpu_agg) - 1
    tot = end + 1
    ws.cell(tot, 1, "Total GPU Inventory (Excluded from Wave 1)")
    ws.cell(tot, 7, f"=SUM(G{start}:G{end})").number_format = FMT_INT
    ws.cell(tot, 8, f"=SUM(H{start}:H{end})").number_format = FMT_INT
    style_total_row(ws, tot, 9, right_cols=(6, 7, 8))
    ws.freeze_panes = "A5"
    return tot


def _style_summary_table_row(
    ws: Worksheet,
    r: int,
    i: int,
    link_cols: tuple[int, ...],
    int_cols: tuple[int, ...],
    curr_cols: tuple[int, ...],
    pct_cols: tuple[int, ...] = (),
    center_cols: tuple[int, ...] = (),
) -> None:
    for c_idx in range(1, 11):
        cell = ws.cell(r, c_idx)
        cell.border = B_CELL
        if i % 2 == 1:
            cell.fill = FILL_ZEBRA
        cell.font = F_LINK if c_idx in link_cols else F_DATA
        if c_idx in int_cols:
            cell.alignment, cell.number_format = AL_RIGHT, FMT_INT
        elif c_idx in curr_cols:
            cell.alignment, cell.number_format = AL_RIGHT, FMT_CURR
        elif c_idx in pct_cols:
            cell.alignment, cell.number_format = AL_RIGHT, FMT_PCT
        else:
            cell.alignment = AL_CENTER if c_idx in center_cols else AL_LEFT


def _breakdown_table(
    ws: Worksheet,
    *,
    title_row: int,
    title: str,
    label: str,
    keys: tuple[str, ...],
    key_col: str,
    siz_end: int,
    total_label: str,
) -> None:
    """Summary tables 1 and 2: reservations and monthly cost per key x CRG type."""
    ws.cell(title_row, 1, title).font = F_SEC
    style_header_row(
        ws,
        title_row + 1,
        [
            label,
            "Prod Reserved",
            "DR-Floor Reserved",
            "NonProd Reserved",
            "Total Reserved",
            "Prod Monthly ($)",
            "DR-Floor Monthly ($)",
            "NonProd Monthly ($)",
            "Total Monthly ($)",
            "Share of Cost",
        ],
    )
    start = title_row + 2
    tot = start + len(keys)
    p = f"'CRG Pricing'!${key_col}$5:${key_col}${siz_end}"
    typ = f"'CRG Pricing'!$C$5:$C${siz_end}"
    for i, key in enumerate(keys):
        r = start + i
        ws.cell(r, 1, key)
        for offset, crg_type in enumerate(CRG_TYPES):
            ws.cell(r, 2 + offset, f"=SUMIFS('CRG Pricing'!$F$5:$F${siz_end},{p},A{r},{typ},\"{crg_type}\")")
            ws.cell(r, 6 + offset, f"=SUMIFS('CRG Pricing'!$I$5:$I${siz_end},{p},A{r},{typ},\"{crg_type}\")")
        ws.cell(r, 5, f"=SUM(B{r}:D{r})")
        ws.cell(r, 9, f"=SUM(F{r}:H{r})")
        ws.cell(r, 10, f"=IF($I${tot}=0,0,I{r}/$I${tot})")
        _style_summary_table_row(ws, r, i, (2, 3, 4, 6, 7, 8), (2, 3, 4, 5), (6, 7, 8, 9), (10,))
    ws.cell(tot, 1, total_label)
    for c_idx in range(2, 11):
        col = get_column_letter(c_idx)
        ws.cell(tot, c_idx, f"=SUM({col}{start}:{col}{tot - 1})")
    fmts = {**dict.fromkeys((2, 3, 4, 5), FMT_INT), **dict.fromkeys((6, 7, 8, 9), FMT_CURR), 10: FMT_PCT}
    style_total_row(ws, tot, 10, right_cols=range(2, 11), formats=fmts)


def _write_summary(ws: Worksheet, a: SizingAssumptions, refs: RowRefs, siz_end: int) -> None:
    style_banner(
        ws,
        "ACRME Phase 2 — Azure Capacity Reservation Group (CRG) Cost & Sizing Model",
        "Wave 1 SKUs (D8ads_v5, D4ads_v5, E8ads_v5, E4ads_v5, D8as_v5) | Official Azure Retail Pay-As-You-Go Rates"
        " (USD, Dec 2026) | GPU SKUs Deferred to Phase 4",
        10,
    )
    ws.cell(4, 1, "Model Assumptions & Sizing Parameters").font = F_SEC
    ws.merge_cells("A4:D4")
    assumptions: list[tuple[str, float, str, str]] = [
        (
            "Prod Headroom Multiplier",
            a.prod_headroom,
            FMT_MULT,
            f"{_pct_note(a.prod_headroom)} growth headroom above current Production MG Wave 1 VMs",
        ),
        (
            "DR-Floor Multiplier",
            a.drfloor_multiplier,
            FMT_MULT,
            f"{a.drfloor_multiplier:.1f}x mirror of paired Home Prod CRG reservation"
            " (model input, not a fixed DR policy)",
        ),
        (
            "NonProd Headroom Multiplier",
            a.nonprod_headroom,
            FMT_MULT,
            f"{_pct_note(a.nonprod_headroom)} headroom above current Dev + Non-Production MG Wave 1 VMs",
        ),
        ("Billing Hours per Month", a.hours_per_month, FMT_INT, "Standard Azure monthly hour basis (8,760 / 12)"),
        (
            "Ordinal Consumer Threshold",
            a.ordinal_consumer_threshold,
            FMT_INT,
            f"Create next ordinal (-02) above {a.ordinal_consumer_threshold} consumers (Azure Preview limit = 100)",
        ),
        ("Domain Group Ceiling", a.domain_group_ceiling, FMT_INT, "Maximum platform domain groups per region"),
    ]
    for idx, (label, value, fmt, note) in enumerate(assumptions, 5):
        c_lbl = ws.cell(idx, 1, label)
        ws.merge_cells(start_row=idx, start_column=1, end_row=idx, end_column=2)
        c_val = ws.cell(idx, 3, value)
        c_note = ws.cell(idx, 4, note)
        ws.merge_cells(start_row=idx, start_column=4, end_row=idx, end_column=5)
        c_lbl.font, c_lbl.fill, c_lbl.border, c_lbl.alignment = F_DATA, FILL_ZEBRA, B_CELL, AL_LEFT
        c_val.font, c_val.fill, c_val.border, c_val.alignment = F_INPUT, FILL_INPUT, B_CELL, AL_RIGHT
        c_val.number_format = fmt
        c_note.font, c_note.border, c_note.alignment = F_NOTE, B_CELL, AL_LEFT

    ws.cell(4, 7, "Executive Headline Metrics (Wave 1, In-Scope)").font = F_SEC
    ws.merge_cells("G4:J4")
    kpis = [
        ("Current Wave 1 VMs (In-Scope)", f"=Estate!I{refs.est_inscope_tot}", FMT_INT),
        ("Total Reserved Slots (Prod + DR + NonProd)", f"='CRG Pricing'!F{refs.prc_tot}", FMT_INT),
        ("Total Monthly Cost (USD, PAYG)", f"='CRG Pricing'!I{refs.prc_tot}", FMT_CURR),
        ("Total Annualized Cost (USD, PAYG)", f"='CRG Pricing'!J{refs.prc_tot}", FMT_CURR),
        ("DR Capacity Contract Status", f"='DR Pairs'!I{refs.dr_tot}", "@"),
        ("GPU VMs Deferred (Phase 4)", f"='GPU Excluded'!H{refs.gpu_tot}", FMT_INT),
    ]
    for idx, (label, formula, fmt) in enumerate(kpis, 5):
        ws.merge_cells(start_row=idx, start_column=7, end_row=idx, end_column=8)
        ws.merge_cells(start_row=idx, start_column=9, end_row=idx, end_column=10)
        status = fmt == "@"
        c_l = ws.cell(idx, 7, label)
        c_v = ws.cell(idx, 9, formula)
        c_l.font, c_l.fill, c_l.border, c_l.alignment = F_KPI_LBL, FILL_KPI, B_KPI, AL_LEFT
        c_v.font = F_PASS if status else F_KPI_VAL
        c_v.fill = FILL_PASS if status else FILL_KPI
        c_v.border = B_CELL
        c_v.alignment = AL_CENTER if status else AL_RIGHT
        c_v.number_format = fmt

    _breakdown_table(
        ws,
        title_row=12,
        title="1. Total Reservations & Monthly Cost by Geography and CRG Type",
        label="Geography",
        keys=GEOS,
        key_col="A",
        siz_end=siz_end,
        total_label="Total (All Geographies)",
    )
    _breakdown_table(
        ws,
        title_row=22,
        title="2. Total Reservations & Monthly Cost by Wave 1 SKU",
        label="Wave 1 SKU",
        keys=WAVE1_SKUS,
        key_col="E",
        siz_end=siz_end,
        total_label="Total (All Wave 1 SKUs)",
    )

    ws.cell(31, 1, "3. Regional CRG Footprint, Ordinal Count & Monthly Cost").font = F_SEC
    style_header_row(
        ws,
        32,
        [
            "Geography",
            "Region",
            "Display Name",
            "Prod Reserved",
            "DR-Floor Reserved",
            "NonProd Reserved",
            "Total Reserved",
            "Active CRG Count",
            "Max Ordinal",
            "Monthly Cost ($)",
        ],
    )
    start = 33
    b = f"'CRG Pricing'!$B$5:$B${siz_end}"
    typ = f"'CRG Pricing'!$C$5:$C${siz_end}"
    for i, region in enumerate(REGION_CATALOGUE):
        r = start + i
        ws.cell(r, 1, region.geo)
        ws.cell(r, 2, region.arm)
        ws.cell(r, 3, region.display)
        for offset, crg_type in enumerate(CRG_TYPES):
            ws.cell(r, 4 + offset, f"=SUMIFS('CRG Pricing'!$F$5:$F${siz_end},{b},B{r},{typ},\"{crg_type}\")")
        ws.cell(r, 7, f"=SUM(D{r}:F{r})")
        ws.cell(r, 8, f"=IF(D{r}>0,1,0)+IF(E{r}>0,1,0)+IF(F{r}>0,1,0)")
        ws.cell(r, 9, f'=IF(G{r}=0,"None (Zero Inventory)","-01 Only")')
        ws.cell(r, 10, f"=SUMIFS('CRG Pricing'!$I$5:$I${siz_end},{b},B{r})")
        _style_summary_table_row(ws, r, i, (4, 5, 6, 10), (4, 5, 6, 7, 8), (10,), center_cols=(9,))
    tot = start + len(REGION_CATALOGUE)
    ws.cell(tot, 1, f"Total ({len(REGION_CATALOGUE)} In-Scope Regions)")
    for c_idx in (4, 5, 6, 7, 8, 10):
        col = get_column_letter(c_idx)
        ws.cell(tot, c_idx, f"=SUM({col}{start}:{col}{tot - 1})")
    ws.cell(tot, 9, "-01 Only")
    fmts = {**dict.fromkeys((4, 5, 6, 7, 8), FMT_INT), 10: FMT_CURR}
    style_total_row(ws, tot, 10, right_cols=(4, 5, 6, 7, 8, 10), center_cols=(9,), formats=fmts)
    ws.freeze_panes = "A4"


def render_base_workbook(model: BaseModel, prices: PriceTable, a: SizingAssumptions) -> tuple[Workbook, RowRefs]:
    """Build the 7-sheet pooled regional workbook."""
    wb = Workbook()
    ws_sum = wb.active
    if ws_sum is None:  # pragma: no cover - a new Workbook always has an active sheet
        raise RuntimeError("workbook has no active sheet")
    ws_sum.title = "Summary"
    ws_est = wb.create_sheet("Estate")
    ws_siz = wb.create_sheet("CRG Sizing")
    ws_prc = wb.create_sheet("CRG Pricing")
    ws_drp = wb.create_sheet("DR Pairs")
    ws_sku = wb.create_sheet("Wave1 SKUs")
    ws_gpu = wb.create_sheet("GPU Excluded")
    for ws in wb.worksheets:
        ws.views.sheetView[0].showGridLines = True

    est_start, est_end, est_inscope_tot = _write_estate(ws_est, model)
    _write_skus(ws_sku, prices)
    siz_end = _write_sizing(ws_siz, model, a, est_start, est_end)
    prc_tot = _write_pricing(ws_prc, a, siz_end)
    dr_tot = _write_dr_pairs(ws_drp, siz_end)
    gpu_tot = _write_gpu(ws_gpu, model)
    refs = RowRefs(est_start, est_end, est_inscope_tot, prc_tot, dr_tot, gpu_tot)
    _write_summary(ws_sum, a, refs, siz_end)

    for ws in wb.worksheets:
        autofit_columns(ws)
    set_widths(ws_sum, {"A": 24, "B": 18, "C": 20, "D": 18, "E": 18, "F": 18, "G": 18, "H": 18, "I": 22, "J": 18})
    set_widths(ws_siz, {"E": 26, "H": 42})
    set_widths(ws_prc, {"D": 26})
    set_widths(ws_drp, {"D": 52})
    set_widths(ws_gpu, {"I": 54})
    return wb, refs


def base_tieouts(model: BaseModel, refs: RowRefs, prices: PriceTable, a: SizingAssumptions) -> dict[str, Any]:
    """Independent (non-Excel) totals used to verify the workbook formulas."""
    hours = a.hours_per_month

    def cost(res: dict[RegionSku, int]) -> float:
        return sum(res[(r, s)] * hourly_rate(prices, s, r) * hours for r in IN_SCOPE_REGIONS for s in WAVE1_SKUS)

    tot_prod_res = sum(model.prod_res.values())
    tot_dr_res = sum(model.dr_res.values())
    tot_np_res = sum(model.nonprod_res.values())
    prod_cost, dr_cost, np_cost = cost(model.prod_res), cost(model.dr_res), cost(model.nonprod_res)
    all_cost = prod_cost + dr_cost + np_cost
    return {
        "est_inscope_row": refs.est_inscope_tot,
        "prc_tot_row": refs.prc_tot,
        "dr_tot_row": refs.dr_tot,
        "gpu_tot_row": refs.gpu_tot,
        "tot_curr_inscope": sum(model.prod_curr.values()) + sum(model.nonprod_curr.values()),
        "tot_curr_all_w1": int(model.estate_agg["current_vms"].sum()),
        "tot_prod_res": tot_prod_res,
        "tot_dr_res": tot_dr_res,
        "tot_np_res": tot_np_res,
        "tot_all_res": tot_prod_res + tot_dr_res + tot_np_res,
        "tot_prod_cost": round(prod_cost, 2),
        "tot_dr_cost": round(dr_cost, 2),
        "tot_np_cost": round(np_cost, 2),
        "tot_all_cost": round(all_cost, 2),
        "tot_annual_cost": round(all_cost * 12, 2),
        "tot_gpu_desired": int(model.gpu_agg["desired_capacity"].sum()),
        "tot_gpu_resources": int(model.gpu_agg["resource_count"].sum()),
    }
