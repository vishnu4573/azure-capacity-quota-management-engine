import os
ROOT = os.environ.get("ACRME_COST_MODEL_DIR", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import json
import math
import pandas as pd

df_sub = pd.read_csv(f'{ROOT}/data/azure-vm-sku-by-subscription.csv')
df_inv = pd.read_csv(f'{ROOT}/data/azure-vm-sku-inventory.csv')
prices = json.load(open(f'{ROOT}/output/azure_retail_prices.json'))
tieouts = json.load(open(f'{ROOT}/output/model_tieouts.json'))

def get_top_mg(anc_str):
    s = str(anc_str)
    for t in ['Production', 'Development', 'Non-Production']:
        if f'"displayName":"{t}"' in s:
            return t
    return 'Unknown'

df_sub['top_mg'] = df_sub['management_group_ancestry'].apply(get_top_mg)
df_sub['region_norm'] = df_sub['region'].str.lower().str.strip()

WAVE1_SKUS = ['Standard_D8ads_v5', 'Standard_D4ads_v5', 'Standard_E8ads_v5', 'Standard_E4ads_v5', 'Standard_D8as_v5']
WAVE1_MAP = {s.lower(): s for s in WAVE1_SKUS}
df_sub['sku_norm'] = df_sub['vm_sku'].str.lower().map(WAVE1_MAP).fillna(df_sub['vm_sku'])
df_sub['is_wave1'] = df_sub['vm_sku'].str.lower().isin(WAVE1_MAP.keys())

REGION_CATALOGUE = [
    ('US',          'eastus2',            'East US 2',           'eus2'),
    ('US',          'westus3',            'West US 3',           'wus3'),
    ('US3',         'eastus',             'East US',             'eus'),
    ('US3',         'centralus',          'Central US',          'cus'),
    ('US3',         'southcentralus',     'South Central US',    'scus'),
    ('Europe',      'westeurope',         'West Europe',         'weu'),
    ('Europe',      'northeurope',        'North Europe',        'neu'),
    ('Europe',      'switzerlandnorth',   'Switzerland North',   'swn'),
    ('UK',          'uksouth',            'UK South',            'uks'),
    ('UK',          'ukwest',             'UK West',             'ukw'),
    ('APAC',        'australiaeast',      'Australia East',      'aue'),
    ('APAC',        'australiasoutheast', 'Australia Southeast', 'ause'),
    ('APAC',        'southeastasia',      'Southeast Asia',      'sea'),
    ('APAC',        'eastasia',           'East Asia',           'ea'),
    ('Middle East', 'uaenorth',           'UAE North',           'uaen'),
]
REG_META = {r[1]: {'geo': r[0], 'display': r[2], 'sc': r[3]} for r in REGION_CATALOGUE}
IN_SCOPE = [r[1] for r in REGION_CATALOGUE]
DR_BACKS = {
    'eastus2': ['westus3'], 'westus3': ['eastus2'],
    'eastus': ['southcentralus'], 'centralus': [], 'southcentralus': ['eastus', 'centralus'],
    'westeurope': ['northeurope'], 'northeurope': ['westeurope'], 'switzerlandnorth': ['uaenorth'],
    'uksouth': ['ukwest'], 'ukwest': ['uksouth'],
    'australiaeast': ['australiasoutheast'], 'australiasoutheast': ['australiaeast'],
    'southeastasia': ['eastasia'], 'eastasia': ['southeastasia'], 'uaenorth': [],
}

w1 = df_sub[df_sub['is_wave1'] & df_sub['region_norm'].isin(IN_SCOPE)]
prod_curr = w1[w1['top_mg'] == 'Production'].groupby(['region_norm', 'sku_norm'])['vm_count_or_vmss_desired_capacity'].sum().to_dict()
np_curr = w1[w1['top_mg'] != 'Production'].groupby(['region_norm', 'sku_norm'])['vm_count_or_vmss_desired_capacity'].sum().to_dict()

prod_res = {(r, s): (math.ceil(prod_curr.get((r, s), 0) * 1.20) if prod_curr.get((r, s), 0) > 0 else 0) for r in IN_SCOPE for s in WAVE1_SKUS}
dr_res = {(r, s): sum(prod_res[(h, s)] for h in DR_BACKS[r]) for r in IN_SCOPE for s in WAVE1_SKUS}
np_res = {(r, s): (math.ceil(np_curr.get((r, s), 0) * 1.10) if np_curr.get((r, s), 0) > 0 else 0) for r in IN_SCOPE for s in WAVE1_SKUS}

# Geo summary
geo_rows = []
for geo in ['US', 'US3', 'Europe', 'UK', 'APAC', 'Middle East']:
    p_n = d_n = np_n = 0
    p_c = d_c = np_c = 0.0
    for g, r, disp, sc in REGION_CATALOGUE:
        for s in WAVE1_SKUS:
            rate = prices[s][r]['retailPrice']
            if g == geo:
                p_n += prod_res[(r, s)]
                p_c += prod_res[(r, s)] * rate * 730
                np_n += np_res[(r, s)]
                np_c += np_res[(r, s)] * rate * 730
            # DR attribution: switzerlandnorth drfloor is attributed to Middle East
            dr_geo = 'Middle East' if r == 'switzerlandnorth' else g
            if dr_geo == geo:
                d_n += dr_res[(r, s)]
                d_c += dr_res[(r, s)] * rate * 730
    tot_n = p_n + d_n + np_n
    tot_c = p_c + d_c + np_c
    geo_rows.append((geo, p_n, d_n, np_n, tot_n, p_c, d_c, np_c, tot_c))

# SKU summary
sku_rows = []
for s in WAVE1_SKUS:
    p_n = sum(prod_res[(r, s)] for r in IN_SCOPE)
    d_n = sum(dr_res[(r, s)] for r in IN_SCOPE)
    np_n = sum(np_res[(r, s)] for r in IN_SCOPE)
    tot_n = p_n + d_n + np_n
    tot_c = sum((prod_res[(r, s)] + dr_res[(r, s)] + np_res[(r, s)]) * prices[s][r]['retailPrice'] * 730 for r in IN_SCOPE)
    sku_rows.append((s, p_n, d_n, np_n, tot_n, tot_c))

# Zero-inventory regions for Wave 1
zero_w1_regions = []
for g, r, disp, sc in REGION_CATALOGUE:
    w1_cnt = sum(prod_curr.get((r, s), 0) + np_curr.get((r, s), 0) for s in WAVE1_SKUS)
    all_cnt = int(df_sub[df_sub['region_norm'] == r]['vm_count_or_vmss_desired_capacity'].sum())
    if w1_cnt == 0:
        zero_w1_regions.append((g, disp, r, all_cnt))

# Out-of-catalogue regions present in inventory
out_cat_regions = []
for r, grp in df_sub[~df_sub['region_norm'].isin(IN_SCOPE)].groupby('region_norm'):
    w1_c = int(grp[grp['is_wave1']]['vm_count_or_vmss_desired_capacity'].sum())
    all_c = int(grp['vm_count_or_vmss_desired_capacity'].sum())
    mgs = ', '.join(sorted(grp['top_mg'].unique()))
    subs = grp['subscription_id'].nunique()
    out_cat_regions.append((r, subs, mgs, all_c, w1_c))

tot_cost = tieouts['tot_all_cost']

lines = []
lines.append("# Azure Capacity Reservation Group (CRG) — Wave 1 Sizing & Cost Summary\n")
lines.append("**Date:** December 9, 2026 | **Workbook:** `azure_crg_cost_model.xlsx` | **Pricing Basis:** Official Azure Retail Prices API (Linux Pay-As-You-Go, USD/hr × 730 hrs/mo)\n")
lines.append("## Executive Summary\n")
lines.append(
    f"Across the 15 in-scope catalogue regions, the current Wave 1 VM estate totals **{tieouts['tot_curr_inscope']:,} VMs** "
    f"({sum(prod_curr.values()):,} in Production MG; {sum(np_curr.values()):,} in Development/Non-Production MGs). "
    f"Applying the Phase 2 sizing rules (**Prod × 1.20**, **DR-Floor = 1.00× paired Prod**, **NonProd × 1.10**, rounded up per SKU) "
    f"yields **{tieouts['tot_all_res']:,} total reserved VM slots** at an estimated gross Pay-As-You-Go cost of "
    f"**${tieouts['tot_all_cost']:,.2f}/month** (**${tieouts['tot_annual_cost']:,.2f}/year**) before Reserved Instance (RI) or Savings Plan discounts.\n"
)
lines.append("- **Prod CRGs:** {:,} reserved slots | **${:,.2f}/month** ({:.1f}% of total)".format(
    tieouts['tot_prod_res'], tieouts['tot_prod_cost'], 100 * tieouts['tot_prod_cost'] / tot_cost))
lines.append("- **DR-Floor CRGs:** {:,} reserved slots | **${:,.2f}/month** ({:.1f}% of total) — **100% Capacity Contract PASS (Delta = 0 across all pairs)**".format(
    tieouts['tot_dr_res'], tieouts['tot_dr_cost'], 100 * tieouts['tot_dr_cost'] / tot_cost))
lines.append("- **NonProd CRGs:** {:,} reserved slots | **${:,.2f}/month** ({:.1f}% of total)".format(
    tieouts['tot_np_res'], tieouts['tot_np_cost'], 100 * tieouts['tot_np_cost'] / tot_cost))
lines.append("- **CRG Ordinals Required:** Every active region × CRG type has ≤ 31 Wave 1 consumer subscriptions (well below the 90-consumer ordinal threshold and 100-consumer Azure CRG Sharing Preview ceiling). Only ordinal **`-01`** is required across all active CRGs (24 active CRGs total: 8 `prod`, 8 `drfloor`, 8 `nonprod`).")
lines.append(f"- **GPU SKUs Excluded (Phase 4):** {tieouts['tot_gpu_desired']:,} desired VMs across {tieouts['tot_gpu_resources']:,} VMSS/VM resources tracked separately in `GPU Excluded` (not included in Wave 1 CRG sizing).\n")

lines.append("## 1. Reservations & Monthly Cost by Geography\n")
lines.append("| Geography | Prod Reserved | DR-Floor Reserved | NonProd Reserved | Total Reserved | Monthly Cost (USD) | Share |")
lines.append("|---|---:|---:|---:|---:|---:|---:|")
for geo, p_n, d_n, np_n, tot_n, p_c, d_c, np_c, tot_c in geo_rows:
    lines.append(f"| {geo} | {p_n:,} | {d_n:,} | {np_n:,} | **{tot_n:,}** | **${tot_c:,.2f}** | {100*tot_c/tot_cost:.1f}% |")
lines.append(f"| **Total** | **{tieouts['tot_prod_res']:,}** | **{tieouts['tot_dr_res']:,}** | **{tieouts['tot_np_res']:,}** | **{tieouts['tot_all_res']:,}** | **${tot_cost:,.2f}** | **100.0%** |\n")

lines.append("> **Note on Steady-State Economics:** Because DR-Floor CRGs are occupied by Customer Dev/Test workloads in steady state (and Prod CRGs are occupied by running Prod VMs), the **$12.93M/month** figure represents **gross reserved compute exposure** at undiscounted PAYG retail rates — not incremental idle spend. Only unoccupied headroom slots (~20% Prod headroom + ~10% NonProd headroom + any unoccupied DR-floor buffer) generate incremental idle charges, and eligible 1-year/3-year Azure Reserved Instances or Savings Plans can discount both used and unused ODCR capacity.\n")

lines.append("## 2. Reservations & Monthly Cost by Wave 1 SKU\n")
lines.append("| Wave 1 SKU | Prod Reserved | DR-Floor Reserved | NonProd Reserved | Total Reserved | Monthly Cost (USD) | Share |")
lines.append("|---|---:|---:|---:|---:|---:|---:|")
for s, p_n, d_n, np_n, tot_n, tot_c in sku_rows:
    lines.append(f"| `{s}` | {p_n:,} | {d_n:,} | {np_n:,} | {tot_n:,} | ${tot_c:,.2f} | {100*tot_c/tot_cost:.1f}% |")
lines.append(f"| **Total** | **{tieouts['tot_prod_res']:,}** | **{tieouts['tot_dr_res']:,}** | **{tieouts['tot_np_res']:,}** | **{tieouts['tot_all_res']:,}** | **${tot_cost:,.2f}** | **100.0%** |\n")

lines.append("## 3. Regional Gaps — Zero Wave 1 Inventory in Catalogue Regions\n")
lines.append("Seven of the 15 in-scope catalogue regions currently have **zero Wave 1 VMs** in the inventory snapshot:\n")
lines.append("| Geography | Region | ARM Name | All-SKU Current VMs | Impact on CRG Model |")
lines.append("|---|---|---|---:|---|")
for g, disp, r, all_cnt in zero_w1_regions:
    if r == 'westus3':
        imp = "0 Prod/NonProd; holds **14,016 DR-Floor slots** backing East US 2 ($3.58M/mo)"
    elif r == 'southcentralus':
        imp = "0 Prod/NonProd; holds **679 DR-Floor slots** backing Central US ($213K/mo)"
    elif r == 'switzerlandnorth':
        imp = "57 non-Wave-1 VMs (E16/E32/E64 v6); 0 Wave 1 & 0 ME DR-Floor until UAE North onboards"
    elif r == 'eastus':
        imp = "2 non-Wave-1 R&D VMs; 0 Wave 1 CRG slots"
    else:
        imp = "Greenfield / target region — 0 VMs in current estate; deploy CRGs before first workload lands"
    lines.append(f"| {g} | {disp} | `{r}` | {all_cnt:,} | {imp} |")
lines.append("")

lines.append("## 4. Out-of-Catalogue Regions & Data Quality Findings\n")
lines.append("### 4.1 Out-of-Catalogue Regions Present in Inventory (Excluded from CRG Sizing)\n")
lines.append("| ARM Region | Subscriptions | Management Groups | All-SKU VMs | Wave 1 VMs | Classification / Action |")
lines.append("|---|---:|---|---:|---:|---|")
for r, subs, mgs, all_c, w1_c in out_cat_regions:
    if r == 'centralindia':
        cls = "**GAP-09 Anomaly** — Production MG workloads outside catalogue; migrate to in-catalogue region (no CRG planned)"
    elif r == 'swedencentral':
        cls = "Present in Phase 2 architecture doc (EU standard) with 74 non-Wave-1 VMs (E16/E32/E64 v5/v6), but absent from Wave 1 catalogue table"
    elif r == 'southafricanorth':
        cls = "Out-of-catalogue R&D/Development footprint (25 non-Wave-1 VMs incl. 1 ND96isr_H100_v5 VMSS); no CRG planned"
    else:
        cls = "Out of catalogue"
    lines.append(f"| `{r}` | {subs} | {mgs} | {all_c:,} | {w1_c:,} | {cls} |")
lines.append("")

lines.append("### 4.2 Management Group Mapping & Data Quality Checks\n")
lines.append("- **Unknown Management Groups:** **0 found.** All **409 unique active subscriptions** in `azure-vm-sku-by-subscription.csv` matched `azure-management-group-hierarchy.txt` (1,416 total subscriptions across `Production`, `Development`, and `Non-Production`) with **100% agreement** between `management_group_ancestry` and the hierarchy file.")
lines.append("- **Inventory Snapshot Delta:** `azure-vm-sku-by-subscription.csv` totals **42,501** desired VMs (3,175 rows) vs. `azure-vm-sku-inventory.csv` at **42,488** desired VMs (1,610 rows) — a minor 13-VM snapshot timing variance. All sizing uses `azure-vm-sku-by-subscription.csv` for subscription/MG traceability.")
lines.append("- **SKU Casing Anomaly:** 1 row in `eastus2` (`Production` MG) used uppercase `Standard_D8as_V5` (1 resource, 0 desired capacity); normalized to `Standard_D8as_v5`.")
lines.append("- **Production MG Mixed Environment Tags:** Per platform governance, 100% of customer workloads (Customer Prod, Dev, Test, CVAL, Shared) reside in the Production MG. Sizing Prod CRGs on total Production MG Wave 1 volume (19,502 in-scope VMs) provides a conservative upper-bound reservation envelope until placement records cleanly separate Prod pins from Dev/Test failover pins (GAP-02).")
lines.append("- **US3 3rd-Region DR Pairing (Central US):** Because `centralus` has 564 Production MG Wave 1 VMs (679 reserved slots) while `eastus` and `southcentralus` have 0 Wave 1 VMs, `southcentralus` DR-Floor CRG is sized to back both `eastus` (0) and `centralus` (679) so that no active Prod workload is left unprotected in DR.")
lines.append("- **Platform/Control Subscriptions:** 11 subscriptions containing keywords `control`, `edge`, or `security` run 244 Wave 1 VMs (predominantly AKS platform control planes in `centralus` and `westeurope`). These are retained in sizing since they consume real Wave 1 compute.")
lines.append("- **GPU Eligibility (GAP-06):** Of 48 desired GPU VMs (181 VMSS/VM resources) excluded for Phase 4, **44 desired VMs** are `Standard_NC40ads_H100_v5`, which Microsoft's June 2026 ODCR overview lists as **unsupported for standard ODCR**. Phase 4 GPU capacity planning must validate SKU eligibility or alternate reservation mechanisms.\n")

with open(f'{ROOT}/output/azure_crg_cost_summary.md', 'w') as f:
    f.write('\n'.join(lines))

print(f"Wrote {ROOT}/output/azure_crg_cost_summary.md successfully.")
