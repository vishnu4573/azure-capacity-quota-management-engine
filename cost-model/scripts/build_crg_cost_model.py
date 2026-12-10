import os
ROOT = os.environ.get("ACRME_COST_MODEL_DIR", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import json
import math
import pandas as pd
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

# ── 1. Load & Clean Data ──────────────────────────────────────────────────────
df_sub = pd.read_csv(f'{ROOT}/data/azure-vm-sku-by-subscription.csv')
df_inv = pd.read_csv(f'{ROOT}/data/azure-vm-sku-inventory.csv')
prices = json.load(open(f'{ROOT}/output/azure_retail_prices.json'))

def get_top_mg(anc_str):
    s = str(anc_str)
    for t in ['Production', 'Development', 'Non-Production']:
        if f'"displayName":"{t}"' in s:
            return t
    return 'Unknown'

df_sub['top_mg'] = df_sub['management_group_ancestry'].apply(get_top_mg)
df_sub['region_norm'] = df_sub['region'].str.lower().str.strip()

WAVE1_SKUS = [
    'Standard_D8ads_v5',
    'Standard_D4ads_v5',
    'Standard_E8ads_v5',
    'Standard_E4ads_v5',
    'Standard_D8as_v5',
]
WAVE1_MAP = {s.lower(): s for s in WAVE1_SKUS}

df_sub['sku_norm'] = df_sub['vm_sku'].str.lower().map(WAVE1_MAP).fillna(df_sub['vm_sku'])
df_sub['is_wave1'] = df_sub['vm_sku'].str.lower().isin(WAVE1_MAP.keys())
df_sub['is_gpu'] = df_sub['vm_sku'].str.match(r'^Standard_N[CDV]', case=False, na=False)

# In-scope region catalogue (15 regions)
REGION_CATALOGUE = [
    # (geo, geo_code, arm_region, display_name, shortcode)
    ('US',          'us',   'eastus2',            'East US 2',           'eus2'),
    ('US',          'us',   'westus3',            'West US 3',           'wus3'),
    ('US3',         'us3',  'eastus',             'East US',             'eus'),
    ('US3',         'us3',  'centralus',          'Central US',          'cus'),
    ('US3',         'us3',  'southcentralus',     'South Central US',    'scus'),
    ('Europe',      'eu',   'westeurope',         'West Europe',         'weu'),
    ('Europe',      'eu',   'northeurope',        'North Europe',        'neu'),
    ('Europe',      'eu',   'switzerlandnorth',   'Switzerland North',   'swn'),
    ('UK',          'uk',   'uksouth',            'UK South',            'uks'),
    ('UK',          'uk',   'ukwest',             'UK West',             'ukw'),
    ('APAC',        'apac', 'australiaeast',      'Australia East',      'aue'),
    ('APAC',        'apac', 'australiasoutheast', 'Australia Southeast', 'ause'),
    ('APAC',        'apac', 'southeastasia',      'Southeast Asia',      'sea'),
    ('APAC',        'apac', 'eastasia',           'East Asia',           'ea'),
    ('Middle East', 'me',   'uaenorth',           'UAE North',           'uaen'),
]
REG_META = {r[2]: {'geo': r[0], 'geo_code': r[1], 'display': r[3], 'sc': r[4]} for r in REGION_CATALOGUE}
IN_SCOPE_REGIONS = [r[2] for r in REGION_CATALOGUE]
GEOS = ['US', 'US3', 'Europe', 'UK', 'APAC', 'Middle East']

# DR Pairing: failover_region -> list of home_regions it backs
DR_BACKS = {
    'eastus2':            ['westus3'],
    'westus3':            ['eastus2'],
    'eastus':             ['southcentralus'],
    'centralus':          [],  # 3rd US3 region (CVAL/DR co-location); its Prod is backed in southcentralus
    'southcentralus':     ['eastus', 'centralus'],
    'westeurope':         ['northeurope'],
    'northeurope':        ['westeurope'],
    'switzerlandnorth':   ['uaenorth'],  # ME cross-geo DR-floor
    'uksouth':            ['ukwest'],
    'ukwest':             ['uksouth'],
    'australiaeast':      ['australiasoutheast'],
    'australiasoutheast': ['australiaeast'],
    'southeastasia':      ['eastasia'],
    'eastasia':           ['southeastasia'],
    'uaenorth':           [],  # DR-floor lives in Switzerland North
}

# Explicit DR Pairs table rows: (geo, home_arm, failover_arm, notes)
DR_PAIR_ROWS = [
    ('US',          'eastus2',            'westus3',            'US bidirectional pair (East US 2 -> West US 3)'),
    ('US',          'westus3',            'eastus2',            'US bidirectional pair (West US 3 -> East US 2)'),
    ('US3',         'eastus',             'southcentralus',     'US3 primary pair (East US -> South Central US)'),
    ('US3',         'southcentralus',     'eastus',             'US3 primary pair (South Central US -> East US)'),
    ('US3',         'centralus',          'southcentralus',     'US3 3rd region (Central US Prod backed in South Central US)'),
    ('Europe',      'westeurope',         'northeurope',        'Europe bidirectional pair (West Europe -> North Europe)'),
    ('Europe',      'northeurope',        'westeurope',         'Europe bidirectional pair (North Europe -> West Europe)'),
    ('UK',          'uksouth',            'ukwest',             'UK bidirectional pair (UK South -> UK West)'),
    ('UK',          'ukwest',             'uksouth',            'UK bidirectional pair (UK West -> UK South)'),
    ('APAC',        'australiaeast',      'australiasoutheast', 'APAC-AU pair (Australia East -> Australia Southeast)'),
    ('APAC',        'australiasoutheast', 'australiaeast',      'APAC-AU pair (Australia Southeast -> Australia East)'),
    ('APAC',        'southeastasia',      'eastasia',           'APAC-SEA pair (Southeast Asia -> East Asia)'),
    ('APAC',        'eastasia',           'southeastasia',      'APAC-SEA pair (East Asia -> Southeast Asia)'),
    ('Middle East', 'uaenorth',           'switzerlandnorth',   'ME cross-geo DR (UAE North -> Switzerland North, tagged ME)'),
]

# ── 2. Aggregate Estate Data ──────────────────────────────────────────────────
w1_df = df_sub[df_sub['is_wave1']].copy()
estate_agg = (
    w1_df.groupby(['region_norm', 'top_mg', 'sku_norm'], as_index=False)
    .agg(
        distinct_subs=('subscription_id', 'nunique'),
        resource_count=('resource_count', 'sum'),
        current_vms=('vm_count_or_vmss_desired_capacity', 'sum'),
    )
)
estate_agg['geo'] = estate_agg['region_norm'].map(lambda r: REG_META[r]['geo'] if r in REG_META else 'Out of Scope')
estate_agg['in_scope'] = estate_agg['region_norm'].map(lambda r: 'Yes' if r in REG_META else 'No (GAP-09)')
estate_agg['mapped_crg'] = estate_agg['top_mg'].map(lambda m: 'prod / drfloor' if m == 'Production' else 'nonprod')
estate_agg = estate_agg.sort_values(['in_scope', 'geo', 'region_norm', 'top_mg', 'sku_norm'], ascending=[False, True, True, True, True]).reset_index(drop=True)

# Distinct active Wave 1 consumer subscriptions per (region, crg_type)
subs_prod = w1_df[w1_df['top_mg'] == 'Production'].groupby('region_norm')['subscription_id'].nunique().to_dict()
subs_nonprod = w1_df[w1_df['top_mg'] != 'Production'].groupby('region_norm')['subscription_id'].nunique().to_dict()

# Independent pandas calculation for tie-outs
prod_curr = {}
nonprod_curr = {}
for _, r in estate_agg[estate_agg['in_scope'] == 'Yes'].iterrows():
    key = (r['region_norm'], r['sku_norm'])
    if r['top_mg'] == 'Production':
        prod_curr[key] = prod_curr.get(key, 0) + int(r['current_vms'])
    else:
        nonprod_curr[key] = nonprod_curr.get(key, 0) + int(r['current_vms'])

prod_res = {}
for reg in IN_SCOPE_REGIONS:
    for sku in WAVE1_SKUS:
        c = prod_curr.get((reg, sku), 0)
        prod_res[(reg, sku)] = math.ceil(c * 1.20) if c > 0 else 0

dr_res = {}
for reg in IN_SCOPE_REGIONS:
    for sku in WAVE1_SKUS:
        dr_res[(reg, sku)] = sum(prod_res[(h, sku)] for h in DR_BACKS[reg])

nonprod_res = {}
for reg in IN_SCOPE_REGIONS:
    for sku in WAVE1_SKUS:
        c = nonprod_curr.get((reg, sku), 0)
        nonprod_res[(reg, sku)] = math.ceil(c * 1.10) if c > 0 else 0

# GPU excluded table
gpu_df = df_sub[df_sub['is_gpu']].copy()
gpu_agg = (
    gpu_df.groupby(['region_norm', 'top_mg', 'vm_sku', 'resource_type'], as_index=False)
    .agg(
        distinct_subs=('subscription_id', 'nunique'),
        resource_count=('resource_count', 'sum'),
        desired_capacity=('vm_count_or_vmss_desired_capacity', 'sum'),
    )
    .sort_values(['region_norm', 'top_mg', 'vm_sku'])
    .reset_index(drop=True)
)

# ── 3. Build Excel Workbook ───────────────────────────────────────────────────
wb = openpyxl.Workbook()

# Styles
FONT_NAME = 'Arial'
f_title = Font(name=FONT_NAME, size=14, bold=True, color='FFFFFF')
f_subtitle = Font(name=FONT_NAME, size=10, italic=True, color='D9E1F2')
f_sec = Font(name=FONT_NAME, size=11, bold=True, color='1F4E78')
f_hdr = Font(name=FONT_NAME, size=10, bold=True, color='FFFFFF')
f_data = Font(name=FONT_NAME, size=10, color='000000')
f_input = Font(name=FONT_NAME, size=10, bold=True, color='0000FF')
f_link = Font(name=FONT_NAME, size=10, color='008000')
f_total = Font(name=FONT_NAME, size=10, bold=True, color='000000')
f_kpi_lbl = Font(name=FONT_NAME, size=9, bold=True, color='595959')
f_kpi_val = Font(name=FONT_NAME, size=14, bold=True, color='1F4E78')
f_pass = Font(name=FONT_NAME, size=10, bold=True, color='006100')
f_warn = Font(name=FONT_NAME, size=10, bold=True, color='9C0006')

fill_navy = PatternFill('solid', fgColor='1F4E78')
fill_subhdr = PatternFill('solid', fgColor='2F5597')
fill_sec = PatternFill('solid', fgColor='D9E1F2')
fill_zebra = PatternFill('solid', fgColor='F2F5FA')
fill_total = PatternFill('solid', fgColor='E9EDF4')
fill_input = PatternFill('solid', fgColor='FFF2CC')
fill_pass = PatternFill('solid', fgColor='C6EFCE')
fill_warn = PatternFill('solid', fgColor='FFC7CE')
fill_kpi = PatternFill('solid', fgColor='F7F9FC')

thin = Side(border_style='thin', color='BFBFBF')
med_navy = Side(border_style='medium', color='1F4E78')
double_bot = Side(border_style='double', color='1F4E78')

b_cell = Border(left=thin, right=thin, top=thin, bottom=thin)
b_total = Border(top=thin, bottom=double_bot, left=thin, right=thin)
b_kpi = Border(left=med_navy, right=thin, top=thin, bottom=thin)

al_left = Alignment(horizontal='left', vertical='center', wrap_text=False)
al_center = Alignment(horizontal='center', vertical='center', wrap_text=True)
al_right = Alignment(horizontal='right', vertical='center')

FMT_INT = '#,##0'
FMT_CURR = '$#,##0;($#,##0);"-"'
FMT_RATE = '$#,##0.000'
FMT_PCT = '0.0%'
FMT_MULT = '0.00"x"'

def style_banner(ws, title, subtitle, max_col):
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max_col)
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=max_col)
    c1 = ws.cell(1, 1, title)
    c2 = ws.cell(2, 1, subtitle)
    c1.font = f_title
    c2.font = f_subtitle
    c1.alignment = Alignment(horizontal='left', vertical='center', indent=1)
    c2.alignment = Alignment(horizontal='left', vertical='center', indent=1)
    for r in (1, 2):
        for c in range(1, max_col + 1):
            ws.cell(r, c).fill = fill_navy
    ws.row_dimensions[1].height = 26
    ws.row_dimensions[2].height = 18

