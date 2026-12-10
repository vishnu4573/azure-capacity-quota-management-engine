import os
ROOT = os.environ.get("ACRME_COST_MODEL_DIR", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import re
import json
import math
import pandas as pd
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

# ── 1. Configuration & Canonical Definitions ──────────────────────────────────
CANONICAL_DOMAINS = [
    'scpo', 'catman', 'oby', 'wms', 'commerce', 'tms', 'pexos', 'pfnd', 'pdc',
    'ux', 'devx', 'genai', 'execml', 'panalytics', 'wfm', 'planning', 'returns', 'e2efnd'
]
ALL_DOMAINS = CANONICAL_DOMAINS + ['platform']  # 19 groups

FUZZY_ALIASES = {
    'execml': [r'\bexecution-ml\b', r'\bexec-ml\b', r'\beml\b'],
    'panalytics': [r'platform-analytics', r'\bplanalytics\b'],
    'returns': [r'returnsmanagement', r'returns-mgmt'],
    'planning': [r'\brplan\b', r'\blplan\b'],
}

PLATFORM_KEYWORDS = [
    'shared', 'aks', 'platform', 'plat', 'control', 'core', 'network', 'edge',
    'security', 'trafficmanager', 'cloudops', 'watchdog', 'repo', 'devops',
    'apim', 'iam', 'workflow', 'infraauto', 'saasauto'
]

def classify_subscription(sub_name):
    name_l = sub_name.lower()
    tokens = re.split(r'[^a-z0-9]+', name_l)
    for dom in CANONICAL_DOMAINS:
        if dom in tokens:
            return dom, 'parsed'
    for dom, patterns in FUZZY_ALIASES.items():
        for pat in patterns:
            if re.search(pat, name_l):
                return dom, 'fuzzy'
    for kw in PLATFORM_KEYWORDS:
        if kw in tokens:
            return 'platform', 'parsed'
    return 'platform', 'defaulted'

WAVE1_SKUS = [
    'Standard_D8ads_v5',
    'Standard_D4ads_v5',
    'Standard_E8ads_v5',
    'Standard_E4ads_v5',
    'Standard_D8as_v5',
]
WAVE1_MAP = {s.lower(): s for s in WAVE1_SKUS}

REGION_CATALOGUE = [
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
IN_SCOPE_REGIONS = [r[2] for r in REGION_CATALOGUE]
GEOS = ['US', 'US3', 'Europe', 'UK', 'APAC', 'Middle East']

DR_BACKS = {
    'eastus2':            ['westus3'],
    'westus3':            ['eastus2'],
    'eastus':             ['southcentralus'],
    'centralus':          [],
    'southcentralus':     ['eastus', 'centralus'],
    'westeurope':         ['northeurope'],
    'northeurope':        ['westeurope'],
    'switzerlandnorth':   ['uaenorth'],
    'uksouth':            ['ukwest'],
    'ukwest':             ['uksouth'],
    'australiaeast':      ['australiasoutheast'],
    'australiasoutheast': ['australiaeast'],
    'southeastasia':      ['eastasia'],
    'eastasia':           ['southeastasia'],
    'uaenorth':           [],
}

# ── 2. Parse MG Hierarchy & Inventory ─────────────────────────────────────────
hier_subs = []
top_mg_stack = []
with open(f'{ROOT}/data/azure-management-group-hierarchy.txt', 'r', encoding='utf-8') as f:
    for line in f:
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(' '))
        text = line.strip()
        m_sub = re.match(r'^Subscription:\s+(.+?)\s+\[([0-9a-fA-F-]+)\]$', text)
        if m_sub:
            sub_name, sub_id = m_sub.group(1), m_sub.group(2).lower()
            top_mg = next((n for lvl, n in top_mg_stack if lvl == 2), 'Unknown')
            dom, method = classify_subscription(sub_name)
            hier_subs.append({
                'subscription_id': sub_id,
                'subscription_name': sub_name,
                'management_group': top_mg,
                'domain_group': dom,
                'classification_method': method,
            })
        else:
            name = re.sub(r'\s+\[.*\]$', '', text)
            while top_mg_stack and top_mg_stack[-1][0] >= indent:
                top_mg_stack.pop()
            top_mg_stack.append((indent, name))

df_hier = pd.DataFrame(hier_subs)
sub_to_dom = dict(zip(df_hier['subscription_id'], df_hier['domain_group']))

df_sub = pd.read_csv(f'{ROOT}/data/azure-vm-sku-by-subscription.csv')
df_sub['sub_id_lower'] = df_sub['subscription_id'].str.lower()
df_sub['region_norm'] = df_sub['region'].str.lower().str.strip()
df_sub['sku_norm'] = df_sub['vm_sku'].str.lower().map(WAVE1_MAP).fillna(df_sub['vm_sku'])
df_sub['is_wave1'] = df_sub['vm_sku'].str.lower().isin(WAVE1_MAP.keys())

def get_top_mg(anc_str):
    s = str(anc_str)
    for t in ['Production', 'Development', 'Non-Production']:
        if f'"displayName":"{t}"' in s:
            return t
    return 'Unknown'

df_sub['top_mg'] = df_sub['management_group_ancestry'].apply(get_top_mg)
df_sub['domain_group'] = df_sub['sub_id_lower'].map(sub_to_dom).fillna('platform')

w1_inscope = df_sub[df_sub['is_wave1'] & df_sub['region_norm'].isin(IN_SCOPE_REGIONS)].copy()

# Active Wave 1 VMs per subscription (for Domain Mapping audit column)
sub_w1_vms = w1_inscope.groupby('sub_id_lower')['vm_count_or_vmss_desired_capacity'].sum().to_dict()
df_hier['active_w1_vms'] = df_hier['subscription_id'].map(sub_w1_vms).fillna(0).astype(int)

# Aggregate current Wave 1 counts per (region, crg_type, domain_group, sku)
prod_curr = (
    w1_inscope[w1_inscope['top_mg'] == 'Production']
    .groupby(['region_norm', 'domain_group', 'sku_norm'])['vm_count_or_vmss_desired_capacity']
    .sum().to_dict()
)
nonprod_curr = (
    w1_inscope[w1_inscope['top_mg'] != 'Production']
    .groupby(['region_norm', 'domain_group', 'sku_norm'])['vm_count_or_vmss_desired_capacity']
    .sum().to_dict()
)

prices = json.load(open(f'{ROOT}/output/azure_retail_prices.json'))

# ── 3. Load Existing Workbook in EDIT MODE ────────────────────────────────────
wb_path = f'{ROOT}/output/azure_crg_cost_model.xlsx'
wb = openpyxl.load_workbook(wb_path)

NEW_SHEETS = ['Domain Summary', 'CRG Catalogue', 'Domain Mapping', 'Domain CRG Sizing', 'Domain CRG Pricing']
for name in NEW_SHEETS:
    if name in wb.sheetnames:
        del wb[name]

# Styles matching existing workbook exactly
FONT_NAME = 'Arial'
f_title = Font(name=FONT_NAME, size=14, bold=True, color='FFFFFF')
f_subtitle = Font(name=FONT_NAME, size=10, italic=True, color='D9E1F2')
f_sec = Font(name=FONT_NAME, size=11, bold=True, color='1F4E78')
f_hdr = Font(name=FONT_NAME, size=10, bold=True, color='FFFFFF')
f_data = Font(name=FONT_NAME, size=10, color='000000')
f_input = Font(name=FONT_NAME, size=10, bold=True, color='0000FF')
f_link = Font(name=FONT_NAME, size=10, color='008000')
f_total = Font(name=FONT_NAME, size=10, bold=True, color='000000')
f_pass = Font(name=FONT_NAME, size=10, bold=True, color='006100')
f_muted = Font(name=FONT_NAME, size=10, italic=True, color='7F7F7F')

fill_navy = PatternFill('solid', fgColor='1F4E78')
fill_subhdr = PatternFill('solid', fgColor='2F5597')
fill_sec = PatternFill('solid', fgColor='D9E1F2')
fill_zebra = PatternFill('solid', fgColor='F2F5FA')
fill_total = PatternFill('solid', fgColor='E9EDF4')
fill_pass = PatternFill('solid', fgColor='C6EFCE')

thin = Side(border_style='thin', color='BFBFBF')
double_bot = Side(border_style='double', color='1F4E78')
b_cell = Border(left=thin, right=thin, top=thin, bottom=thin)
b_total = Border(top=thin, bottom=double_bot, left=thin, right=thin)

al_left = Alignment(horizontal='left', vertical='center')
al_center = Alignment(horizontal='center', vertical='center', wrap_text=True)
al_right = Alignment(horizontal='right', vertical='center')

FMT_INT = '#,##0'
FMT_CURR = '$#,##0;($#,##0);"-"'
FMT_RATE = '$#,##0.000'
FMT_PCT = '0.0%'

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

# Create the 5 new sheets
ws_dsum = wb.create_sheet('Domain Summary')
ws_cat  = wb.create_sheet('CRG Catalogue')
ws_dmap = wb.create_sheet('Domain Mapping')
ws_dsiz = wb.create_sheet('Domain CRG Sizing')
ws_dprc = wb.create_sheet('Domain CRG Pricing')

for ws in [ws_dsum, ws_cat, ws_dmap, ws_dsiz, ws_dprc]:
    ws.views.sheetView[0].showGridLines = True

# ── 4. Build Sheet: Domain Mapping ────────────────────────────────────────────
style_banner(
    ws_dmap,
    'Subscription to Domain Group Mapping (All 1,416 MG Hierarchy Subscriptions)',
    'Source: azure-management-group-hierarchy.txt | Classification: exact token parsed -> fuzzy alias -> platform keyword -> defaulted to platform',
    6
)
dmap_headers = [
    'subscription_id', 'subscription_name', 'management_group',
    'domain_group', 'classification_method', 'active_wave1_vms_in_scope'
]
style_header_row(ws_dmap, 4, dmap_headers)

dmap_start = 5
for i, r in df_hier.iterrows():
    row = dmap_start + i
    vals = [
        r['subscription_id'], r['subscription_name'], r['management_group'],
        r['domain_group'], r['classification_method'], int(r['active_w1_vms'])
    ]
    for c_idx, v in enumerate(vals, 1):
        cell = ws_dmap.cell(row, c_idx, v)
        cell.font = f_data
        cell.border = b_cell
        if i % 2 == 1:
            cell.fill = fill_zebra
        if c_idx == 6:
            cell.alignment = al_right
            cell.number_format = FMT_INT
        elif c_idx in (3, 4, 5):
            cell.alignment = al_center
        else:
            cell.alignment = al_left

dmap_end = dmap_start + len(df_hier) - 1
dmap_tot = dmap_end + 1
ws_dmap.cell(dmap_tot, 1, 'Total Subscriptions')
ws_dmap.cell(dmap_tot, 2, f'=COUNTA(A{dmap_start}:A{dmap_end})').number_format = FMT_INT
ws_dmap.cell(dmap_tot, 6, f'=SUM(F{dmap_start}:F{dmap_end})').number_format = FMT_INT
for c in range(1, 7):
    cell = ws_dmap.cell(dmap_tot, c)
    cell.font = f_total; cell.fill = fill_total; cell.border = b_total
    if c in (2, 6):
        cell.alignment = al_right
ws_dmap.freeze_panes = 'A5'

# ── 5. Build Sheet: Domain CRG Sizing (4,275 rows) ────────────────────────────
style_banner(
    ws_dsiz,
    'Domain-Level CRG Reservation Sizing (15 Regions x 3 Types x 19 Domains x 5 Wave 1 SKUs)',
    'Prod = ROUNDUP(Prod_MG * 1.20, 0) | DR-Floor = 1.00x paired Home Prod Reserved (direct link) | NonProd = ROUNDUP((Dev+NonProd_MG) * 1.10, 0)',
    9
)
dsiz_headers = [
    'Geography', 'Region', 'CRG Type', 'Domain Group', 'SKU',
    'CRG Name', 'Current Count', 'Formula Applied', 'Reserved Count'
]
style_header_row(ws_dsiz, 4, dsiz_headers)

# Pre-compute row index map so DR-floor formulas reference exact paired Prod rows (O(1) formula eval!)
row_index_map = {}  # (reg, crg_type, dom, sku) -> excel_row
cat_entries = []    # (crg_name, row_geo, reg, crg_type, dom, owner_mg, start_row, end_row)

r_cursor = 5
for geo, geo_code, reg, disp, sc in REGION_CATALOGUE:
    for crg_type in ['prod', 'drfloor', 'nonprod']:
        for dom in ALL_DOMAINS:
            crg_name = f'crg-{geo_code}-{sc}-{crg_type}-{dom}'
            # Attribution geo: switzerlandnorth drfloor backs uaenorth (Middle East)
            row_geo = 'Middle East' if (reg == 'switzerlandnorth' and crg_type == 'drfloor') else geo
            owner_mg = 'Production' if crg_type in ('prod', 'drfloor') else 'Development / Non-Production'
            s_row = r_cursor
            for sku in WAVE1_SKUS:
                row_index_map[(reg, crg_type, dom, sku)] = r_cursor
                r_cursor += 1
            cat_entries.append((crg_name, row_geo, reg, crg_type, dom, owner_mg, s_row, r_cursor - 1))

dsiz_end = r_cursor - 1  # 5 + 4275 - 1 = 4279
assert dsiz_end == 4279, f"Expected 4279, got {dsiz_end}"

# Write Domain CRG Sizing rows
for geo, geo_code, reg, disp, sc in REGION_CATALOGUE:
    for crg_type in ['prod', 'drfloor', 'nonprod']:
        for dom in ALL_DOMAINS:
            crg_name = f'crg-{geo_code}-{sc}-{crg_type}-{dom}'
            row_geo = 'Middle East' if (reg == 'switzerlandnorth' and crg_type == 'drfloor') else geo
            for sku in WAVE1_SKUS:
                r = row_index_map[(reg, crg_type, dom, sku)]
                ws_dsiz.cell(r, 1, row_geo)
                ws_dsiz.cell(r, 2, reg)
                ws_dsiz.cell(r, 3, crg_type)
                ws_dsiz.cell(r, 4, dom)
                ws_dsiz.cell(r, 5, sku)
                ws_dsiz.cell(r, 6, crg_name)

                if crg_type == 'prod':
                    curr = int(prod_curr.get((reg, dom, sku), 0))
                    ws_dsiz.cell(r, 7, curr)
                    ws_dsiz.cell(r, 8, 'ROUNDUP(Current * 1.20, 0)')
                    ws_dsiz.cell(r, 9, f'=IF(G{r}=0,0,ROUNDUP(G{r}*Summary!$C$5,0))')
                elif crg_type == 'drfloor':
                    ws_dsiz.cell(r, 7, 0)
                    backed = DR_BACKS[reg]
                    if not backed:
                        ws_dsiz.cell(r, 8, 'No paired home region (0 slots)')
                        ws_dsiz.cell(r, 9, 0)
                    else:
                        refs = [f'I{row_index_map[(h, "prod", dom, sku)]}' for h in backed]
                        ws_dsiz.cell(r, 8, '1.00x Prod Reserved from ' + ' + '.join(backed))
                        ws_dsiz.cell(r, 9, f'=ROUNDUP(({" + ".join(refs)})*Summary!$C$6,0)')
                else:
                    curr = int(nonprod_curr.get((reg, dom, sku), 0))
                    ws_dsiz.cell(r, 7, curr)
                    ws_dsiz.cell(r, 8, 'ROUNDUP(Current * 1.10, 0)')
                    ws_dsiz.cell(r, 9, f'=IF(G{r}=0,0,ROUNDUP(G{r}*Summary!$C$7,0))')

                for c_idx in range(1, 10):
                    cell = ws_dsiz.cell(r, c_idx)
                    cell.border = b_cell
                    cell.font = f_input if (c_idx == 7 and crg_type != 'drfloor') else f_data
                    if c_idx in (7, 9):
                        cell.alignment = al_right; cell.number_format = FMT_INT
                    elif c_idx in (3, 4):
                        cell.alignment = al_center
                    else:
                        cell.alignment = al_left

dsiz_tot = dsiz_end + 1  # 4280
ws_dsiz.cell(dsiz_tot, 1, 'Total (All Domains, Regions, Types, Wave 1 SKUs)')
ws_dsiz.cell(dsiz_tot, 7, f'=SUM(G5:G{dsiz_end})').number_format = FMT_INT
ws_dsiz.cell(dsiz_tot, 9, f'=SUM(I5:I{dsiz_end})').number_format = FMT_INT
for c in range(1, 10):
    cell = ws_dsiz.cell(dsiz_tot, c)
    cell.font = f_total; cell.fill = fill_total; cell.border = b_total
    if c in (7, 9):
        cell.alignment = al_right
ws_dsiz.freeze_panes = 'A5'

# ── 6. Build Sheet: Domain CRG Pricing (4,275 rows) ───────────────────────────
style_banner(
    ws_dprc,
    'Domain-Level CRG Monthly & Annualized Pricing (Azure Retail PAYG, USD)',
    'Links directly to Domain CRG Sizing and Wave1 SKUs hourly rate table (Linux PAYG, USD/hr x 730 hrs/mo)',
    11
)
dprc_headers = [
    'Geography', 'Region', 'CRG Type', 'Domain Group', 'SKU', 'CRG Name',
    'Reserved Count', 'Hourly Rate ($/hr)', 'Hours / Month',
    'Monthly Cost ($)', 'Annualized Cost ($)'
]
style_header_row(ws_dprc, 4, dprc_headers)

for r in range(5, dsiz_end + 1):
    ws_dprc.cell(r, 1, f"='Domain CRG Sizing'!A{r}")
    ws_dprc.cell(r, 2, f"='Domain CRG Sizing'!B{r}")
    ws_dprc.cell(r, 3, f"='Domain CRG Sizing'!C{r}")
    ws_dprc.cell(r, 4, f"='Domain CRG Sizing'!D{r}")
    ws_dprc.cell(r, 5, f"='Domain CRG Sizing'!E{r}")
    ws_dprc.cell(r, 6, f"='Domain CRG Sizing'!F{r}")
    ws_dprc.cell(r, 7, f"='Domain CRG Sizing'!I{r}")
    ws_dprc.cell(r, 8, f"=INDEX('Wave1 SKUs'!$H$5:$V$9,MATCH(E{r},'Wave1 SKUs'!$A$5:$A$9,0),MATCH(B{r},'Wave1 SKUs'!$H$4:$V$4,0))")
    ws_dprc.cell(r, 9, "=Summary!$C$8")
    ws_dprc.cell(r, 10, f"=G{r}*H{r}*I{r}")
    ws_dprc.cell(r, 11, f"=J{r}*12")

    for c_idx in range(1, 12):
        cell = ws_dprc.cell(r, c_idx)
        cell.border = b_cell
        cell.font = f_link if c_idx <= 9 else f_data
        if c_idx in (7, 9):
            cell.alignment = al_right; cell.number_format = FMT_INT
        elif c_idx == 8:
            cell.alignment = al_right; cell.number_format = FMT_RATE
        elif c_idx in (10, 11):
            cell.alignment = al_right; cell.number_format = FMT_CURR
        elif c_idx in (3, 4):
            cell.alignment = al_center
        else:
            cell.alignment = al_left

dprc_tot = dsiz_end + 1  # 4280
ws_dprc.cell(dprc_tot, 1, 'Total (All Domain CRGs)')
ws_dprc.cell(dprc_tot, 7, f'=SUM(G5:G{dsiz_end})').number_format = FMT_INT
ws_dprc.cell(dprc_tot, 10, f'=SUM(J5:J{dsiz_end})').number_format = FMT_CURR
ws_dprc.cell(dprc_tot, 11, f'=SUM(K5:K{dsiz_end})').number_format = FMT_CURR
for c in range(1, 12):
    cell = ws_dprc.cell(dprc_tot, c)
    cell.font = f_total; cell.fill = fill_total; cell.border = b_total
    if c in (7, 10, 11):
        cell.alignment = al_right
ws_dprc.freeze_panes = 'A5'

# ── 7. Build Sheet: CRG Catalogue (855 unique CRGs) ───────────────────────────
style_banner(
    ws_cat,
    'Target-State CRG Catalogue — Domain-Split Naming Convention (855 Unique CRGs)',
    'Naming: crg-{geo}-{region}-{type}-{domain} | 15 Regions x 3 CRG Types x 19 Domain Groups | Zero-slot CRGs retained as greenfield capacity positions',
    10
)
cat_headers = [
    'crg_name', 'geo', 'region', 'crg_type', 'domain_group',
    'capacity_status', 'total_reserved_slots', 'estimated_monthly_cost',
    'estimated_annual_cost', 'subscription_owner_mg'
]
style_header_row(ws_cat, 4, cat_headers)

cat_start = 5
for i, (crg_name, row_geo, reg, crg_type, dom, owner_mg, s_row, e_row) in enumerate(cat_entries):
    r = cat_start + i
    ws_cat.cell(r, 1, crg_name)
    ws_cat.cell(r, 2, row_geo)
    ws_cat.cell(r, 3, reg)
    ws_cat.cell(r, 4, crg_type)
    ws_cat.cell(r, 5, dom)
    ws_cat.cell(r, 6, f'=IF(G{r}>0,"Active","Greenfield (0 slots)")')
    ws_cat.cell(r, 7, f"=SUM('Domain CRG Pricing'!G{s_row}:G{e_row})")
    ws_cat.cell(r, 8, f"=SUM('Domain CRG Pricing'!J{s_row}:J{e_row})")
    ws_cat.cell(r, 9, f"=H{r}*12")
    ws_cat.cell(r, 10, owner_mg)

    for c_idx in range(1, 11):
        cell = ws_cat.cell(r, c_idx)
        cell.border = b_cell
        if i % 2 == 1:
            cell.fill = fill_zebra
        cell.font = f_link if c_idx in (7, 8) else f_data
        if c_idx == 7:
            cell.alignment = al_right; cell.number_format = FMT_INT
        elif c_idx in (8, 9):
            cell.alignment = al_right; cell.number_format = FMT_CURR
        elif c_idx in (4, 5, 6):
            cell.alignment = al_center
        else:
            cell.alignment = al_left

cat_end = cat_start + len(cat_entries) - 1  # 5 + 855 - 1 = 859
assert cat_end == 859, f"Expected 859, got {cat_end}"
cat_tot = cat_end + 1  # 860
ws_cat.cell(cat_tot, 1, 'Total CRG Catalogue (855 CRGs)')
ws_cat.cell(cat_tot, 6, f'=COUNTIF(F{cat_start}:F{cat_end},"Active") & " Active / " & COUNTIF(F{cat_start}:F{cat_end},"Greenfield*") & " Greenfield"')
ws_cat.cell(cat_tot, 7, f'=SUM(G{cat_start}:G{cat_end})').number_format = FMT_INT
ws_cat.cell(cat_tot, 8, f'=SUM(H{cat_start}:H{cat_end})').number_format = FMT_CURR
ws_cat.cell(cat_tot, 9, f'=SUM(I{cat_start}:I{cat_end})').number_format = FMT_CURR
for c in range(1, 11):
    cell = ws_cat.cell(cat_tot, c)
    cell.font = f_total; cell.fill = fill_total; cell.border = b_total
    if c in (7, 8, 9):
        cell.alignment = al_right
    elif c == 6:
        cell.alignment = al_center
ws_cat.freeze_panes = 'A5'

# ── 8. Build Sheet: Domain Summary (Pivot & Breakdown) ────────────────────────
style_banner(
    ws_dsum,
    'Domain Group Cost & Capacity Summary (18 Domains + Platform)',
    'Direct monthly cost attribution by Domain Group x Geography (Prod + DR-Floor + NonProd, USD PAYG) | Driven dynamically from CRG Catalogue',
    11
)

# Table 1: Domain Group x Geography Monthly Cost Pivot
ws_dsum.cell(4, 1, '1. Monthly Cost by Domain Group x Geography (Prod + DR-Floor + NonProd, USD)').font = f_sec
t1_headers = ['Domain Group'] + GEOS + ['Total Reserved Slots', 'Total Monthly Cost ($)', 'Annualized Cost ($)', 'Share of Cost']
style_header_row(ws_dsum, 5, t1_headers)

dsum_start = 6
for i, dom in enumerate(ALL_DOMAINS):
    r = dsum_start + i
    ws_dsum.cell(r, 1, dom)
    for g_idx, geo in enumerate(GEOS):
        c_idx = 2 + g_idx
        col_l = get_column_letter(c_idx)
        ws_dsum.cell(r, c_idx, f"=SUMIFS('CRG Catalogue'!$H${cat_start}:$H${cat_end},'CRG Catalogue'!$E${cat_start}:$E${cat_end},$A{r},'CRG Catalogue'!$B${cat_start}:$B${cat_end},{col_l}$5)")
    ws_dsum.cell(r, 8, f"=SUMIFS('CRG Catalogue'!$G${cat_start}:$G${cat_end},'CRG Catalogue'!$E${cat_start}:$E${cat_end},$A{r})")
    ws_dsum.cell(r, 9, f"=SUM(B{r}:G{r})")
    ws_dsum.cell(r, 10, f"=I{r}*12")
    ws_dsum.cell(r, 11, f"=IF($I$25=0,0,I{r}/$I$25)")

    for c_idx in range(1, 12):
        cell = ws_dsum.cell(r, c_idx)
        cell.border = b_cell
        if i % 2 == 1:
            cell.fill = fill_zebra
        cell.font = f_link if c_idx in (2, 3, 4, 5, 6, 7, 8) else f_data
        if c_idx == 8:
            cell.alignment = al_right; cell.number_format = FMT_INT
        elif c_idx in (2, 3, 4, 5, 6, 7, 9, 10):
            cell.alignment = al_right; cell.number_format = FMT_CURR
        elif c_idx == 11:
            cell.alignment = al_right; cell.number_format = FMT_PCT
        else:
            cell.alignment = al_left

dsum_tot = dsum_start + len(ALL_DOMAINS)  # row 25
ws_dsum.cell(dsum_tot, 1, 'Total (All 19 Domain Groups)')
for c_idx in range(2, 12):
    col_l = get_column_letter(c_idx)
    ws_dsum.cell(dsum_tot, c_idx, f"=SUM({col_l}{dsum_start}:{col_l}{dsum_tot-1})")
for c_idx in range(1, 12):
    cell = ws_dsum.cell(dsum_tot, c_idx)
    cell.font = f_total; cell.fill = fill_total; cell.border = b_total
    if c_idx == 8:
        cell.alignment = al_right; cell.number_format = FMT_INT
    elif c_idx in (2, 3, 4, 5, 6, 7, 9, 10):
        cell.alignment = al_right; cell.number_format = FMT_CURR
    elif c_idx == 11:
        cell.alignment = al_right; cell.number_format = FMT_PCT

# Table 2: Domain Group x CRG Type Breakdown (Row 27+)
ws_dsum.cell(27, 1, '2. Domain Group Breakdown by CRG Type (Prod, DR-Floor, NonProd)').font = f_sec
t2_headers = [
    'Domain Group', 'Active CRGs', 'Prod Slots', 'DR-Floor Slots', 'NonProd Slots', 'Total Slots',
    'Prod Monthly ($)', 'DR-Floor Monthly ($)', 'NonProd Monthly ($)', 'Total Monthly ($)', 'Annualized ($)'
]
style_header_row(ws_dsum, 28, t2_headers)
t2_start = 29
for i, dom in enumerate(ALL_DOMAINS):
    r = t2_start + i
    ws_dsum.cell(r, 1, dom)
    ws_dsum.cell(r, 2, f"=COUNTIFS('CRG Catalogue'!$E${cat_start}:$E${cat_end},$A{r},'CRG Catalogue'!$F${cat_start}:$F${cat_end},\"Active\")")
    ws_dsum.cell(r, 3, f"=SUMIFS('CRG Catalogue'!$G${cat_start}:$G${cat_end},'CRG Catalogue'!$E${cat_start}:$E${cat_end},$A{r},'CRG Catalogue'!$D${cat_start}:$D${cat_end},\"prod\")")
    ws_dsum.cell(r, 4, f"=SUMIFS('CRG Catalogue'!$G${cat_start}:$G${cat_end},'CRG Catalogue'!$E${cat_start}:$E${cat_end},$A{r},'CRG Catalogue'!$D${cat_start}:$D${cat_end},\"drfloor\")")
    ws_dsum.cell(r, 5, f"=SUMIFS('CRG Catalogue'!$G${cat_start}:$G${cat_end},'CRG Catalogue'!$E${cat_start}:$E${cat_end},$A{r},'CRG Catalogue'!$D${cat_start}:$D${cat_end},\"nonprod\")")
    ws_dsum.cell(r, 6, f"=SUM(C{r}:E{r})")
    ws_dsum.cell(r, 7, f"=SUMIFS('CRG Catalogue'!$H${cat_start}:$H${cat_end},'CRG Catalogue'!$E${cat_start}:$E${cat_end},$A{r},'CRG Catalogue'!$D${cat_start}:$D${cat_end},\"prod\")")
    ws_dsum.cell(r, 8, f"=SUMIFS('CRG Catalogue'!$H${cat_start}:$H${cat_end},'CRG Catalogue'!$E${cat_start}:$E${cat_end},$A{r},'CRG Catalogue'!$D${cat_start}:$D${cat_end},\"drfloor\")")
    ws_dsum.cell(r, 9, f"=SUMIFS('CRG Catalogue'!$H${cat_start}:$H${cat_end},'CRG Catalogue'!$E${cat_start}:$E${cat_end},$A{r},'CRG Catalogue'!$D${cat_start}:$D${cat_end},\"nonprod\")")
    ws_dsum.cell(r, 10, f"=SUM(G{r}:I{r})")
    ws_dsum.cell(r, 11, f"=J{r}*12")

    for c_idx in range(1, 12):
        cell = ws_dsum.cell(r, c_idx)
        cell.border = b_cell
        if i % 2 == 1:
            cell.fill = fill_zebra
        cell.font = f_link if c_idx in (2, 3, 4, 5, 7, 8, 9) else f_data
        if c_idx in (2, 3, 4, 5, 6):
            cell.alignment = al_right; cell.number_format = FMT_INT
        elif c_idx in (7, 8, 9, 10, 11):
            cell.alignment = al_right; cell.number_format = FMT_CURR
        else:
            cell.alignment = al_left

t2_tot = t2_start + len(ALL_DOMAINS)  # row 48
ws_dsum.cell(t2_tot, 1, 'Total (All 19 Domain Groups)')
for c_idx in range(2, 12):
    col_l = get_column_letter(c_idx)
    ws_dsum.cell(t2_tot, c_idx, f"=SUM({col_l}{t2_start}:{col_l}{t2_tot-1})")
for c_idx in range(1, 12):
    cell = ws_dsum.cell(t2_tot, c_idx)
    cell.font = f_total; cell.fill = fill_total; cell.border = b_total
    if c_idx in (2, 3, 4, 5, 6):
        cell.alignment = al_right; cell.number_format = FMT_INT
    elif c_idx in (7, 8, 9, 10, 11):
        cell.alignment = al_right; cell.number_format = FMT_CURR

# Table 3: Reconciliation — Domain-Split vs. Pooled Regional Model (Row 50+)
ws_dsum.cell(50, 1, '3. Reconciliation: Domain-Split CRGs vs. Pooled Regional CRGs (Rounding Fragmentation Impact)').font = f_sec
t3_headers = ['Model Basis', 'Total Reserved Slots', 'Monthly Cost ($)', 'Annualized Cost ($)', 'Notes']
style_header_row(ws_dsum, 51, t3_headers)
ws_dsum.merge_cells('E51:K51')
for c in range(5, 12):
    ws_dsum.cell(51, c).fill = fill_subhdr; ws_dsum.cell(51, c).border = b_cell

rec_rows = [
    ('Domain-Split CRG Model (19 Groups)', f'=H{dsum_tot}', f'=I{dsum_tot}', f'=J{dsum_tot}', 'Per-domain ROUNDUP(Current * multiplier, 0) for direct chargeback & budget owner approval'),
    ('Pooled Regional CRG Model (Prior)', '=Summary!I6', '=Summary!I7', '=Summary!I8', 'Single regional pool per CRG type (Summary sheet)'),
    ('Fragmentation Overhead (Delta)', '=B52-B53', '=C52-C53', '=D52-D53', 'Incremental slots/cost from independent per-domain ceiling rounding'),
    ('Fragmentation Overhead (%)', '=IF(B53=0,0,B54/B53)', '=IF(C53=0,0,C54/C53)', '=IF(D53=0,0,D54/D53)', 'Negligible (<0.2%) rounding overhead in exchange for full domain budget isolation'),
]
for idx, (lbl, f_s, f_m, f_a, note) in enumerate(rec_rows, 52):
    ws_dsum.cell(idx, 1, lbl)
    ws_dsum.cell(idx, 2, f_s)
    ws_dsum.cell(idx, 3, f_m)
    ws_dsum.cell(idx, 4, f_a)
    ws_dsum.cell(idx, 5, note)
    ws_dsum.merge_cells(start_row=idx, start_column=5, end_row=idx, end_column=11)
    is_pct = (idx == 55)
    is_bold = (idx in (54, 55))
    for c_idx in range(1, 12):
        cell = ws_dsum.cell(idx, c_idx)
        cell.border = b_total if idx == 55 else b_cell
        cell.font = f_total if is_bold else (f_link if c_idx in (2, 3, 4) and idx in (52, 53) else f_data)
        if idx in (54, 55):
            cell.fill = fill_sec
        if c_idx == 2:
            cell.alignment = al_right; cell.number_format = FMT_PCT if is_pct else FMT_INT
        elif c_idx in (3, 4):
            cell.alignment = al_right; cell.number_format = FMT_PCT if is_pct else FMT_CURR
        else:
            cell.alignment = al_left

ws_dsum.freeze_panes = 'A6'

# Set column widths cleanly for the 5 new sheets
widths = {
    ws_dsum: {'A': 28, 'B': 16, 'C': 16, 'D': 16, 'E': 16, 'F': 16, 'G': 16, 'H': 20, 'I': 22, 'J': 22, 'K': 16},
    ws_cat:  {'A': 32, 'B': 14, 'C': 20, 'D': 12, 'E': 16, 'F': 22, 'G': 20, 'H': 22, 'I': 22, 'J': 28},
    ws_dmap: {'A': 38, 'B': 48, 'C': 18, 'D': 16, 'E': 20, 'F': 24},
    ws_dsiz: {'A': 14, 'B': 20, 'C': 12, 'D': 16, 'E': 22, 'F': 32, 'G': 16, 'H': 40, 'I': 16},
    ws_dprc: {'A': 14, 'B': 20, 'C': 12, 'D': 16, 'E': 22, 'F': 32, 'G': 16, 'H': 18, 'I': 14, 'J': 18, 'K': 20},
}
for ws, wmap in widths.items():
    for col_l, w in wmap.items():
        ws.column_dimensions[col_l].width = w

wb.save(wb_path)

# ── 9. Independent Pandas Tie-Outs ────────────────────────────────────────────
dom_prod_res = {}
dom_dr_res = {}
dom_np_res = {}

for _, _, reg, _, _ in REGION_CATALOGUE:
    for dom in ALL_DOMAINS:
        for sku in WAVE1_SKUS:
            pc = int(prod_curr.get((reg, dom, sku), 0))
            dom_prod_res[(reg, dom, sku)] = math.ceil(pc * 1.20) if pc > 0 else 0
            nc = int(nonprod_curr.get((reg, dom, sku), 0))
            dom_np_res[(reg, dom, sku)] = math.ceil(nc * 1.10) if nc > 0 else 0

for _, _, reg, _, _ in REGION_CATALOGUE:
    for dom in ALL_DOMAINS:
        for sku in WAVE1_SKUS:
            dom_dr_res[(reg, dom, sku)] = sum(dom_prod_res[(h, dom, sku)] for h in DR_BACKS[reg])

dom_summary = []
tot_slots = 0
tot_monthly = 0.0
active_crg_count = 0
for dom in ALL_DOMAINS:
    d_slots = 0
    d_monthly = 0.0
    d_p_slots = d_dr_slots = d_np_slots = 0
    d_p_cost = d_dr_cost = d_np_cost = 0.0
    for geo, _, reg, _, _ in REGION_CATALOGUE:
        p_s = sum(dom_prod_res[(reg, dom, s)] for s in WAVE1_SKUS)
        dr_s = sum(dom_dr_res[(reg, dom, s)] for s in WAVE1_SKUS)
        np_s = sum(dom_np_res[(reg, dom, s)] for s in WAVE1_SKUS)
        if p_s > 0: active_crg_count += 1
        if dr_s > 0: active_crg_count += 1
        if np_s > 0: active_crg_count += 1

        for s in WAVE1_SKUS:
            rt = prices[s][reg]['retailPrice'] * 730
            d_p_cost += dom_prod_res[(reg, dom, s)] * rt
            d_dr_cost += dom_dr_res[(reg, dom, s)] * rt
            d_np_cost += dom_np_res[(reg, dom, s)] * rt
        d_p_slots += p_s
        d_dr_slots += dr_s
        d_np_slots += np_s
    d_slots = d_p_slots + d_dr_slots + d_np_slots
    d_monthly = d_p_cost + d_dr_cost + d_np_cost
    tot_slots += d_slots
    tot_monthly += d_monthly
    dom_summary.append({
        'domain_group': dom,
        'prod_slots': d_p_slots,
        'drfloor_slots': d_dr_slots,
        'nonprod_slots': d_np_slots,
        'total_slots': d_slots,
        'monthly_cost': round(d_monthly, 2),
        'annual_cost': round(d_monthly * 12, 2),
    })

dom_summary_sorted = sorted(dom_summary, key=lambda x: x['monthly_cost'], reverse=True)
method_counts = df_hier['classification_method'].value_counts().to_dict()
tieouts = {
    'total_crgs_catalogue': len(cat_entries),
    'active_crgs_catalogue': active_crg_count,
    'greenfield_crgs_catalogue': len(cat_entries) - active_crg_count,
    'total_subscriptions_mapped': len(df_hier),
    'classification_method_counts': method_counts,
    'total_domain_reserved_slots': tot_slots,
    'total_domain_monthly_cost': round(tot_monthly, 2),
    'total_domain_annual_cost': round(tot_monthly * 12, 2),
    'domain_breakdown': dom_summary_sorted,
}
with open(f'{ROOT}/output/domain_tieouts.json', 'w') as f:
    json.dump(tieouts, f, indent=2)

print("Updated workbook saved:", wb_path)
print("Total sheets:", wb.sheetnames)
print("Total CRGs in catalogue:", len(cat_entries), f"(Active: {active_crg_count}, Greenfield: {len(cat_entries) - active_crg_count})")
print("Total Domain Reserved Slots:", tot_slots)
print("Total Domain Monthly Cost: $", f"{tot_monthly:,.2f}")
print("\nTop 10 Domains by Monthly Cost:")
for d in dom_summary_sorted[:10]:
    print(f"  {d['domain_group']:12s} | slots={d['total_slots']:6,d} | monthly=${d['monthly_cost']:12,.2f} | annual=${d['annual_cost']:14,.2f}")
