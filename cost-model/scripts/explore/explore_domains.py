import os
ROOT = os.environ.get("ACRME_COST_MODEL_DIR", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import re
import json
import pandas as pd
from collections import Counter

# 1. Parse all subscriptions from MG hierarchy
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
            top_mg = None
            for lvl, name in top_mg_stack:
                if lvl == 2:
                    top_mg = name
                    break
            path = ' / '.join(n for _, n in top_mg_stack)
            hier_subs.append({
                'subscription_id': sub_id,
                'subscription_name': sub_name,
                'top_mg': top_mg or 'Unknown',
                'mg_path': path,
            })
        else:
            name = re.sub(r'\s+\[.*\]$', '', text)
            while top_mg_stack and top_mg_stack[-1][0] >= indent:
                top_mg_stack.pop()
            top_mg_stack.append((indent, name))

df_hier = pd.DataFrame(hier_subs)
print(f"Total subscriptions in hierarchy: {len(df_hier)}")
print("\nFirst 50 subscription names:")
for i, r in df_hier.head(50).iterrows():
    print(f"  {i+1:2d}. {r['subscription_name']} ({r['top_mg']})")

# 2. Check active Wave 1 subscriptions in azure-vm-sku-by-subscription.csv
df_sub = pd.read_csv(f'{ROOT}/data/azure-vm-sku-by-subscription.csv')
df_sub['sub_id_lower'] = df_sub['subscription_id'].str.lower()
df_sub['region_norm'] = df_sub['region'].str.lower().str.strip()
WAVE1 = {'standard_d8ads_v5', 'standard_d4ads_v5', 'standard_e8ads_v5', 'standard_e4ads_v5', 'standard_d8as_v5'}
w1 = df_sub[df_sub['vm_sku'].str.lower().isin(WAVE1)]

active_w1_subs = w1.groupby(['sub_id_lower', 'subscription_name'], as_index=False)['vm_count_or_vmss_desired_capacity'].sum().sort_values('vm_count_or_vmss_desired_capacity', ascending=False)
print(f"\nActive Wave 1 subscriptions: {len(active_w1_subs)}")
print("\nAll 126 active Wave 1 subscription names (with VM count):")
for i, r in active_w1_subs.iterrows():
    print(f"  {r['vm_count_or_vmss_desired_capacity']:5d} | {r['subscription_name']}")
