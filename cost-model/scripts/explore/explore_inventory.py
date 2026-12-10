import os
ROOT = os.environ.get("ACRME_COST_MODEL_DIR", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import re
import json
import pandas as pd
from collections import Counter

def parse_md_table(path):
    rows = []
    headers = None
    with open(path, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line.startswith('|'):
                continue
            parts = [p.strip() for p in line.split('|')[1:-1]]
            if not parts:
                continue
            # skip separator rows like :---- or ----:
            if all(re.match(r'^:?-+:?$', p) for p in parts if p):
                continue
            if headers is None:
                headers = parts
                continue
            # skip repeated header rows
            if parts == headers:
                continue
            if len(parts) == len(headers):
                rows.append(parts)
            else:
                print(f"Skipping malformed row ({len(parts)} vs {len(headers)}): {line[:120]}")
    df = pd.DataFrame(rows, columns=headers)
    for col in ['resource_count', 'vm_count_or_vmss_desired_capacity', 'cval_management_group', 'dr_management_group']:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')
    return df

df_inv = pd.read_csv(f'{ROOT}/data/azure-vm-sku-inventory.csv')
df_sub = pd.read_csv(f'{ROOT}/data/azure-vm-sku-by-subscription.csv')

print("=== azure-vm-sku-inventory.csv ===")
print("Shape:", df_inv.shape)
print("Columns:", list(df_inv.columns))
print("Sum resource_count:", df_inv['resource_count'].sum())
print("Sum vm_count_or_vmss_desired_capacity:", df_inv['vm_count_or_vmss_desired_capacity'].sum())
print("Regions:", sorted(df_inv['region'].unique()))

print("\n=== azure-vm-sku-by-subscription.csv ===")
print("Shape:", df_sub.shape)
print("Columns:", list(df_sub.columns))
print("Sum resource_count:", df_sub['resource_count'].sum())
print("Sum vm_count_or_vmss_desired_capacity:", df_sub['vm_count_or_vmss_desired_capacity'].sum())
print("Unique subscriptions:", df_sub['subscription_id'].nunique())
print("Regions in df_sub:", sorted(df_sub['region'].unique()))

# Parse management group hierarchy file
mg_map = {}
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
            # find top-level MG (indent == 2)
            top_mg = None
            for lvl, name in top_mg_stack:
                if lvl == 2:
                    top_mg = name
                    break
            mg_map[sub_id] = {
                'sub_name': sub_name,
                'top_mg': top_mg or (top_mg_stack[-1][1] if top_mg_stack else 'Unknown'),
                'path': ' / '.join(n for _, n in top_mg_stack)
            }
        else:
            # MG node
            name = re.sub(r'\s+\[.*\]$', '', text)
            while top_mg_stack and top_mg_stack[-1][0] >= indent:
                top_mg_stack.pop()
            top_mg_stack.append((indent, name))

print("\n=== Management Group Hierarchy ===")
print("Total subscriptions in hierarchy:", len(mg_map))
print("Top-level MGs distribution:", Counter(v['top_mg'] for v in mg_map.values()))

# Compare MG ancestry in df_sub vs hierarchy
def extract_top_mg_from_ancestry(anc_str):
    try:
        arr = json.loads(anc_str)
        # second from last (just below Tenant Root Group)
        names = [a.get('displayName', '') for a in arr]
        for target in ['Production', 'Development', 'Non-Production', 'NonProduction']:
            if target in names:
                return target
        return names[-2] if len(names) >= 2 else (names[0] if names else 'Unknown')
    except Exception:
        return 'ParseError'

df_sub['sub_id_lower'] = df_sub['subscription_id'].str.lower()
df_sub['top_mg_ancestry'] = df_sub['management_group_ancestry'].apply(extract_top_mg_from_ancestry)
df_sub['top_mg_hier'] = df_sub['sub_id_lower'].map(lambda x: mg_map.get(x, {}).get('top_mg', 'NOT_IN_HIERARCHY'))

print("\nCross-tab top_mg_ancestry vs top_mg_hier (row count):")
print(pd.crosstab(df_sub['top_mg_ancestry'], df_sub['top_mg_hier']))

# Check subscriptions not in hierarchy or unknown MG
unknown_subs = df_sub[df_sub['top_mg_hier'].isin(['NOT_IN_HIERARCHY', 'Unknown']) | ~df_sub['top_mg_ancestry'].isin(['Production', 'Development', 'Non-Production'])]
print("\nSubscriptions with unknown/unusual MG:")
if len(unknown_subs) > 0:
    print(unknown_subs[['subscription_id', 'subscription_name', 'top_mg_ancestry', 'top_mg_hier', 'region']].drop_duplicates().to_string())
else:
    print("None")

# Check Wave 1 SKUs + GPU SKUs
wave1_skus = ['Standard_D8ads_v5', 'Standard_D4ads_v5', 'Standard_E8ads_v5', 'Standard_E4ads_v5', 'Standard_D8as_v5']
print("\n=== Wave 1 SKUs in df_sub (case-insensitive check) ===")
df_sub['sku_lower'] = df_sub['vm_sku'].str.lower()
w1_lower = [s.lower() for s in wave1_skus]
w1_df = df_sub[df_sub['sku_lower'].isin(w1_lower)]
print("Exact spelling variants of Wave 1 SKUs:", w1_df['vm_sku'].unique())
print("Total Wave 1 VM count (desired capacity):", w1_df['vm_count_or_vmss_desired_capacity'].sum())
print("Total Wave 1 resource_count:", w1_df['resource_count'].sum())

print("\nWave 1 by region & top_mg_ancestry (desired capacity):")
piv = w1_df.pivot_table(index='region', columns='top_mg_ancestry', values='vm_count_or_vmss_desired_capacity', aggfunc='sum', fill_value=0)
piv['Total'] = piv.sum(axis=1)
print(piv.sort_values('Total', ascending=False).to_string())

print("\n=== All regions in df_sub (ALL SKUs, desired capacity) ===")
piv_all = df_sub.pivot_table(index='region', columns='top_mg_ancestry', values='vm_count_or_vmss_desired_capacity', aggfunc='sum', fill_value=0)
piv_all['Total'] = piv_all.sum(axis=1)
print(piv_all.sort_values('Total', ascending=False).to_string())

print("\n=== GPU SKUs in df_sub ===")
gpu_df = df_sub[df_sub['vm_sku'].str.contains('NC|ND|NV|H100|A100|T4', case=False, na=False)]
print(gpu_df.groupby(['region', 'top_mg_ancestry', 'vm_sku'])[['resource_count', 'vm_count_or_vmss_desired_capacity']].sum().to_string())
