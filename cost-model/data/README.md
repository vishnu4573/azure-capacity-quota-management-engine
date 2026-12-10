# Input data (not committed)

Place these Azure inventory exports here before running the cost-model scripts:

| File | Description |
|------|-------------|
| `azure-vm-sku-by-subscription.csv` | VM count by SKU, region and subscription |
| `azure-vm-sku-inventory.csv` | VM SKU inventory (desired / resource counts) |
| `azure-management-group-hierarchy.txt` | Management group → subscription hierarchy |

These files contain internal subscription and estate data, so `.gitignore` excludes everything in
this folder except this README.