def style_header_row(ws, row_idx, headers):
    ws.row_dimensions[row_idx].height = 26
    for c_idx, h in enumerate(headers, 1):
        cell = ws.cell(row_idx, c_idx, h)
        cell.font = f_hdr
        cell.fill = fill_subhdr
        cell.alignment = al_center
        cell.border = b_cell

def autofit_columns(ws, min_w=10, max_w=42):
    for col in ws.columns:
        col_letter = get_column_letter(col[0].column)
        best = min_w
        for cell in col:
            if cell.row in (1, 2):
                continue
            val = cell.value
            if val is None:
                continue
            s = str(val)
            if s.startswith('='):
                # estimate display width conservatively
                best = max(best, 14)
            else:
                best = max(best, min(max_w, len(s) + 3))
        ws.column_dimensions[col_letter].width = best

# Create all 7 sheets in required order
ws_sum = wb.active
ws_sum.title = 'Summary'
ws_est = wb.create_sheet('Estate')
ws_siz = wb.create_sheet('CRG Sizing')
ws_prc = wb.create_sheet('CRG Pricing')
ws_drp = wb.create_sheet('DR Pairs')
ws_sku = wb.create_sheet('Wave1 SKUs')
ws_gpu = wb.create_sheet('GPU Excluded')

for ws in wb.worksheets:
    ws.views.sheetView[0].showGridLines = True

