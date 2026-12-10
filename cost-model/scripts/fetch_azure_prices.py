import os
ROOT = os.environ.get("ACRME_COST_MODEL_DIR", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import urllib.request
import urllib.parse
import json
import time

REGIONS = [
    'eastus2', 'westus3',
    'eastus', 'centralus', 'southcentralus',
    'westeurope', 'northeurope', 'switzerlandnorth',
    'uksouth', 'ukwest',
    'australiaeast', 'australiasoutheast', 'southeastasia', 'eastasia',
    'uaenorth'
]

SKUS = [
    'Standard_D8ads_v5',
    'Standard_D4ads_v5',
    'Standard_E8ads_v5',
    'Standard_E4ads_v5',
    'Standard_D8as_v5',
    'Standard_NC40ads_H100_v5',
]

results = {}

for sku in SKUS:
    # Query once per SKU across all regions with pagination, filter locally to our 15 regions
    flt = f"serviceName eq 'Virtual Machines' and priceType eq 'Consumption' and armSkuName eq '{sku}'"
    url = "https://prices.azure.com/api/retail/prices?api-version=2023-01-01-preview&$filter=" + urllib.parse.quote(flt)
    items = []
    while url:
        req = urllib.request.Request(url, headers={'User-Agent': 'ACRME-Cost-Model/1.0'})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            items.extend(data.get('Items', []))
            url = data.get('NextPageLink')
    
    # Filter to Linux, standard (non-Spot, non-Low Priority, non-Windows), USD, 1 Hour
    sku_prices = {}
    for it in items:
        reg = it.get('armRegionName', '').lower()
        if reg not in REGIONS:
            continue
        pname = it.get('productName', '')
        sname = it.get('skuName', '')
        mname = it.get('meterName', '')
        if not pname.startswith('Virtual Machines '):
            continue
        if 'Windows' in pname or 'Cloud Services' in pname:
            continue
        if 'Spot' in sname or 'Low Priority' in sname or 'Spot' in mname or 'Low Priority' in mname:
            continue
        if it.get('currencyCode') != 'USD':
            continue
        if it.get('unitOfMeasure') != '1 Hour':
            continue
        # Keep the primary pay-as-you-go record (lowest retailPrice if multiple valid records)
        if reg not in sku_prices or it.get('retailPrice', 999999) < sku_prices[reg]['retailPrice']:
            sku_prices[reg] = {
                'retailPrice': it.get('retailPrice'),
                'productName': pname,
                'skuName': sname,
                'meterName': mname,
                'meterId': it.get('meterId'),
                'effectiveStartDate': it.get('effectiveStartDate'),
            }
    results[sku] = sku_prices
    print(f"{sku}: fetched {len(sku_prices)}/{len(REGIONS)} regions")
    missing = [r for r in REGIONS if r not in sku_prices]
    if missing:
        print(f"  Missing regions for {sku}: {missing}")

with open(f'{ROOT}/output/azure_retail_prices.json', 'w') as f:
    json.dump(results, f, indent=2)

print("\nSample prices (eastus2):")
for sku in SKUS:
    p = results[sku].get('eastus2', {}).get('retailPrice')
    print(f"  {sku:28s}: ${p}/hr" if p is not None else f"  {sku:28s}: N/A")
