# Azure Capacity Reservation Group (CRG) — Wave 1 Sizing & Cost Summary

**Date:** December 9, 2026 | **Workbook:** `azure_crg_cost_model.xlsx` | **Pricing Basis:** Official Azure Retail Prices API (Linux Pay-As-You-Go, USD/hr × 730 hrs/mo)

## Executive Summary

Across the 15 in-scope catalogue regions, the current Wave 1 VM estate totals **21,481 VMs** (19,502 in Production MG; 1,979 in Development/Non-Production MGs). Applying the Phase 2 sizing rules (**Prod × 1.20**, **DR-Floor = 1.00× paired Prod**, **NonProd × 1.10**, rounded up per SKU) yields **49,022 total reserved VM slots** at an estimated gross Pay-As-You-Go cost of **$12,930,059.30/month** (**$155,160,711.60/year**) before Reserved Instance (RI) or Savings Plan discounts.

- **Prod CRGs:** 23,416 reserved slots | **$6,213,101.54/month** (48.1% of total)
- **DR-Floor CRGs:** 23,416 reserved slots | **$6,165,281.43/month** (47.7% of total) — **100% Capacity Contract PASS (Delta = 0 across all pairs)**
- **NonProd CRGs:** 2,190 reserved slots | **$551,676.33/month** (4.3% of total)
- **CRG Ordinals Required:** Every active region × CRG type has ≤ 31 Wave 1 consumer subscriptions (well below the 90-consumer ordinal threshold and 100-consumer Azure CRG Sharing Preview ceiling). Only ordinal **`-01`** is required across all active CRGs (24 active CRGs total: 8 `prod`, 8 `drfloor`, 8 `nonprod`).
- **GPU SKUs Excluded (Phase 4):** 48 desired VMs across 181 VMSS/VM resources tracked separately in `GPU Excluded` (not included in Wave 1 CRG sizing).

## 1. Reservations & Monthly Cost by Geography

| Geography | Prod Reserved | DR-Floor Reserved | NonProd Reserved | Total Reserved | Monthly Cost (USD) | Share |
|---|---:|---:|---:|---:|---:|---:|
| US | 14,016 | 14,016 | 1,772 | **29,804** | **$7,387,786.88** | 57.1% |
| US3 | 679 | 679 | 268 | **1,626** | **$480,257.51** | 3.7% |
| Europe | 5,857 | 5,857 | 128 | **11,842** | **$3,301,257.10** | 25.5% |
| UK | 0 | 0 | 0 | **0** | **$0.00** | 0.0% |
| APAC | 2,864 | 2,864 | 22 | **5,750** | **$1,760,757.81** | 13.6% |
| Middle East | 0 | 0 | 0 | **0** | **$0.00** | 0.0% |
| **Total** | **23,416** | **23,416** | **2,190** | **49,022** | **$12,930,059.30** | **100.0%** |

> **Note on Steady-State Economics:** Because DR-Floor CRGs are occupied by Customer Dev/Test workloads in steady state (and Prod CRGs are occupied by running Prod VMs), the **$12.93M/month** figure represents **gross reserved compute exposure** at undiscounted PAYG retail rates — not incremental idle spend. Only unoccupied headroom slots (~20% Prod headroom + ~10% NonProd headroom + any unoccupied DR-floor buffer) generate incremental idle charges, and eligible 1-year/3-year Azure Reserved Instances or Savings Plans can discount both used and unused ODCR capacity.

## 2. Reservations & Monthly Cost by Wave 1 SKU