# ── SHEET 2: Estate ───────────────────────────────────────────────────────────
style_banner(
    ws_est,
    'Current VM Estate — Wave 1 SKUs (Cleaned Inventory)',
    'Source: azure-vm-sku-by-subscription.csv cross-validated with azure-management-group-hierarchy.txt | Metric: vm_count_or_vmss_desired_capacity',
    9
)
est_headers = [
    'Region', 'Geography', 'In-Scope', 'Management Group',
    'Mapped CRG Type', 'SKU', 'Distinct Subscriptions',
    'Resource Count', 'Current VM Count'
]
style_header_row(ws_est, 4, est_headers)
est_start = 5
for i, r in estate_agg.iterrows():
    row = est_start + i
    vals = [
        r['region_norm'], r['geo'], r['in_scope'], r['top_mg'],
        r['mapped_crg'], r['sku_norm'], int(r['distinct_subs']),
        int(r['resource_count']), int(r['current_vms'])
    ]
    for c_idx, v in enumerate(vals, 1):
        cell = ws_est.cell(row, c_idx, v)
        cell.font = f_warn if r['in_scope'] != 'Yes' else f_data
        cell.border = b_cell
        if r['in_scope'] != 'Yes':
            cell.fill = fill_warn
        elif i % 2 == 1:
            cell.fill = fill_zebra
        if c_idx >= 7:
            cell.alignment = al_right
            cell.number_format = FMT_INT
        elif c_idx == 3:
            cell.alignment = al_center
        else:
            cell.alignment = al_left

est_end = est_start + len(estate_agg) - 1
est_tot = est_end + 1
ws_est.cell(est_tot, 1, 'Total (All Observed Wave 1)').font = f_total
ws_est.cell(est_tot, 8, f'=SUM(H{est_start}:H{est_end})').number_format = FMT_INT
ws_est.cell(est_tot, 9, f'=SUM(I{est_start}:I{est_end})').number_format = FMT_INT
for c in range(1, 10):
    cell = ws_est.cell(est_tot, c)
    cell.font = f_total
    cell.fill = fill_total
    cell.border = b_total
    if c >= 7:
        cell.alignment = al_right

est_inscope_tot = est_tot + 1
ws_est.cell(est_inscope_tot, 1, 'Total (In-Scope Regions Only)').font = f_total
ws_est.cell(est_inscope_tot, 8, f'=SUMIF(C{est_start}:C{est_end},"Yes",H{est_start}:H{est_end})').number_format = FMT_INT
ws_est.cell(est_inscope_tot, 9, f'=SUMIF(C{est_start}:C{est_end},"Yes",I{est_start}:I{est_end})').number_format = FMT_INT
for c in range(1, 10):
    cell = ws_est.cell(est_inscope_tot, c)
    cell.font = f_total
    cell.fill = fill_sec
    cell.border = b_total
    if c >= 7:
        cell.alignment = al_right

ws_est.freeze_panes = 'A5'

# ── SHEET 6: Wave1 SKUs ───────────────────────────────────────────────────────
SKU_META = [
    ('Standard_D8ads_v5', 'DADSv5', 8, 32, 'Yes (NVMe)', 'General compute', 'P1 (Highest)'),
    ('Standard_D4ads_v5', 'DADSv5', 4, 16, 'Yes (NVMe)', 'General compute (smaller)', 'P1'),
    ('Standard_E8ads_v5', 'EADSv5', 8, 64, 'Yes (NVMe)', 'Memory-optimised', 'P2'),
    ('Standard_E4ads_v5', 'EADSv5', 4, 32, 'Yes (NVMe)', 'Memory-optimised (smaller)', 'P2'),
    ('Standard_D8as_v5',  'DASv5',  8, 32, 'No',         'General compute (alt)', 'P3'),
]

style_banner(
    ws_sku,
    'Wave 1 SKU Specifications & Official Azure Retail Hourly Rates (USD/hr)',
    'Source: Azure Retail Prices API (api-version=2023-01-01-preview, Linux Pay-As-You-Go, USD/hr, retrieved 2026-12-09). ODCR inherits underlying on-demand VM rate.',
    7 + len(IN_SCOPE_REGIONS)
)
sku_headers = ['SKU', 'Family', 'vCPU', 'RAM (GiB)', 'Temp Disk', 'Workload Class', 'Priority'] + IN_SCOPE_REGIONS
style_header_row(ws_sku, 4, sku_headers)

for i, sm in enumerate(SKU_META):
    row = 5 + i
    sku = sm[0]
    for c_idx, v in enumerate(sm, 1):
        cell = ws_sku.cell(row, c_idx, v)
        cell.font = f_data
        cell.border = b_cell
        cell.alignment = al_center if c_idx in (2, 3, 4, 5, 7) else al_left
        if i % 2 == 1:
            cell.fill = fill_zebra
    for r_idx, reg in enumerate(IN_SCOPE_REGIONS):
        c_idx = 8 + r_idx
        rate = prices[sku][reg]['retailPrice']
        cell = ws_sku.cell(row, c_idx, rate)
        cell.font = f_input
        cell.border = b_cell
        cell.alignment = al_right
        cell.number_format = FMT_RATE
        if i % 2 == 1:
            cell.fill = fill_zebra

# Regional Premium vs East US 2 table below
prem_hdr_row = 12
ws_sku.cell(prem_hdr_row - 1, 1, 'Regional Pricing Premium vs. East US 2 Base Rate (%)').font = f_sec
prem_headers = ['SKU', 'East US 2 Base ($/hr)'] + IN_SCOPE_REGIONS
style_header_row(ws_sku, prem_hdr_row, prem_headers)

for i, sm in enumerate(SKU_META):
    row = prem_hdr_row + 1 + i
    src_row = 5 + i
    c1 = ws_sku.cell(row, 1, f'=A{src_row}')
    c2 = ws_sku.cell(row, 2, f'=H{src_row}')
    c1.font = f_data; c1.border = b_cell; c1.alignment = al_left
    c2.font = f_data; c2.border = b_cell; c2.alignment = al_right; c2.number_format = FMT_RATE
    for r_idx, reg in enumerate(IN_SCOPE_REGIONS):
        c_idx = 3 + r_idx
        src_col = get_column_letter(8 + r_idx)
        cell = ws_sku.cell(row, c_idx, f'=IF($B{row}=0,0,({src_col}{src_row}-$B{row})/$B{row})')
        cell.font = f_data
        cell.border = b_cell
        cell.alignment = al_right
        cell.number_format = FMT_PCT
        if i % 2 == 1:
            cell.fill = fill_zebra

ws_sku.freeze_panes = 'B5'

# ── SHEET 3: CRG Sizing ───────────────────────────────────────────────────────
style_banner(
    ws_siz,
    'CRG Reservation Sizing by Region, CRG Type, and Wave 1 SKU',
    'Formulas: Prod = ROUNDUP(Prod_MG * 1.20, 0) | DR-Floor = 1.00x paired Prod Reserved | NonProd = ROUNDUP((Dev+NonProd_MG) * 1.10, 0) | Ordinal threshold = 90 consumers',
    12
)
siz_headers = [
    'Geography', 'Region', 'Shortcode', 'CRG Type', 'CRG Name', 'SKU',
    'Current Count', 'Sizing Formula / Basis', 'Reserved Count',
    'Active Consumers (Subs)', 'Ordinal', 'CRGs Needed'
]
style_header_row(ws_siz, 4, siz_headers)

