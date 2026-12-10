import os
ROOT = os.environ.get("ACRME_COST_MODEL_DIR", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import json

tieouts = json.load(open(f'{ROOT}/output/domain_tieouts.json'))
prev = json.load(open(f'{ROOT}/output/model_tieouts.json'))

with open(f'{ROOT}/output/azure_crg_cost_summary.md', 'r', encoding='utf-8') as f:
    existing = f.read()

# Remove any prior Domain Group Cost Split section if re-running
marker = "## 5. Domain Group Cost Split"
if marker in existing:
    existing = existing[:existing.index(marker)].rstrip()

mc = tieouts['classification_method_counts']
tot_subs = tieouts['total_subscriptions_mapped']
parsed_cnt = mc.get('parsed', 0)
fuzzy_cnt = mc.get('fuzzy', 0)
defaulted_cnt = mc.get('defaulted', 0)
matched_cnt = parsed_cnt + fuzzy_cnt
matched_pct = 100.0 * matched_cnt / tot_subs

dom_tot_slots = tieouts['total_domain_reserved_slots']
dom_tot_mo = tieouts['total_domain_monthly_cost']
dom_tot_ann = tieouts['total_domain_annual_cost']
frag_slots = dom_tot_slots - prev['tot_all_res']
frag_mo = dom_tot_mo - prev['tot_all_cost']
frag_pct = 100.0 * frag_mo / prev['tot_all_cost']

lines = [existing, "", "---", "", "## 5. Domain Group Cost Split (18 Canonical Domains + Platform)\n"]
lines.append(
    f"To enable direct cost attribution and per-domain budget-owner approval of capacity expansions, "
    f"the workbook now includes a domain-split CRG model across **19 groups** (18 canonical domain groups + `platform`) "
    f"using the new naming convention **`crg-{{geo}}-{{region}}-{{type}}-{{domain}}`** (replacing ordinal suffixes `-01`, `-02`). "
    f"The target-state **CRG Catalogue** contains **{tieouts['total_crgs_catalogue']:,} unique CRGs** "
    f"(15 in-scope regions × 3 CRG types × 19 groups): **{tieouts['active_crgs_catalogue']} Active** CRGs carrying current Wave 1 reservations "
    f"and **{tieouts['greenfield_crgs_catalogue']} Greenfield** CRGs (0 slots) held as target-state capacity positions.\n"
)
lines.append("### 5.1 Domain-Level Cost & Capacity Table (Prod + DR-Floor + NonProd, PAYG USD)\n")
lines.append("| Domain Group | Prod Slots | DR-Floor Slots | NonProd Slots | Total Reserved Slots | Monthly Cost (USD) | Annual Cost (USD) | Share |")
lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
for d in tieouts['domain_breakdown']:
    share = 100.0 * d['monthly_cost'] / dom_tot_mo if dom_tot_mo else 0.0
    lines.append(
        f"| `{d['domain_group']}` | {d['prod_slots']:,} | {d['drfloor_slots']:,} | {d['nonprod_slots']:,} | "
        f"**{d['total_slots']:,}** | **${d['monthly_cost']:,.2f}** | ${d['annual_cost']:,.2f} | {share:.1f}% |"
    )
lines.append(
    f"| **Total (All 19 Groups)** | "
    f"**{sum(d['prod_slots'] for d in tieouts['domain_breakdown']):,}** | "
    f"**{sum(d['drfloor_slots'] for d in tieouts['domain_breakdown']):,}** | "
    f"**{sum(d['nonprod_slots'] for d in tieouts['domain_breakdown']):,}** | "
    f"**{dom_tot_slots:,}** | **${dom_tot_mo:,.2f}** | **${dom_tot_ann:,.2f}** | **100.0%** |\n"
)

lines.append("### 5.2 Domain Classification Method, Coverage & Confidence\n")
lines.append(
    f"All **{tot_subs:,} subscriptions** in `azure-management-group-hierarchy.txt` were mapped to one of the 19 groups in the **`Domain Mapping`** sheet "
    f"using a three-stage deterministic classifier on `subscription_name`:\n"
)
lines.append(
    f"1. **Exact Token Parsing (`parsed` — {parsed_cnt:,} subscriptions, {100*parsed_cnt/tot_subs:.1f}%):** "
    f"Tokenized subscription names on non-alphanumeric delimiters and matched directly against the 18 canonical domain identifiers "
    f"(e.g., `sub-plat-compute-planning-*` → `planning`, `sub-by-cld-commerce-*` → `commerce`, `sub-by-cld-catman-*` → `catman`) "
    f"or explicit platform/shared/AKS infrastructure tokens (`plat`, `shared`, `aks`, `control`, `core`, `network`, `edge`, `security`, `cloudops`, etc. → `platform`)."
)
lines.append(
    f"2. **Fuzzy / Alias Matching (`fuzzy` — {fuzzy_cnt:,} subscriptions, {100*fuzzy_cnt/tot_subs:.1f}%):** "
    f"Matched known legacy naming variants to their canonical domain group: `execution-ml` / `eml` → `execml`, "
    f"`platform-analytics` → `panalytics`, `returnsmanagement` → `returns`, and `rplan` → `planning`."
)
lines.append(
    f"3. **Default Fallback (`defaulted` — {defaulted_cnt:,} subscriptions, {100*defaulted_cnt/tot_subs:.1f}%):** "
    f"Subscriptions without a domain or platform keyword (primarily multi-tenant legacy solution bundles such as "
    f"`sub-by-cld-solutions-*`, `sub-jda-cld-solutions-01`, `sub-by-cld-indsol-prod-01`, `sub-jda-cld-lct-*`, and `sub-by-cld-demo-01`) "
    f"defaulted to `platform`.\n"
)
lines.append(
    f"- **Overall Direct Match Coverage:** **{matched_cnt:,} of {tot_subs:,} subscriptions ({matched_pct:.1f}%)** matched via exact or fuzzy parsing; "
    f"only **{defaulted_cnt} ({100*defaulted_cnt/tot_subs:.1f}%)** required fallback to `platform`."
)
lines.append(
    f"- **Important Confidence Caveat on `platform` Share (80.2% of Monthly Cost):** Although 93.1% of all hierarchy subscriptions were explicitly parsed/fuzzy-matched, "
    f"the large legacy multi-solution subscriptions (`sub-by-cld-solutions-*` and `sub-jda-cld-solutions-01`) host **15,801 of the 21,481 active in-scope Wave 1 VMs** "
    f"and default to `platform` because their subscription names do not distinguish individual product domains. As workloads migrate onto per-domain Exosphere Compute subscriptions "
    f"(`sub-plat-compute-{{domain}}-*`), spend will shift out of `platform` into the respective domain CRGs."
)
lines.append(
    f"- **Rounding Fragmentation vs. Pooled Regional Model:** Splitting CRGs across 19 domains adds only **+{frag_slots:,} reserved slots (+{100*frag_slots/prev['tot_all_res']:.2f}%)** "
    f"and **+${frag_mo:,.2f}/month (+{frag_pct:.2f}%)** compared to the pooled regional model (${prev['tot_all_cost']:,.2f}/mo → ${dom_tot_mo:,.2f}/mo) — "
    f"a negligible overhead in exchange for clean per-domain cost attribution and budget-owner governance.\n"
)

with open(f'{ROOT}/output/azure_crg_cost_summary.md', 'w', encoding='utf-8') as f:
    f.write('\n'.join(lines))

print(f"Updated {ROOT}/output/azure_crg_cost_summary.md successfully.")