| Wave 1 SKU | Prod Reserved | DR-Floor Reserved | NonProd Reserved | Total Reserved | Monthly Cost (USD) | Share |
|---|---:|---:|---:|---:|---:|---:|
| `Standard_D8ads_v5` | 5,769 | 5,769 | 932 | 12,470 | $4,097,965.96 | 31.7% |
| `Standard_D4ads_v5` | 6,024 | 6,024 | 690 | 12,738 | $2,096,786.30 | 16.2% |
| `Standard_E8ads_v5` | 3,703 | 3,703 | 183 | 7,589 | $3,071,785.98 | 23.8% |
| `Standard_E4ads_v5` | 5,179 | 5,179 | 295 | 10,653 | $2,167,294.81 | 16.8% |
| `Standard_D8as_v5` | 2,741 | 2,741 | 90 | 5,572 | $1,496,226.25 | 11.6% |
| **Total** | **23,416** | **23,416** | **2,190** | **49,022** | **$12,930,059.30** | **100.0%** |

## 3. Regional Gaps — Zero Wave 1 Inventory in Catalogue Regions

Seven of the 15 in-scope catalogue regions currently have **zero Wave 1 VMs** in the inventory snapshot:

| Geography | Region | ARM Name | All-SKU Current VMs | Impact on CRG Model |
|---|---|---|---:|---|
| US | West US 3 | `westus3` | 0 | 0 Prod/NonProd; holds **14,016 DR-Floor slots** backing East US 2 ($3.58M/mo) |
| US3 | East US | `eastus` | 2 | 2 non-Wave-1 R&D VMs; 0 Wave 1 CRG slots |
| US3 | South Central US | `southcentralus` | 0 | 0 Prod/NonProd; holds **679 DR-Floor slots** backing Central US ($213K/mo) |
| Europe | Switzerland North | `switzerlandnorth` | 57 | 57 non-Wave-1 VMs (E16/E32/E64 v6); 0 Wave 1 & 0 ME DR-Floor until UAE North onboards |
| UK | UK South | `uksouth` | 0 | Greenfield / target region — 0 VMs in current estate; deploy CRGs before first workload lands |
| UK | UK West | `ukwest` | 0 | Greenfield / target region — 0 VMs in current estate; deploy CRGs before first workload lands |
| Middle East | UAE North | `uaenorth` | 0 | Greenfield / target region — 0 VMs in current estate; deploy CRGs before first workload lands |

## 4. Out-of-Catalogue Regions & Data Quality Findings

### 4.1 Out-of-Catalogue Regions Present in Inventory (Excluded from CRG Sizing)

| ARM Region | Subscriptions | Management Groups | All-SKU VMs | Wave 1 VMs | Classification / Action |
|---|---:|---|---:|---:|---|
| `centralindia` | 1 | Production | 74 | 39 | **GAP-09 Anomaly** — Production MG workloads outside catalogue; migrate to in-catalogue region (no CRG planned) |
| `southafricanorth` | 1 | Development | 25 | 0 | Out-of-catalogue R&D/Development footprint (25 non-Wave-1 VMs incl. 1 ND96isr_H100_v5 VMSS); no CRG planned |
| `swedencentral` | 13 | Non-Production, Production | 74 | 0 | Present in Phase 2 architecture doc (EU standard) with 74 non-Wave-1 VMs (E16/E32/E64 v5/v6), but absent from Wave 1 catalogue table |

### 4.2 Management Group Mapping & Data Quality Checks