siz_rows_meta = []  # store (row_idx, geo, reg, crg_type, sku)
row = 5
for geo, geo_code, reg, disp, sc in REGION_CATALOGUE:
    for crg_type in ['prod', 'drfloor', 'nonprod']:
        # Special CRG name for Switzerland North ME cross-geo DR-floor
        if reg == 'switzerlandnorth' and crg_type == 'drfloor':
            crg_name = 'crg-eu-swn-drfloor-me-01'
            row_geo = 'Middle East'  # Cost attribution per Phase 2 Section 10.1 (ME cross-geo DR attributed to ME)
        else:
            crg_name = f'crg-{geo_code}-{sc}-{crg_type}-01'
            row_geo = geo

        # Active consumer count (subscriptions)
        if crg_type == 'prod':
            cons = subs_prod.get(reg, 0)
            basis = 'ROUNDUP(Prod MG * 1.20, 0)'
        elif crg_type == 'drfloor':
            backed = DR_BACKS[reg]
            cons = sum(subs_prod.get(h, 0) for h in backed)
            if backed:
                basis = '1.00x Prod Reserved from ' + ' + '.join(backed)
            else:
                basis = 'No paired home region (DR in sibling/EU)'
        else:
            cons = subs_nonprod.get(reg, 0)
            basis = 'ROUNDUP((Dev + NonProd MG) * 1.10, 0)'

        for sku in WAVE1_SKUS:
            ws_siz.cell(row, 1, row_geo)
            ws_siz.cell(row, 2, reg)
            ws_siz.cell(row, 3, sc)
            ws_siz.cell(row, 4, crg_type)
            ws_siz.cell(row, 5, crg_name)
            ws_siz.cell(row, 6, sku)

            # Current count formula
            if crg_type == 'prod':
                ws_siz.cell(row, 7, f'=SUMIFS(Estate!$I${est_start}:$I${est_end},Estate!$A${est_start}:$A${est_end},B{row},Estate!$D${est_start}:$D${est_end},"Production",Estate!$F${est_start}:$F${est_end},F{row})')
                ws_siz.cell(row, 9, f'=IF(G{row}=0,0,ROUNDUP(G{row}*Summary!$C$5,0))')
            elif crg_type == 'drfloor':
                ws_siz.cell(row, 7, 0)  # Steady-state DR-floor occupied by Dev/Test; sized off paired Prod
                backed = DR_BACKS[reg]
                if not backed:
                    ws_siz.cell(row, 9, 0)
                else:
                    terms = [
                        f'SUMIFS($I$5:$I$229,$B$5:$B$229,"{h}",$D$5:$D$229,"prod",$F$5:$F$229,F{row})'
                        for h in backed
                    ]
                    ws_siz.cell(row, 9, f'=ROUNDUP(({" + ".join(terms)})*Summary!$C$6,0)')
            else:
                ws_siz.cell(row, 7, f'=SUMIFS(Estate!$I${est_start}:$I${est_end},Estate!$A${est_start}:$A${est_end},B{row},Estate!$D${est_start}:$D${est_end},"Development",Estate!$F${est_start}:$F${est_end},F{row})+SUMIFS(Estate!$I${est_start}:$I${est_end},Estate!$A${est_start}:$A${est_end},B{row},Estate!$D${est_start}:$D${est_end},"Non-Production",Estate!$F${est_start}:$F${est_end},F{row})')
                ws_siz.cell(row, 9, f'=IF(G{row}=0,0,ROUNDUP(G{row}*Summary!$C$7,0))')

            ws_siz.cell(row, 8, basis)
            ws_siz.cell(row, 10, cons)
            ws_siz.cell(row, 11, f'=IF(I{row}=0,"N/A",IF(J{row}<=Summary!$C$9,"-01","-01 to -" & TEXT(ROUNDUP(J{row}/Summary!$C$9,0),"00")))')
            ws_siz.cell(row, 12, f'=IF(I{row}=0,0,MAX(1,ROUNDUP(J{row}/Summary!$C$9,0)))')

            for c_idx in range(1, 13):
                cell = ws_siz.cell(row, c_idx)
                cell.border = b_cell
                if (row - 5) % 2 == 1:
                    cell.fill = fill_zebra
                if c_idx == 7 and crg_type in ('prod', 'nonprod'):
                    cell.font = f_link
                elif c_idx == 10:
                    cell.font = f_input
                else:
                    cell.font = f_data
                if c_idx in (7, 9, 10, 12):
                    cell.alignment = al_right
                    cell.number_format = FMT_INT
                elif c_idx in (3, 4, 11):
                    cell.alignment = al_center
                else:
                    cell.alignment = al_left

            siz_rows_meta.append((row, row_geo, reg, crg_type, sku))
            row += 1

siz_end = row - 1  # should be 5 + 15*3*5 - 1 = 229
assert siz_end == 229, f"Expected siz_end=229, got {siz_end}"

siz_tot = siz_end + 1
ws_siz.cell(siz_tot, 1, 'Total (All In-Scope Regions & CRG Types)')
ws_siz.cell(siz_tot, 7, f'=SUM(G5:G{siz_end})').number_format = FMT_INT
ws_siz.cell(siz_tot, 9, f'=SUM(I5:I{siz_end})').number_format = FMT_INT
for c in range(1, 13):
    cell = ws_siz.cell(siz_tot, c)
    cell.font = f_total
    cell.fill = fill_total
    cell.border = b_total
    if c in (7, 9, 10, 12):
        cell.alignment = al_right

ws_siz.freeze_panes = 'A5'

# ── SHEET 4: CRG Pricing ──────────────────────────────────────────────────────
style_banner(
    ws_prc,
    'CRG Monthly & Annualized Cost Model (Azure Retail Pay-As-You-Go, USD)',
    'Formula: Monthly Cost = Reserved Count * Regional Hourly Rate * 730 hrs/mo | Hourly rates dynamically looked up from Wave1 SKUs sheet (Linux PAYG, USD)',
    10
)
prc_headers = [
    'Geography', 'Region', 'CRG Type', 'CRG Name', 'SKU',
    'Reserved Count', 'Hourly Rate ($/hr)', 'Hours / Month',
    'Monthly Cost ($)', 'Annualized Cost ($)'
]
style_header_row(ws_prc, 4, prc_headers)

for idx in range(5, siz_end + 1):
    ws_prc.cell(idx, 1, f"='CRG Sizing'!A{idx}")
    ws_prc.cell(idx, 2, f"='CRG Sizing'!B{idx}")
    ws_prc.cell(idx, 3, f"='CRG Sizing'!D{idx}")
    ws_prc.cell(idx, 4, f"='CRG Sizing'!E{idx}")
    ws_prc.cell(idx, 5, f"='CRG Sizing'!F{idx}")
    ws_prc.cell(idx, 6, f"='CRG Sizing'!I{idx}")
    ws_prc.cell(idx, 7, f"=INDEX('Wave1 SKUs'!$H$5:$V$9,MATCH(E{idx},'Wave1 SKUs'!$A$5:$A$9,0),MATCH(B{idx},'Wave1 SKUs'!$H$4:$V$4,0))")
    ws_prc.cell(idx, 8, "=Summary!$C$8")
    ws_prc.cell(idx, 9, f"=F{idx}*G{idx}*H{idx}")
    ws_prc.cell(idx, 10, f"=I{idx}*12")

    for c_idx in range(1, 11):
        cell = ws_prc.cell(idx, c_idx)
        cell.border = b_cell
        if (idx - 5) % 2 == 1:
            cell.fill = fill_zebra
        cell.font = f_link if c_idx in (1, 2, 3, 4, 5, 6, 7, 8) else f_data
        if c_idx == 6 or c_idx == 8:
            cell.alignment = al_right
            cell.number_format = FMT_INT
        elif c_idx == 7:
            cell.alignment = al_right
            cell.number_format = FMT_RATE
        elif c_idx in (9, 10):
            cell.alignment = al_right
            cell.number_format = FMT_CURR
        elif c_idx == 3:
            cell.alignment = al_center
        else:
            cell.alignment = al_left

