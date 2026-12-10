import os
ROOT = os.environ.get("ACRME_COST_MODEL_DIR", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import pandas as pd
import re

df = pd.read_csv(f'{ROOT}/data/azure-vm-sku-by-subscription.csv')

def get_top_mg(anc_str):
    for t in ['Production', 'Development', 'Non-Production']:
        if f'"displayName":"{t}"' in str(anc_str):
            return t
    return 'Unknown'

df['top_mg'] = df['management_group_ancestry'].apply(get_top_mg)
# Normalize Wave 1 SKU casing (e.g. Standard_D8as_V5 -> Standard_D8as_v5)
wave1_map = {
    'standard_d8ads_v5': 'Standard_D8ads_v5',
    'standard_d4ads_v5': 'Standard_D4ads_v5',
    'standard_e8ads_v5': 'Standard_E8ads_v5',
    'standard_e4ads_v5': 'Standard_E4ads_v5',
    'standard_d8as_v5': 'Standard_D8as_v5',
}
df['sku_norm'] = df['vm_sku'].str.lower().map(wave1_map).fillna(df['vm_sku'])
df['is_wave1'] = df['vm_sku'].str.lower().isin(wave1_map.keys())
df['is_gpu'] = df['vm_sku'].str.match(r'^Standard_N[CDV]', case=False, na=False)

print("=== GPU SKUs (proper filter) ===")
gpu = df[df['is_gpu']]
print(gpu.groupby(['region', 'top_mg', 'vm_sku', 'resource_type'])[['resource_count', 'vm_count_or_vmss_desired_capacity']].sum().to_string())
print("Total GPU resource_count:", gpu['resource_count'].sum(), "desired_capacity:", gpu['vm_count_or_vmss_desired_capacity'].sum())

print("\n=== Wave 1 SKUs: Region x MG x SKU (desired_capacity) ===")
w1 = df[df['is_wave1']]
piv = w1.pivot_table(index=['region', 'top_mg'], columns='sku_norm', values='vm_count_or_vmss_desired_capacity', aggfunc='sum', fill_value=0)
piv['Total'] = piv.sum(axis=1)
print(piv.to_string())

print("\n=== Check Production MG resource_environment_tag for Wave 1 ===")
w1_prod = w1[w1['top_mg'] == 'Production']
print(w1_prod.groupby('resource_environment_tag')['vm_count_or_vmss_desired_capacity'].sum().sort_values(ascending=False).head(25).to_string())

print("\n=== Distinct subscriptions per region (Wave 1 vs All SKUs) ===")
for reg, grp in df.groupby('region'):
    w1_g = grp[grp['is_wave1']]
    print(f"{reg:20s} | all_subs={grp['subscription_id'].nunique():3d} | w1_subs={w1_g['subscription_id'].nunique():3d} | w1_prod_subs={w1_g[w1_g['top_mg']=='Production']['subscription_id'].nunique():3d} | w1_nonprod_subs={w1_g[w1_g['top_mg']!='Production']['subscription_id'].nunique():3d}")

print("\n=== Subscription naming patterns (check non-compute subs with Wave 1 VMs) ===")
sub_names = w1[['subscription_id', 'subscription_name', 'top_mg']].drop_duplicates()
non_compute_keywords = ['network', 'edge', 'trafficmanager', 'security', 'control', 'resource', 'repo', 'watchdog', 'backup']
nc = sub_names[sub_names['subscription_name'].str.lower().apply(lambda x: any(k in x for k in non_compute_keywords))]
print(f"Total unique Wave 1 subscriptions: {len(sub_names)}")
print(f"Subscriptions matching non-compute keywords ({len(nc)}):")
if len(nc) > 0:
    nc_counts = w1[w1['subscription_id'].isin(nc['subscription_id'])].groupby(['subscription_name', 'top_mg', 'region'])['vm_count_or_vmss_desired_capacity'].sum()
    print(nc_counts.to_string())