- **Unknown Management Groups:** **0 found.** All **409 unique active subscriptions** in `azure-vm-sku-by-subscription.csv` matched `azure-management-group-hierarchy.txt` (1,416 total subscriptions across `Production`, `Development`, and `Non-Production`) with **100% agreement** between `management_group_ancestry` and the hierarchy file.
- **Inventory Snapshot Delta:** `azure-vm-sku-by-subscription.csv` totals **42,501** desired VMs (3,175 rows) vs. `azure-vm-sku-inventory.csv` at **42,488** desired VMs (1,610 rows) — a minor 13-VM snapshot timing variance. All sizing uses `azure-vm-sku-by-subscription.csv` for subscription/MG traceability.
- **SKU Casing Anomaly:** 1 row in `eastus2` (`Production` MG) used uppercase `Standard_D8as_V5` (1 resource, 0 desired capacity); normalized to `Standard_D8as_v5`.
- **Production MG Mixed Environment Tags:** Per platform governance, 100% of customer workloads (Customer Prod, Dev, Test, CVAL, Shared) reside in the Production MG. Sizing Prod CRGs on total Production MG Wave 1 volume (19,502 in-scope VMs) provides a conservative upper-bound reservation envelope until placement records cleanly separate Prod pins from Dev/Test failover pins (GAP-02).
- **US3 3rd-Region DR Pairing (Central US):** Because `centralus` has 564 Production MG Wave 1 VMs (679 reserved slots) while `eastus` and `southcentralus` have 0 Wave 1 VMs, `southcentralus` DR-Floor CRG is sized to back both `eastus` (0) and `centralus` (679) so that no active Prod workload is left unprotected in DR.
- **Platform/Control Subscriptions:** 11 subscriptions containing keywords `control`, `edge`, or `security` run 244 Wave 1 VMs (predominantly AKS platform control planes in `centralus` and `westeurope`). These are retained in sizing since they consume real Wave 1 compute.
- **GPU Eligibility (GAP-06):** Of 48 desired GPU VMs (181 VMSS/VM resources) excluded for Phase 4, **44 desired VMs** are `Standard_NC40ads_H100_v5`, which Microsoft's June 2026 ODCR overview lists as **unsupported for standard ODCR**. Phase 4 GPU capacity planning must validate SKU eligibility or alternate reservation mechanisms.


---

## 5. Domain Group Cost Split (18 Canonical Domains + Platform)

To enable direct cost attribution and per-domain budget-owner approval of capacity expansions, the workbook now includes a domain-split CRG model across **19 groups** (18 canonical domain groups + `platform`) using the new naming convention **`crg-{geo}-{region}-{type}-{domain}`** (replacing ordinal suffixes `-01`, `-02`). The target-state **CRG Catalogue** contains **855 unique CRGs** (15 in-scope regions × 3 CRG types × 19 groups): **70 Active** CRGs carrying current Wave 1 reservations and **785 Greenfield** CRGs (0 slots) held as target-state capacity positions.

### 5.1 Domain-Level Cost & Capacity Table (Prod + DR-Floor + NonProd, PAYG USD)

| Domain Group | Prod Slots | DR-Floor Slots | NonProd Slots | Total Reserved Slots | Monthly Cost (USD) | Annual Cost (USD) | Share |
|---|---:|---:|---:|---:|---:|---:|---:|
| `platform` | 18,814 | 18,814 | 1,206 | **38,834** | **$10,374,257.03** | $124,491,084.36 | 80.2% |
| `commerce` | 2,770 | 2,770 | 0 | **5,540** | **$1,487,258.20** | $17,847,098.40 | 11.5% |
| `catman` | 1,016 | 1,016 | 182 | **2,214** | **$474,441.60** | $5,693,299.20 | 3.7% |
| `execml` | 821 | 821 | 28 | **1,670** | **$404,730.98** | $4,856,771.76 | 3.1% |
| `tms` | 0 | 0 | 230 | **230** | **$62,739.12** | $752,869.44 | 0.5% |
| `scpo` | 0 | 0 | 240 | **240** | **$53,570.32** | $642,843.84 | 0.4% |
| `wfm` | 0 | 0 | 169 | **169** | **$36,993.48** | $443,921.76 | 0.3% |
| `wms` | 0 | 0 | 81 | **81** | **$20,383.06** | $244,596.72 | 0.2% |
| `pfnd` | 6 | 6 | 18 | **30** | **$10,328.04** | $123,936.48 | 0.1% |
| `pexos` | 3 | 3 | 11 | **17** | **$5,844.38** | $70,132.56 | 0.0% |
| `planning` | 0 | 0 | 16 | **16** | **$5,442.88** | $65,314.56 | 0.0% |
| `panalytics` | 0 | 0 | 7 | **7** | **$2,223.58** | $26,682.96 | 0.0% |
| `pdc` | 0 | 0 | 8 | **8** | **$1,870.99** | $22,451.88 | 0.0% |
| `genai` | 0 | 0 | 3 | **3** | **$1,020.54** | $12,246.48 | 0.0% |
| `returns` | 0 | 0 | 3 | **3** | **$1,020.54** | $12,246.48 | 0.0% |
| `e2efnd` | 0 | 0 | 3 | **3** | **$1,020.54** | $12,246.48 | 0.0% |
| `oby` | 0 | 0 | 0 | **0** | **$0.00** | $0.00 | 0.0% |
| `ux` | 0 | 0 | 0 | **0** | **$0.00** | $0.00 | 0.0% |
| `devx` | 0 | 0 | 0 | **0** | **$0.00** | $0.00 | 0.0% |
| **Total (All 19 Groups)** | **23,430** | **23,430** | **2,205** | **49,065** | **$12,943,145.28** | **$155,317,743.36** | **100.0%** |