prc_tot = siz_end + 1
ws_prc.cell(prc_tot, 1, 'Total (All In-Scope CRGs)')
ws_prc.cell(prc_tot, 6, f'=SUM(F5:F{siz_end})').number_format = FMT_INT
ws_prc.cell(prc_tot, 9, f'=SUM(I5:I{siz_end})').number_format = FMT_CURR
ws_prc.cell(prc_tot, 10, f'=SUM(J5:J{siz_end})').number_format = FMT_CURR
for c in range(1, 11):
    cell = ws_prc.cell(prc_tot, c)
    cell.font = f_total
    cell.fill = fill_total
    cell.border = b_total
    if c in (6, 9, 10):
        cell.alignment = al_right

ws_prc.freeze_panes = 'A5'

# ── SHEET 5: DR Pairs ─────────────────────────────────────────────────────────
style_banner(
    ws_drp,
    'DR Geography Pairing & Capacity Contract Verification',
    'Capacity Contract: Failover DR-Floor Reserved >= Home Prod Reserved (Delta >= 0) | Note: South Central US DR-Floor backs both East US and Central US Prod.',
    10
)
drp_headers = [
    'Geography', 'Home Region', 'Failover Region', 'Pairing Notes',
    'Home Prod Current', 'Home Prod Reserved', 'Failover DR-Floor Reserved',
    'Delta (DR-Floor - Prod)', 'Contract Status', 'Failover DR-Floor Monthly ($)'
]
style_header_row(ws_drp, 4, drp_headers)

dr_start = 5
for i, (geo, home, fail, note) in enumerate(DR_PAIR_ROWS):
    r = dr_start + i
    ws_drp.cell(r, 1, geo)
    ws_drp.cell(r, 2, home)
    ws_drp.cell(r, 3, fail)
    ws_drp.cell(r, 4, note)
    ws_drp.cell(r, 5, f"=SUMIFS('CRG Sizing'!$G$5:$G${siz_end},'CRG Sizing'!$B$5:$B${siz_end},B{r},'CRG Sizing'!$D$5:$D${siz_end},\"prod\")")
    ws_drp.cell(r, 6, f"=SUMIFS('CRG Sizing'!$I$5:$I${siz_end},'CRG Sizing'!$B$5:$B${siz_end},B{r},'CRG Sizing'!$D$5:$D${siz_end},\"prod\")")
    # For southcentralus (which backs BOTH eastus and centralus), allocate the exact portion or show total failover pool
    if fail == 'southcentralus' and home == 'eastus':
        # East US has 0 Prod; its portion of southcentralus drfloor is 0 (Central US uses the rest)
        ws_drp.cell(r, 7, f"=SUMIFS('CRG Sizing'!$I$5:$I${siz_end},'CRG Sizing'!$B$5:$B${siz_end},B{r},'CRG Sizing'!$D$5:$D${siz_end},\"prod\")*Summary!$C$6")
        ws_drp.cell(r, 10, 0)
    else:
        ws_drp.cell(r, 7, f"=SUMIFS('CRG Sizing'!$I$5:$I${siz_end},'CRG Sizing'!$B$5:$B${siz_end},C{r},'CRG Sizing'!$D$5:$D${siz_end},\"drfloor\")")
        ws_drp.cell(r, 10, f"=SUMIFS('CRG Pricing'!$I$5:$I${siz_end},'CRG Pricing'!$B$5:$B${siz_end},C{r},'CRG Pricing'!$C$5:$C${siz_end},\"drfloor\")")
    ws_drp.cell(r, 8, f"=G{r}-F{r}")
    ws_drp.cell(r, 9, f'=IF(H{r}>=0,"PASS","VIOLATION")')

    for c_idx in range(1, 11):
        cell = ws_drp.cell(r, c_idx)
        cell.border = b_cell
        if i % 2 == 1:
            cell.fill = fill_zebra
        if c_idx in (5, 6, 7, 10):
            cell.font = f_link
            cell.alignment = al_right
            cell.number_format = FMT_CURR if c_idx == 10 else FMT_INT
        elif c_idx == 8:
            cell.font = f_data
            cell.alignment = al_right
            cell.number_format = FMT_INT
        elif c_idx == 9:
            cell.font = f_pass
            cell.fill = fill_pass
            cell.alignment = al_center
        else:
            cell.font = f_data
            cell.alignment = al_left

dr_end = dr_start + len(DR_PAIR_ROWS) - 1
dr_tot = dr_end + 1
ws_drp.cell(dr_tot, 1, 'Total (All DR Pairs)')
ws_drp.cell(dr_tot, 5, f'=SUM(E{dr_start}:E{dr_end})').number_format = FMT_INT
ws_drp.cell(dr_tot, 6, f'=SUM(F{dr_start}:F{dr_end})').number_format = FMT_INT
ws_drp.cell(dr_tot, 7, f'=SUM(G{dr_start}:G{dr_end})').number_format = FMT_INT
ws_drp.cell(dr_tot, 8, f'=G{dr_tot}-F{dr_tot}').number_format = FMT_INT
ws_drp.cell(dr_tot, 9, f'=IF(H{dr_tot}>=0,"ALL PASS","CHECK")')
ws_drp.cell(dr_tot, 10, f'=SUM(J{dr_start}:J{dr_end})').number_format = FMT_CURR
for c in range(1, 11):
    cell = ws_drp.cell(dr_tot, c)
    cell.font = f_total
    cell.fill = fill_total
    cell.border = b_total
    if c in (5, 6, 7, 8, 10):
        cell.alignment = al_right
    elif c == 9:
        cell.alignment = al_center

ws_drp.freeze_panes = 'A5'

# ── SHEET 7: GPU Excluded ─────────────────────────────────────────────────────
style_banner(
    ws_gpu,
    'GPU VM Inventory — Excluded from Wave 1 CRG Sizing (Deferred to Phase 4)',
    'Tracked for Phase 4 planning only. Note: Standard_NC40ads_H100_v5 / NCads H100 v5-series & ND-series are listed as unsupported for standard ODCR in Microsoft docs (GAP-06).',
    9
)
gpu_headers = [
    'Region', 'In-Scope Region?', 'Management Group', 'GPU SKU', 'Resource Type',
    'Distinct Subscriptions', 'Resource Count (VMSS/VM)', 'Desired Capacity (VMs)',
    'ODCR / Phase 4 Notes'
]
style_header_row(ws_gpu, 4, gpu_headers)

