import os
ROOT = os.environ.get("ACRME_COST_MODEL_DIR", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import re
import pandas as pd
from collections import Counter

CANONICAL_DOMAINS = [
    'scpo', 'catman', 'oby', 'wms', 'commerce', 'tms', 'pexos', 'pfnd', 'pdc',
    'ux', 'devx', 'genai', 'execml', 'panalytics', 'wfm', 'planning', 'returns', 'e2efnd'
]

# Fuzzy / alias patterns (token-level or substring patterns on subscription_name)
# Order matters: exact token match first, then fuzzy aliases, then explicit platform keywords, then defaulted -> platform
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
    
    # 1. Exact token match against the 18 canonical domain names
    for dom in CANONICAL_DOMAINS:
        if dom in tokens:
            return dom, 'parsed'
    
    # 2. Fuzzy / alias match against known domain variants
    for dom, patterns in FUZZY_ALIASES.items():
        for pat in patterns:
            if re.search(pat, name_l):
                return dom, 'fuzzy'
    
    # 3. Explicit platform / shared / AKS keyword match
    for kw in PLATFORM_KEYWORDS:
        if kw in tokens:
            return 'platform', 'parsed (platform)'
    
    # 4. Defaulted to platform
    return 'platform', 'defaulted'

# Parse hierarchy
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
                'top_mg': top_mg,
                'domain_group': dom,
                'classification_method': method,
            })
        else:
            name = re.sub(r'\s+\[.*\]$', '', text)
            while top_mg_stack and top_mg_stack[-1][0] >= indent:
                top_mg_stack.pop()
            top_mg_stack.append((indent, name))

df_h = pd.DataFrame(hier_subs)
print("=== All 1,416 Hierarchy Subscriptions ===")
print("By method:")
print(df_h['classification_method'].value_counts().to_string())
print("\nBy domain_group:")
print(df_h['domain_group'].value_counts().to_string())

# Check active Wave 1 in-scope VMs by domain_group
df_sub = pd.read_csv(f'{ROOT}/data/azure-vm-sku-by-subscription.csv')
df_sub['sub_id_lower'] = df_sub['subscription_id'].str.lower()
df_sub['region_norm'] = df_sub['region'].str.lower().str.strip()
WAVE1 = {'standard_d8ads_v5', 'standard_d4ads_v5', 'standard_e8ads_v5', 'standard_e4ads_v5', 'standard_d8as_v5'}
IN_SCOPE = {'eastus2','westus3','eastus','centralus','southcentralus','westeurope','northeurope','switzerlandnorth','uksouth','ukwest','australiaeast','australiasoutheast','southeastasia','eastasia','uaenorth'}
w1 = df_sub[df_sub['vm_sku'].str.lower().isin(WAVE1) & df_sub['region_norm'].isin(IN_SCOPE)].copy()
sub_to_dom = dict(zip(df_h['subscription_id'], df_h['domain_group']))
sub_to_meth = dict(zip(df_h['subscription_id'], df_h['classification_method']))
w1['domain_group'] = w1['sub_id_lower'].map(sub_to_dom)
w1['method'] = w1['sub_id_lower'].map(sub_to_meth)

print("\n=== Active Wave 1 In-Scope VMs by Domain Group ===")
print(w1.groupby('domain_group')['vm_count_or_vmss_desired_capacity'].sum().sort_values(ascending=False).to_string())
print("\n=== Active Wave 1 In-Scope VMs by Method ===")
print(w1.groupby('method')['vm_count_or_vmss_desired_capacity'].sum().to_string())
print("\n=== Active Wave 1 Subscriptions (126) by Method ===")
w1_subs = w1[['sub_id_lower', 'subscription_name', 'domain_group', 'method']].drop_duplicates()
print(w1_subs['method'].value_counts().to_string())