### 5.2 Domain Classification Method, Coverage & Confidence

All **1,416 subscriptions** in `azure-management-group-hierarchy.txt` were mapped to one of the 19 groups in the **`Domain Mapping`** sheet using a three-stage deterministic classifier on `subscription_name`:

1. **Exact Token Parsing (`parsed` — 1,281 subscriptions, 90.5%):** Tokenized subscription names on non-alphanumeric delimiters and matched directly against the 18 canonical domain identifiers (e.g., `sub-plat-compute-planning-*` → `planning`, `sub-by-cld-commerce-*` → `commerce`, `sub-by-cld-catman-*` → `catman`) or explicit platform/shared/AKS infrastructure tokens (`plat`, `shared`, `aks`, `control`, `core`, `network`, `edge`, `security`, `cloudops`, etc. → `platform`).
2. **Fuzzy / Alias Matching (`fuzzy` — 37 subscriptions, 2.6%):** Matched known legacy naming variants to their canonical domain group: `execution-ml` / `eml` → `execml`, `platform-analytics` → `panalytics`, `returnsmanagement` → `returns`, and `rplan` → `planning`.
3. **Default Fallback (`defaulted` — 98 subscriptions, 6.9%):** Subscriptions without a domain or platform keyword (primarily multi-tenant legacy solution bundles such as `sub-by-cld-solutions-*`, `sub-jda-cld-solutions-01`, `sub-by-cld-indsol-prod-01`, `sub-jda-cld-lct-*`, and `sub-by-cld-demo-01`) defaulted to `platform`.

- **Overall Direct Match Coverage:** **1,318 of 1,416 subscriptions (93.1%)** matched via exact or fuzzy parsing; only **98 (6.9%)** required fallback to `platform`.
- **Important Confidence Caveat on `platform` Share (80.2% of Monthly Cost):** Although 93.1% of all hierarchy subscriptions were explicitly parsed/fuzzy-matched, the large legacy multi-solution subscriptions (`sub-by-cld-solutions-*` and `sub-jda-cld-solutions-01`) host **15,801 of the 21,481 active in-scope Wave 1 VMs** and default to `platform` because their subscription names do not distinguish individual product domains. As workloads migrate onto per-domain Exosphere Compute subscriptions (`sub-plat-compute-{domain}-*`), spend will shift out of `platform` into the respective domain CRGs.
- **Rounding Fragmentation vs. Pooled Regional Model:** Splitting CRGs across 19 domains adds only **+43 reserved slots (+0.09%)** and **+$13,085.98/month (+0.10%)** compared to the pooled regional model ($12,930,059.30/mo → $12,943,145.28/mo) — a negligible overhead in exchange for clean per-domain cost attribution and budget-owner governance.