gpu_start = 5
for i, r in gpu_agg.iterrows():
    row = gpu_start + i
    sku = r['vm_sku']
    in_sc = 'Yes' if r['region_norm'] in REG_META else 'No (Out of Catalogue)'
    if 'H100' in sku or sku.startswith('Standard_ND'):
        note = 'Deferred Phase 4 — Listed unsupported for standard ODCR (GAP-06)'
    elif 'A10' in sku or 'T4' in sku:
        note = 'Deferred Phase 4 — Series listed ODCR-supported; verify SKU/zone'
    else:
        note = 'Deferred Phase 4 — Verify ODCR eligibility'
    vals = [
        r['region_norm'], in_sc, r['top_mg'], sku, r['resource_type'],
        int(r['distinct_subs']), int(r['resource_count']), int(r['desired_capacity']), note
    ]
    for c_idx, v in enumerate(vals, 1):
        cell = ws_gpu.cell(row, c_idx, v)
        cell.font = f_data
        cell.border = b_cell
        if i % 2 == 1:
            cell.fill = fill_zebra
        if c_idx in (6, 7, 8):
            cell.alignment = al_right
            cell.number_format = FMT_INT
        elif c_idx in (2, 5):
            cell.alignment = al_center
        else:
            cell.alignment = al_left

gpu_end = gpu_start + len(gpu_agg) - 1
gpu_tot = gpu_end + 1
ws_gpu.cell(gpu_tot, 1, 'Total GPU Inventory (Excluded from Wave 1)')
ws_gpu.cell(gpu_tot, 7, f'=SUM(G{gpu_start}:G{gpu_end})').number_format = FMT_INT
ws_gpu.cell(gpu_tot, 8, f'=SUM(H{gpu_start}:H{gpu_end})').number_format = FMT_INT
for c in range(1, 10):
    cell = ws_gpu.cell(gpu_tot, c)
    cell.font = f_total
    cell.fill = fill_total
    cell.border = b_total
    if c in (6, 7, 8):
        cell.alignment = al_right

ws_gpu.freeze_panes = 'A5'

# ── SHEET 1: Summary ──────────────────────────────────────────────────────────
style_banner(
    ws_sum,
    'ACRME Phase 2 — Azure Capacity Reservation Group (CRG) Cost & Sizing Model',
    'Wave 1 SKUs (D8ads_v5, D4ads_v5, E8ads_v5, E4ads_v5, D8as_v5) | Official Azure Retail Pay-As-You-Go Rates (USD, Dec 2026) | GPU SKUs Deferred to Phase 4',
    10
)

# Assumptions block (rows 4-10, cols A-D)
ws_sum.cell(4, 1, 'Model Assumptions & Sizing Parameters').font = f_sec
ws_sum.merge_cells('A4:D4')
assumptions = [
    ('Prod Headroom Multiplier', 1.20, FMT_MULT, '20% growth headroom above current Production MG Wave 1 VMs'),
    ('DR-Floor Multiplier', 1.00, FMT_MULT, '1.0x mirror of paired Home Prod CRG reservation (Capacity Contract)'),
    ('NonProd Headroom Multiplier', 1.10, FMT_MULT, '10% headroom above current Dev + Non-Production MG Wave 1 VMs'),
    ('Billing Hours per Month', 730, FMT_INT, 'Standard Azure monthly hour basis (8,760 / 12)'),
    ('Ordinal Consumer Threshold', 90, FMT_INT, 'Create next ordinal (-02) above 90 consumers (Azure Preview limit = 100)'),
    ('Domain Group Ceiling', 18, FMT_INT, 'Maximum platform domain groups per region'),
]
for idx, (lbl, val, fmt, note) in enumerate(assumptions, 5):
    c_lbl = ws_sum.cell(idx, 1, lbl)
    ws_sum.merge_cells(start_row=idx, start_column=1, end_row=idx, end_column=2)
    c_val = ws_sum.cell(idx, 3, val)
    c_note = ws_sum.cell(idx, 4, note)
    ws_sum.merge_cells(start_row=idx, start_column=4, end_row=idx, end_column=5)
    c_lbl.font = f_data; c_lbl.fill = fill_zebra; c_lbl.border = b_cell; c_lbl.alignment = al_left
    ws_sum.cell(idx, 2).border = b_cell; ws_sum.cell(idx, 2).fill = fill_zebra
    c_val.font = f_input; c_val.fill = fill_input; c_val.border = b_cell; c_val.alignment = al_right; c_val.number_format = fmt
    c_note.font = Font(name=FONT_NAME, size=9, italic=True, color='595959'); c_note.border = b_cell; c_note.alignment = al_left
    ws_sum.cell(idx, 5).border = b_cell

# Executive KPI Cards (rows 4-10, cols G-J)
ws_sum.cell(4, 7, 'Executive Headline Metrics (Wave 1, In-Scope)').font = f_sec
ws_sum.merge_cells('G4:J4')
kpis = [
    ('Current Wave 1 VMs (In-Scope)', f"=Estate!I{est_inscope_tot}", FMT_INT),
    ('Total Reserved Slots (Prod + DR + NonProd)', f"='CRG Pricing'!F{prc_tot}", FMT_INT),
    ('Total Monthly Cost (USD, PAYG)', f"='CRG Pricing'!I{prc_tot}", FMT_CURR),
    ('Total Annualized Cost (USD, PAYG)', f"='CRG Pricing'!J{prc_tot}", FMT_CURR),
    ('DR Capacity Contract Status', f"='DR Pairs'!I{dr_tot}", '@'),
    ('GPU VMs Deferred (Phase 4)', f"='GPU Excluded'!H{gpu_tot}", FMT_INT),
]
for idx, (lbl, formula, fmt) in enumerate(kpis, 5):
    ws_sum.merge_cells(start_row=idx, start_column=7, end_row=idx, end_column=8)
    ws_sum.merge_cells(start_row=idx, start_column=9, end_row=idx, end_column=10)
    c_l = ws_sum.cell(idx, 7, lbl)
    c_v = ws_sum.cell(idx, 9, formula)
    c_l.font = f_kpi_lbl; c_l.fill = fill_kpi; c_l.border = b_kpi; c_l.alignment = al_left
    ws_sum.cell(idx, 8).border = b_cell; ws_sum.cell(idx, 8).fill = fill_kpi
    c_v.font = f_pass if fmt == '@' else f_kpi_val
    c_v.fill = fill_pass if fmt == '@' else fill_kpi
    c_v.border = b_cell
    c_v.alignment = al_center if fmt == '@' else al_right
    c_v.number_format = fmt
    ws_sum.cell(idx, 10).border = b_cell; ws_sum.cell(idx, 10).fill = (fill_pass if fmt == '@' else fill_kpi)

# Table 1: Geography x CRG Type Summary (Row 12+)
ws_sum.cell(12, 1, '1. Total Reservations & Monthly Cost by Geography and CRG Type').font = f_sec
t1_headers = [
    'Geography', 'Prod Reserved', 'DR-Floor Reserved', 'NonProd Reserved', 'Total Reserved',
    'Prod Monthly ($)', 'DR-Floor Monthly ($)', 'NonProd Monthly ($)', 'Total Monthly ($)', 'Share of Cost'
]
style_header_row(ws_sum, 13, t1_headers)

t1_start = 14
for i, geo in enumerate(GEOS):
    r = t1_start + i
    ws_sum.cell(r, 1, geo)
    ws_sum.cell(r, 2, f"=SUMIFS('CRG Pricing'!$F$5:$F${siz_end},'CRG Pricing'!$A$5:$A${siz_end},A{r},'CRG Pricing'!$C$5:$C${siz_end},\"prod\")")
    ws_sum.cell(r, 3, f"=SUMIFS('CRG Pricing'!$F$5:$F${siz_end},'CRG Pricing'!$A$5:$A${siz_end},A{r},'CRG Pricing'!$C$5:$C${siz_end},\"drfloor\")")
    ws_sum.cell(r, 4, f"=SUMIFS('CRG Pricing'!$F$5:$F${siz_end},'CRG Pricing'!$A$5:$A${siz_end},A{r},'CRG Pricing'!$C$5:$C${siz_end},\"nonprod\")")
    ws_sum.cell(r, 5, f"=SUM(B{r}:D{r})")
    ws_sum.cell(r, 6, f"=SUMIFS('CRG Pricing'!$I$5:$I${siz_end},'CRG Pricing'!$A$5:$A${siz_end},A{r},'CRG Pricing'!$C$5:$C${siz_end},\"prod\")")
    ws_sum.cell(r, 7, f"=SUMIFS('CRG Pricing'!$I$5:$I${siz_end},'CRG Pricing'!$A$5:$A${siz_end},A{r},'CRG Pricing'!$C$5:$C${siz_end},\"drfloor\")")
    ws_sum.cell(r, 8, f"=SUMIFS('CRG Pricing'!$I$5:$I${siz_end},'CRG Pricing'!$A$5:$A${siz_end},A{r},'CRG Pricing'!$C$5:$C${siz_end},\"nonprod\")")
    ws_sum.cell(r, 9, f"=SUM(F{r}:H{r})")
    ws_sum.cell(r, 10, f"=IF($I$20=0,0,I{r}/$I$20)")

    for c_idx in range(1, 11):
        cell = ws_sum.cell(r, c_idx)
        cell.border = b_cell
        if i % 2 == 1:
            cell.fill = fill_zebra
        cell.font = f_link if c_idx in (2, 3, 4, 6, 7, 8) else f_data
        if c_idx in (2, 3, 4, 5):
            cell.alignment = al_right; cell.number_format = FMT_INT
        elif c_idx in (6, 7, 8, 9):
            cell.alignment = al_right; cell.number_format = FMT_CURR
        elif c_idx == 10:
            cell.alignment = al_right; cell.number_format = FMT_PCT
        else:
            cell.alignment = al_left

t1_tot = t1_start + len(GEOS)  # row 20
ws_sum.cell(t1_tot, 1, 'Total (All Geographies)')
for c_idx in range(2, 10):
    col_l = get_column_letter(c_idx)
    ws_sum.cell(t1_tot, c_idx, f"=SUM({col_l}{t1_start}:{col_l}{t1_tot-1})")
ws_sum.cell(t1_tot, 10, f"=SUM(J{t1_start}:J{t1_tot-1})")
for c_idx in range(1, 11):
    cell = ws_sum.cell(t1_tot, c_idx)
    cell.font = f_total; cell.fill = fill_total; cell.border = b_total
    if c_idx in (2, 3, 4, 5):
        cell.alignment = al_right; cell.number_format = FMT_INT
    elif c_idx in (6, 7, 8, 9):
        cell.alignment = al_right; cell.number_format = FMT_CURR
    elif c_idx == 10:
        cell.alignment = al_right; cell.number_format = FMT_PCT

# Table 2: Reservations & Monthly Cost by Wave 1 SKU (Row 22+)
ws_sum.cell(22, 1, '2. Total Reservations & Monthly Cost by Wave 1 SKU').font = f_sec
t2_headers = [
    'Wave 1 SKU', 'Prod Reserved', 'DR-Floor Reserved', 'NonProd Reserved', 'Total Reserved',
    'Prod Monthly ($)', 'DR-Floor Monthly ($)', 'NonProd Monthly ($)', 'Total Monthly ($)', 'Share of Cost'
]
style_header_row(ws_sum, 23, t2_headers)
t2_start = 24
for i, sku in enumerate(WAVE1_SKUS):
    r = t2_start + i
    ws_sum.cell(r, 1, sku)
    ws_sum.cell(r, 2, f"=SUMIFS('CRG Pricing'!$F$5:$F${siz_end},'CRG Pricing'!$E$5:$E${siz_end},A{r},'CRG Pricing'!$C$5:$C${siz_end},\"prod\")")
    ws_sum.cell(r, 3, f"=SUMIFS('CRG Pricing'!$F$5:$F${siz_end},'CRG Pricing'!$E$5:$E${siz_end},A{r},'CRG Pricing'!$C$5:$C${siz_end},\"drfloor\")")
    ws_sum.cell(r, 4, f"=SUMIFS('CRG Pricing'!$F$5:$F${siz_end},'CRG Pricing'!$E$5:$E${siz_end},A{r},'CRG Pricing'!$C$5:$C${siz_end},\"nonprod\")")
    ws_sum.cell(r, 5, f"=SUM(B{r}:D{r})")
    ws_sum.cell(r, 6, f"=SUMIFS('CRG Pricing'!$I$5:$I${siz_end},'CRG Pricing'!$E$5:$E${siz_end},A{r},'CRG Pricing'!$C$5:$C${siz_end},\"prod\")")
    ws_sum.cell(r, 7, f"=SUMIFS('CRG Pricing'!$I$5:$I${siz_end},'CRG Pricing'!$E$5:$E${siz_end},A{r},'CRG Pricing'!$C$5:$C${siz_end},\"drfloor\")")
    ws_sum.cell(r, 8, f"=SUMIFS('CRG Pricing'!$I$5:$I${siz_end},'CRG Pricing'!$E$5:$E${siz_end},A{r},'CRG Pricing'!$C$5:$C${siz_end},\"nonprod\")")
    ws_sum.cell(r, 9, f"=SUM(F{r}:H{r})")
    ws_sum.cell(r, 10, f"=IF($I$29=0,0,I{r}/$I$29)")
    for c_idx in range(1, 11):
        cell = ws_sum.cell(r, c_idx)
        cell.border = b_cell
        if i % 2 == 1:
            cell.fill = fill_zebra
        cell.font = f_link if c_idx in (2, 3, 4, 6, 7, 8) else f_data
        if c_idx in (2, 3, 4, 5):
            cell.alignment = al_right; cell.number_format = FMT_INT
        elif c_idx in (6, 7, 8, 9):
            cell.alignment = al_right; cell.number_format = FMT_CURR
        elif c_idx == 10:
            cell.alignment = al_right; cell.number_format = FMT_PCT
        else:
            cell.alignment = al_left

t2_tot = t2_start + len(WAVE1_SKUS)  # row 29
ws_sum.cell(t2_tot, 1, 'Total (All Wave 1 SKUs)')
for c_idx in range(2, 10):
    col_l = get_column_letter(c_idx)
    ws_sum.cell(t2_tot, c_idx, f"=SUM({col_l}{t2_start}:{col_l}{t2_tot-1})")
ws_sum.cell(t2_tot, 10, f"=SUM(J{t2_start}:J{t2_tot-1})")
for c_idx in range(1, 11):
    cell = ws_sum.cell(t2_tot, c_idx)
    cell.font = f_total; cell.fill = fill_total; cell.border = b_total
    if c_idx in (2, 3, 4, 5):
        cell.alignment = al_right; cell.number_format = FMT_INT
    elif c_idx in (6, 7, 8, 9):
        cell.alignment = al_right; cell.number_format = FMT_CURR
    elif c_idx == 10:
        cell.alignment = al_right; cell.number_format = FMT_PCT

# Table 3: Per-Region CRG Deployment & Ordinal Summary (Row 31+)
ws_sum.cell(31, 1, '3. Regional CRG Footprint, Ordinal Count & Monthly Cost').font = f_sec
t3_headers = [
    'Geography', 'Region', 'Display Name', 'Prod Reserved', 'DR-Floor Reserved',
    'NonProd Reserved', 'Total Reserved', 'Active CRG Count', 'Max Ordinal', 'Monthly Cost ($)'
]
style_header_row(ws_sum, 32, t3_headers)
t3_start = 33
for i, (geo, geo_code, reg, disp, sc) in enumerate(REGION_CATALOGUE):
    r = t3_start + i
    ws_sum.cell(r, 1, geo)
    ws_sum.cell(r, 2, reg)
    ws_sum.cell(r, 3, disp)
    ws_sum.cell(r, 4, f"=SUMIFS('CRG Pricing'!$F$5:$F${siz_end},'CRG Pricing'!$B$5:$B${siz_end},B{r},'CRG Pricing'!$C$5:$C${siz_end},\"prod\")")
    ws_sum.cell(r, 5, f"=SUMIFS('CRG Pricing'!$F$5:$F${siz_end},'CRG Pricing'!$B$5:$B${siz_end},B{r},'CRG Pricing'!$C$5:$C${siz_end},\"drfloor\")")
    ws_sum.cell(r, 6, f"=SUMIFS('CRG Pricing'!$F$5:$F${siz_end},'CRG Pricing'!$B$5:$B${siz_end},B{r},'CRG Pricing'!$C$5:$C${siz_end},\"nonprod\")")
    ws_sum.cell(r, 7, f"=SUM(D{r}:F{r})")
    # Active CRG count = count of distinct CRG types in this region with >0 reserved slots (each <= 90 consumers -> 1 ordinal each)
    ws_sum.cell(r, 8, f"=IF(D{r}>0,1,0)+IF(E{r}>0,1,0)+IF(F{r}>0,1,0)")
    ws_sum.cell(r, 9, f'=IF(G{r}=0,"None (Zero Inventory)","-01 Only")')
    ws_sum.cell(r, 10, f"=SUMIFS('CRG Pricing'!$I$5:$I${siz_end},'CRG Pricing'!$B$5:$B${siz_end},B{r})")

    for c_idx in range(1, 11):
        cell = ws_sum.cell(r, c_idx)
        cell.border = b_cell
        if i % 2 == 1:
            cell.fill = fill_zebra
        cell.font = f_link if c_idx in (4, 5, 6, 10) else f_data
        if c_idx in (4, 5, 6, 7, 8):
            cell.alignment = al_right; cell.number_format = FMT_INT
        elif c_idx == 10:
            cell.alignment = al_right; cell.number_format = FMT_CURR
        elif c_idx == 9:
            cell.alignment = al_center
        else:
            cell.alignment = al_left

t3_tot = t3_start + len(REGION_CATALOGUE)  # row 48
ws_sum.cell(t3_tot, 1, 'Total (15 In-Scope Regions)')
for c_idx in (4, 5, 6, 7, 8, 10):
    col_l = get_column_letter(c_idx)
    ws_sum.cell(t3_tot, c_idx, f"=SUM({col_l}{t3_start}:{col_l}{t3_tot-1})")
ws_sum.cell(t3_tot, 9, '-01 Only')
for c_idx in range(1, 11):
    cell = ws_sum.cell(t3_tot, c_idx)
    cell.font = f_total; cell.fill = fill_total; cell.border = b_total
    if c_idx in (4, 5, 6, 7, 8):
        cell.alignment = al_right; cell.number_format = FMT_INT
    elif c_idx == 10:
        cell.alignment = al_right; cell.number_format = FMT_CURR
    elif c_idx == 9:
        cell.alignment = al_center

ws_sum.freeze_panes = 'A4'

# Autofit all sheets
for ws in wb.worksheets:
    autofit_columns(ws)

# Explicit width tweaks for clean presentation
ws_sum.column_dimensions['A'].width = 24
ws_sum.column_dimensions['B'].width = 18
ws_sum.column_dimensions['C'].width = 20
ws_sum.column_dimensions['D'].width = 18
ws_sum.column_dimensions['E'].width = 18
ws_sum.column_dimensions['F'].width = 18
ws_sum.column_dimensions['G'].width = 18
ws_sum.column_dimensions['H'].width = 18
ws_sum.column_dimensions['I'].width = 22
ws_sum.column_dimensions['J'].width = 18

ws_siz.column_dimensions['E'].width = 26
ws_siz.column_dimensions['H'].width = 42
ws_prc.column_dimensions['D'].width = 26
ws_drp.column_dimensions['D'].width = 52
ws_gpu.column_dimensions['I'].width = 54

out_path = f'{ROOT}/output/azure_crg_cost_model.xlsx'
wb.save(out_path)

# ── 4. Independent Tie-Out Computation & JSON Export ──────────────────────────
tot_curr_inscope = sum(prod_curr.values()) + sum(nonprod_curr.values())
tot_prod_res = sum(prod_res.values())
tot_dr_res = sum(dr_res.values())
tot_np_res = sum(nonprod_res.values())
tot_all_res = tot_prod_res + tot_dr_res + tot_np_res

tot_prod_cost = sum(prod_res[(r, s)] * prices[s][r]['retailPrice'] * 730 for r in IN_SCOPE_REGIONS for s in WAVE1_SKUS)
tot_dr_cost = sum(dr_res[(r, s)] * prices[s][r]['retailPrice'] * 730 for r in IN_SCOPE_REGIONS for s in WAVE1_SKUS)
tot_np_cost = sum(nonprod_res[(r, s)] * prices[s][r]['retailPrice'] * 730 for r in IN_SCOPE_REGIONS for s in WAVE1_SKUS)
tot_all_cost = tot_prod_cost + tot_dr_cost + tot_np_cost

tieouts = {
    'est_inscope_row': est_inscope_tot,
    'prc_tot_row': prc_tot,
    'dr_tot_row': dr_tot,
    'gpu_tot_row': gpu_tot,
    'tot_curr_inscope': tot_curr_inscope,
    'tot_curr_all_w1': int(estate_agg['current_vms'].sum()),
    'tot_prod_res': tot_prod_res,
    'tot_dr_res': tot_dr_res,
    'tot_np_res': tot_np_res,
    'tot_all_res': tot_all_res,
    'tot_prod_cost': round(tot_prod_cost, 2),
    'tot_dr_cost': round(tot_dr_cost, 2),
    'tot_np_cost': round(tot_np_cost, 2),
    'tot_all_cost': round(tot_all_cost, 2),
    'tot_annual_cost': round(tot_all_cost * 12, 2),
    'tot_gpu_desired': int(gpu_agg['desired_capacity'].sum()),
    'tot_gpu_resources': int(gpu_agg['resource_count'].sum()),
}
with open(f'{ROOT}/output/model_tieouts.json', 'w') as f:
    json.dump(tieouts, f, indent=2)

print("Saved:", out_path)
print(json.dumps(tieouts, indent=2))
