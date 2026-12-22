# Azure Capacity Reservation Architecture — Phase 2: Target-State Design

| Field | Value |
|---|---|
| Document type | Architecture Design |
| Status | Draft v0.5 |
| Date | 2026-12-22 |
| Scope | Target-state Azure Capacity Reservation Group (CRG) design across all geographies and environments, with domain-group-level CRG split for cost attribution and approval governance |
| Predecessor | Phase 1 — Azure Capacity Reservation Research & Current Estate Analysis |
| Primary consumers | Platform Engineering, Cloud Ops, FinOps, Domain/Workload Teams |
| Change (v0.2) | CRGs split by domain group: one CRG per domain per region per type, replacing the shared-pool ordinal model. Enables direct cost attribution per domain and per-domain expansion approval governance. |
| Change (v0.3) | Shared-sub model integration: Prod sub pre-registration on drfloor CRGs (§8.5); revised consumer-count model (doubled estimate); placement matrix worked example (§6.4); CVAL drill isolation as operational constraint; cluster/node-pool tag model (§8.6); five new gaps (GAP-16–GAP-20). |
| Change (v0.4) | GAP-17 design integration (CPO pre-registration design v0.3): `shared` added as an alternative `{crg-type}` token for the DR-floor CRG (§5.2, §5.3, §8.6); §8.1 RBAC corrected per Microsoft Learn (cluster UAMI `Contributor` on the CRG resource group, AKS API caller `capacityReservationGroups/write`, consumer-side `share/action`); §8.2 standard node pools only for shared CRGs (no NAP) and consumer-mapped logical zones; §8.5 references the GAP-17 design (Kubernetes CRD primary interface, REST secondary); §9.1 `preRegistration:` configuration block added; GAP-17 status updated. |
| Change (v0.5) | Region catalogue verification: Microsoft region display names and ARM location names are documented as deployment values; internal `shortcode` aliases remain naming-only identifiers. Replaced the invalid/unavailable “Saudi Arabia Central” entry with “Saudi Arabia East” (`saudiarabiaeast`, internal shortcode `sae`) and flagged it as preview/restricted. |

---

## 1. Executive Summary

This document defines the **target-state design** for how Azure Capacity Reservation Groups
(CRGs) are structured, owned, named, sized, deployed per geography, and charged back across the
platform.

The design has three priorities, in order:

1. **Production availability.** Prod workloads must always have reserved compute. When
   capacity is unavailable or a reservation cannot be sized correctly, the risk is logged but
   deployment is not blocked — best-effort is the fallback, not a gate.
2. **Disaster-recovery readiness.** Each geography holds a DR-floor reservation in every
   failover pin so that the Dev/Test-to-Prod capacity swap can land on pre-held slots rather
   than compete with the broader regional surge.
3. **Cost predictability and domain accountability.** Each domain group has its own named CRG
   per region per type. This makes reserved-capacity cost directly attributable to the domain
   without tag-based queries or pro-rata show-back calculations. Capacity expansions require an
   explicit change to that domain's CRG reservation — creating a natural approval gate for growth.

The design is **configuration-driven and fluid**. Region catalogue changes, new geographies,
revised DR sizing targets, and SKU migrations are expressed as config deltas, not as
architectural rewrites. No assumption in this document is hard-coded against a specific set of
regions; the region catalogue is authoritative and this document consumes it.

---

## 2. Document Purpose and Scope

### 2.1 What This Document Covers

- CRG architecture: ownership, types, naming, zone strategy, and per-geography distribution.
- DR capacity pattern: the steady-state/DR-swap model and the capacity contract.
- Sizing model: formulas for Prod, DR-floor, and NonProd CRGs.
- Consumer association model: RBAC, AKS node-pool association, and domain-group CRG assignment.
- Domain-group cost split and the expansion approval workflow (Section 10).
- Configuration model: illustrative YAML schema.
- Chargeback model: cost responsibility, tag taxonomy, and export approach.
- Rollout phases: a four-phase delivery plan.
- Known gaps and open items.

### 2.2 What This Document Does Not Cover

- Quota management (covered by the Configuration-Driven Quota & Capacity Management Engine
  requirements). CRGs and quota are complementary — quota sets the ceiling, a CRG holds the
  machine — and they are managed by separate but integrated systems.
- Azure Reserved Instance (RI) coverage. RIs discount the cost of reserved slots but do not
  hold capacity. The two constructs are combined where Azure allows it; this document concerns
  capacity, not billing discounts.
- Network, storage, or PaaS capacity. This version covers VM (AKS node pool) capacity only.
- Internal workload onboarding procedures or Stratosphere project provisioning flows.

### 2.3 Relationship to Phase 1

Phase 1 established the current estate (SKU inventory, subscription topology, existing quota
group model) and the Azure CRG product capabilities (CRG Sharing Preview, 100-consumer limit,
zone pinning, RI stacking). Phase 2 builds the target design on that foundation. Where Phase 1
findings are referenced, the fact is stated explicitly rather than a document cross-reference,
so this document stands alone.

---

## 3. Design Principles

The following principles govern all CRG design decisions in this document. Where a specific
rule conflicts with a principle, the principle wins unless an explicit exception is listed.

| # | Principle | Statement |
|---|-----------|-----------|
| P1 | **Configuration-driven** | The region catalogue, environment assignments, sizing targets, SKU families, and DR buffer are expressed in versioned configuration. Architectural changes are config deltas. |
| P2 | **All environments in every region** | Every in-scope region runs all environments simultaneously: Customer Prod, Customer Dev, Customer Test, CVAL, R&D. No region is reserved for one environment class. CRGs are per-type, not per-region-environment pair. |
| P3 | **Prod and NonProd always separate** (ENV-003) | Production-class CRGs (Prod pin capacity and DR-floor capacity) and NonProd-class CRGs (R&D and platform testing) are always distinct CRG resources in separate subscriptions. |
| P4 | **DR as a capacity swap, not a cold allocation** | The DR-floor CRG in the failover pin is occupied by Dev/Test in steady state. On disaster declaration, Dev/Test is drained, the reservation stays, and Prod lands on the same pre-held slots. |
| P5 | **Best-effort fallback, not a gate** | Absence of a capacity reservation is a risk, not a deployment block. No deployment pipeline is hard-blocked on CRG availability. Gaps are surfaced as alerts and tracked to remediation. |
| P6 | **Production takes priority** | When CRG capacity must be rationed, Production-class CRGs are sized and funded first. CVAL has no customer SLA or SLO and can be sacrificed when needed. |
| P7 | **Central platform ownership** | The central Platform Engineering team owns and manages all CRGs. Domain teams receive Reader access to associate their AKS node pools; they do not create or delete CRGs. |
| P8 | **One CRG per domain per region per type** | Each of the 19 domain groups (18 workload domains + 1 platform group) has its own dedicated CRG in every region for every CRG type it uses. This ensures direct cost attribution and isolates expansion decisions to the owning domain. CRG Sharing (Preview, 100-consumer limit) is used within each domain CRG; the per-domain scope keeps consumer counts well below the limit. |
| P9 | **DR sizing is configurable bootstrap capacity** | DR-floor CRG size is derived from the target Prod capacity at the time of configuration. It is not expressed as a fixed percentage of Prod. As Prod grows, the DR-floor config is updated explicitly. |
| P10 | **Domain expansion requires explicit approval** | A domain team may not grow its CRG reservation unilaterally. Expansion (increasing `reservedCount`) requires a capacity change request reviewed by Platform Engineering, with FinOps sign-off for cost impact. This is enforced by the CRG being owned by Platform Engineering, not the domain. |

---

## 4. Region and Environment Model

### 4.1 Target Region Catalogue

The table below reflects the current authoritative region catalogue. Because the platform uses a
configuration-driven region model (REG-001), this table is generated from config and updated
when the catalogue changes. Region examples here are illustrative; the config file is the source
of truth (REG-002).

**Standard regions** are eligible for all placement types. **Restricted regions** are in-scope
but subject to capacity constraints; they are treated as high-priority for CRG deployment
precisely because on-demand capacity is least reliable there.

| Geography | Model | Region | ARM location (deployment value) | Internal shortcode | Classification |
|-----------|-------|--------|--------------------------------|-------------------|---------------|
| US | 3-region | West US 3 | `westus3` | `wus3` | Standard |
| US | 3-region | Central US | `centralus` | `cus` | Standard |
| US | 3-region | Canada Central | `canadacentral` | `cac` | Standard |
| US | 3-region | East US 2 | `eastus2` | `eus2` | Restricted (exception) |
| Europe | 2-region | Switzerland North | `switzerlandnorth` | `swn` | Standard |
| Europe | 2-region | Sweden Central | `swedencentral` | `svc` | Standard |
| Europe | 2-region | North Europe | `northeurope` | `neun` | Restricted |
| Europe | 2-region | West Europe | `westeurope` | `weu` | Restricted |
| Australia | 2-region | Australia East | `australiaeast` | `aue` | Standard |
| Australia | 2-region | Australia Southeast | `australiasoutheast` | `ause` | Standard |
| APAC | 2-region | Southeast Asia | `southeastasia` | `sea` | Standard |
| APAC | 2-region | East Asia | `eastasia` | `ea` | Standard |
| APAC | 2-region | Japan East | `japaneast` | `jpe` | Standard (pending) |
| Middle East | Cross-geo DR | Saudi Arabia East | `saudiarabiaeast` | `sae` | Restricted (preview) |
| Middle East | Cross-geo DR | UAE North | `uaenorth` | `uaen` | Standard |

The internal shortcodes are repository/naming aliases only; Azure ARM and CLI commands must use
the `ARM location` column. [Microsoft Learn's Azure region list](https://learn.microsoft.com/en-us/azure/reliability/regions-list)
provides display names and programmatic/ARM location names, and `az account list-locations`
must be used to confirm that a location is available to the subscription. Region availability
and service/SKU availability are separate checks.

> **Note — expanding to 3+ regions per geography is a design goal** (Stages 4–5 of the
> instance-group growth path). The CRG naming convention and configuration schema are designed
> to absorb additional regions without structural changes.

### 4.2 Environment Distribution

**Every in-scope region runs all environments simultaneously.** This is the fundamental rule
(Principle P2) and must be reflected in every CRG diagram, table, and configuration example.

The platform serves:

| Environment class | Platform label | Management Group | Customer SLA/SLO |
|-------------------|---------------|-----------------|------------------|
| Customer Production | `prod` | Production | Yes — highest priority |
| Customer Dev | `dev` (or `val` / `prev`) | Production | Customer-defined |
| Customer Test | `test` (or `stage`) | Production | Customer-defined |
| CVAL / Validation | `cval` (or `val`) | Production | No — can be sacrificed |
| R&D / Interop | `rnd-*` | Development / Non-Production | No |

All five environment classes co-exist in every region. CRG type (Prod, DR-floor, NonProd)
does not map to a single environment class — it maps to the **function** the capacity serves:

| CRG type | Steady-state occupant | Purpose |
|----------|-----------------------|---------|
| `prod` | Customer Prod AKS node pools + Shared platform services | Holds Prod capacity in the customer's chosen Prod pin |
| `drfloor` | Customer Dev/Test AKS node pools (steady state) → Prod on DR | Holds the DR swap capacity in the failover pin |
| `nonprod` | R&D and platform testing workloads | Platform Engineering's own capacity; no customer SLA |

### 4.3 Management Group to CRG Mapping

The platform has three top-level management groups. Their relationship to CRG types is as
follows.

| Management Group | Workloads | Subscription type | CRG type |
|-----------------|-----------|------------------|----------|
| **Production** | 100% of customer workloads: Customer Prod, Customer Dev, Customer Test, CVAL; also Shared and AKS-tagged multi-tenant platform services | Production Compute | `prod` and `drfloor` |
| **Development** | Platform R&D workloads | Development Compute | `nonprod` |
| **Non-Production** | Minor R&D testing workloads | NonProd Compute | `nonprod` |

> **Why Customer Dev/Test is in the Production MG:** The platform places all customer workloads
> — including customer-owned Dev and Test environments — in the Production MG. These workloads
> run in the failover pin and occupy the DR-floor reservation in steady state. This is by design:
> the same subscription that holds the DR-floor CRG also hosts the customer Dev/Test node pools
> that use it.

> **Shared & AKS tag:** Instances tagged with these labels represent resources shared across
> customers for multi-tenant platform services (Foundation cell components, shared AKS
> infrastructure). They consume capacity from `prod`-type CRGs alongside customer workloads and
> are sized into the Prod CRG calculation.

---

## 5. Capacity Reservation Group Architecture

### 5.1 Ownership and Governance Model

The **central Platform Engineering team** is the owner of all CRGs across all geographies.
This centralisation ensures consistent sizing, naming, zone pinning, and DR-floor invariants
are maintained regardless of which domain team deploys workloads.

| Role | Party | Azure RBAC |
|------|-------|-----------|
| CRG owner (create/delete/resize) | Platform Engineering | `Owner` on Platform Capacity Subscription |
| CRG association (node pool binds to CRG) | Domain / AKS operator | `Contributor` on node pool resource; CRG RBAC via Sharing |
| CRG reader (cost visibility) | Domain FinOps | `Reader` on CRG resource group |
| CRG audit | Cloud Ops | `Reader` + Log Analytics |

Under CRG Sharing (Preview), a CRG in one resource group can accept associations from AKS node
pools in up to 100 different subscriptions/resource groups. The domain team's AKS cluster
references the CRG's ARM resource ID via the node pool's `capacityReservationGroupID` field.
Platform Engineering manages which CRG ID each domain is directed to associate with; domain
teams do not choose independently.

### 5.2 CRG Types

Three CRG types capture all capacity scenarios. Each type is a distinct Azure
`Microsoft.Compute/capacityReservationGroups` resource.

#### Type 1 — Prod CRG (`prod`)

**Purpose:** Holds reserved VM capacity in the customer's chosen Prod pin region.

**Steady-state consumers:** Customer Prod AKS node pools and Shared/AKS-tagged platform
services in that region.

**Subscription scope:** Production Compute subscriptions, anchored in the Production MG.

**Key rule:** A Prod CRG is **always present** in every region where any customer has a Prod
pin. It is the highest-priority CRG to deploy and size correctly.

#### Type 2 — DR-floor / Shared CRG (`drfloor` or `shared`)

**Type token:** Two approved `{crg-type}` tokens identify this type: `drfloor` (original) and `shared` (preferred for new deployments). They describe the same CRG type with identical purpose, consumers, sizing and rules; the token is a deployment-time choice set by `preRegistration.sharedPoolCrgType` (§9.1). `shared` is neutral: the CRG is a shared capacity pool occupied by CVAL/Dev/Test in steady state and by Prod during DR, owned by neither consumer. All tooling, tags, ARG queries and Azure Policy rules must accept both tokens. In this document "drfloor CRG" refers to this type whichever token is configured.

**Purpose:** Holds reserved VM capacity in the customer's assigned failover pin region. In
steady state this capacity is occupied by customer Dev/Test node pools. On disaster
declaration it becomes the landing zone for Prod.

**Steady-state consumers:** Customer Dev/Test AKS node pools (they occupy the reserved slots so
they remain warm and cheap, while keeping the capacity ring-fenced).

**DR consumers:** Customer Prod AKS node pools (after Dev/Test is drained from the reservation
on disaster declaration).

**Subscription scope:** Production Compute subscriptions (DR clusters live in domain Production
Compute subscriptions). The same subscription that holds the DR-floor CRG hosts the customer
Dev/Test node pools that occupy it.

**Key rule:** DR-floor CRG capacity in the failover pin must be **at least equal to** the Prod
CRG capacity in the home pin, per SKU and per availability zone. This is the capacity contract
(Section 6.3).

**Middle East exception:** Saudi Arabia East and UAE North currently have no active DR runs
and lack a third in-geography region. DR-floor capacity for Middle East is provisioned in a
designated Europe region (see Section 5.4). This exception is config-driven and does not change
the type name or sizing formula.

#### Type 3 — NonProd CRG (`nonprod`)

**Purpose:** Holds reserved VM capacity for platform R&D and testing workloads (Development MG
and Non-Production MG).

**Steady-state consumers:** R&D clusters, interop environments, and minor testing workloads.

**Subscription scope:** Development Compute and NonProd Compute subscriptions.

**Key rule:** NonProd CRGs are always separate from `prod` and `drfloor`/`shared` CRGs (ENV-003). CVAL
has no customer SLA or SLO and NonProd capacity can be sacrificed to serve Production DR when
policy allows. NonProd CRGs do not participate in the DR capacity contract.

### 5.3 Naming Convention

```
crg-{geo}-{region-shortcode}-{crg-type}-{domain}
```

| Segment | Values | Notes |
|---------|--------|-------|
| `{geo}` | `us`, `eu`, `au`, `apac`, `me` | Geography identifier |
| `{region-shortcode}` | Per catalogue (e.g., `wus3`, `cus`, `swn`) | Internal naming alias from Section 4.1; never pass this value to Azure as the ARM location |
| `{crg-type}` | `prod`, `drfloor` or `shared`, `nonprod` | CRG functional type. `drfloor` and `shared` are alternative tokens for the same DR-floor type (§5.2); `shared` is preferred for new deployments |
| `{domain}` | 18 workload domain identifiers + `platform` | One CRG per domain per region per type (see domain list below) |

**Domain group identifiers (19 total):**

| Identifier | Workload area | CRG owner for cost attribution |
|-----------|---------------|-------------------------------|
| `scpo` | Supply chain planning & optimisation | SCPO domain budget |
| `catman` | Category management | Catman domain budget |
| `oby` | Order-by-you / order management | OBY domain budget |
| `wms` | Warehouse management | WMS domain budget |
| `commerce` | Commerce & storefront | Commerce domain budget |
| `tms` | Transport management | TMS domain budget |
| `pexos` | Platform execution & orchestration | PExOS domain budget |
| `pfnd` | Platform foundation | PFnd domain budget |
| `pdc` | Platform data & connectivity | PDC domain budget |
| `ux` | User experience platform | UX domain budget |
| `devx` | Developer experience | DevX domain budget |
| `genai` | Generative AI platform | GenAI domain budget |
| `execml` | Execution ML | ExecML domain budget |
| `panalytics` | Platform analytics | PAnalytics domain budget |
| `wfm` | Workforce management | WFM domain budget |
| `planning` | Planning & forecasting | Planning domain budget |
| `returns` | Returns management | Returns domain budget |
| `e2efnd` | End-to-end foundation | E2EFnd domain budget |
| `platform` | Shared/AKS multi-tenant platform services + unclassified legacy subscriptions | Platform Engineering shared budget |

**Examples:**

| CRG Name | Geography | Region | Type | Domain |
|----------|-----------|--------|------|--------|
| `crg-us-wus3-prod-commerce` | US | West US 3 | Prod | Commerce |
| `crg-us-wus3-prod-wms` | US | West US 3 | Prod | WMS |
| `crg-us-wus3-prod-platform` | US | West US 3 | Prod | Shared/AKS platform |
| `crg-us-cus-drfloor-commerce` | US | Central US | DR-floor | Commerce failover |
| `crg-eu-swn-prod-genai` | Europe | Switzerland North | Prod | GenAI |
| `crg-eu-swn-drfloor-genai` | Europe | Switzerland North | DR-floor | GenAI failover |
| `crg-us-cus-shared-wms` | US | Central US | DR-floor (`shared` token) | WMS failover |
| `crg-us-wus3-nonprod-devx` | US | West US 3 | NonProd | DevX R&D |
| `crg-me-sae-prod-execml` | Middle East | Saudi Arabia East | Prod | ExecML |

**GPU extension (Phase 4):** GPU SKUs use a type suffix `prodgpu` / `nonprodgpu` to keep them in
a separate CRG series (Azure requires a separate CRG per SKU family for GPU SKUs):
```
crg-{geo}-{region-shortcode}-prodgpu-{domain}
```
Example: `crg-us-wus3-prodgpu-genai`

**Token selection rule:** Within one region, all DR-floor CRGs use the same token, and an overflow CRG (`-02`) uses the same token as its `-01` CRG. Switching an existing CRG from `drfloor` to `shared` requires a new CRG (Azure resource names are immutable); existing `drfloor` CRGs stay valid and are not renamed in place.

**Resource group naming:**
```
rg-capacity-{geo}-{region-shortcode}
```
All CRGs for one region in one geography live in the same resource group, regardless of domain.
Example: `rg-capacity-us-wus3` contains all 57 CRGs for West US 3 (19 domains × 3 types).

Resource groups are owned by Platform Engineering and scoped to a Platform Capacity subscription
that is separate from workload subscriptions.

### 5.4 Per-Geography CRG Distribution

> Each "Prod CRG", "DR-floor CRG" or "NonProd CRG" cell below denotes the set of domain CRGs
> of that type in the region (one per domain group with capacity there), per Section 5.3.

#### US Geography (3-Region Model)

US uses a 3-region model (West US 3 / Central US / Canada Central standard; East US 2
restricted). The 3-region model enables fan-out failover: customers sharing a Prod pin can be
assigned different failover pins, so a single region loss does not dump all affected customers
onto one target.

Each region hosts Prod for some customer groups and serves as the failover pin (DR-floor) for
other customer groups. All three regions hold all environments simultaneously.

| Region | Prod CRG (home for) | DR-floor CRG (failover for) | NonProd CRG |
|--------|--------------------|----------------------------|-------------|
| West US 3 | Customer groups with Prod pin here | Customer groups with failover pin here | R&D workloads |
| Central US | Customer groups with Prod pin here | Customer groups with failover pin here | R&D workloads |
| Canada Central | Customer groups with Prod pin here | Customer groups with failover pin here | R&D workloads |
| East US 2 (restricted) | High-priority Prod overflow | — (restricted capacity; avoid as DR target) | — |

> East US 2 is a restricted region with the highest current Prod instance count in the estate
> (~8,500 instances observed). It is a priority target for Prod CRG deployment to protect
> existing workloads, but should not be assigned as a primary DR failover target because
> restricted regions have the least reliable on-demand capacity precisely when it is most needed.

#### Europe Geography (2-Region Model)

Europe uses a 2-region model (Switzerland North / Sweden Central standard; North Europe and West
Europe restricted). With two regions, fan-out is not possible — every customer's failover target
is the other region. The capacity contract must therefore ensure the survivor region can absorb
all Prod from the failed region.

| Region | Prod CRG | DR-floor CRG | NonProd CRG | Additional |
|--------|----------|-------------|-------------|-----------|
| Switzerland North | For customers with Prod pin here | For customers with Prod pin in Sweden Central | R&D workloads | ME cross-geo DR capacity (see Middle East below) |
| Sweden Central | For customers with Prod pin here | For customers with Prod pin in Switzerland North | R&D workloads | ME cross-geo DR capacity (configurable) |

> **Middle East DR in Europe:** Middle East customers (Saudi Arabia East, UAE North) have no
> third in-geography region for DR. Their DR-floor CRG is deployed in a designated Europe
> standard region (configurable; default Switzerland North or Sweden Central). This DR-floor CRG
> is distinct from the standard EU DR-floor CRGs and is tagged with `geography: me` to
> distinguish it. It follows the same sizing contract.

#### Australia Geography (2-Region Model)

Same 2-region pattern as Europe. Australia East is the primary region by instance count.

| Region | Prod CRG | DR-floor CRG | NonProd CRG |
|--------|----------|-------------|-------------|
| Australia East | For customers with Prod pin here | For customers with Prod pin in Australia SE | R&D workloads |
| Australia Southeast | For customers with Prod pin here | For customers with Prod pin in Australia East | R&D workloads |

#### APAC Geography (2-Region Model)

| Region | Prod CRG | DR-floor CRG | NonProd CRG |
|--------|----------|-------------|-------------|
| Southeast Asia | For customers with Prod pin here | For customers with Prod pin in East Asia | R&D workloads |
| East Asia | For customers with Prod pin here | For customers with Prod pin in SE Asia | R&D workloads |
| Japan East (pending) | Extend when added to catalogue | Extend when added | Extend when added |

#### Middle East Geography (Cross-Geo DR)

Middle East differs from other geographies in one respect: DR-floor capacity is provisioned
outside the geography (in Europe) rather than in a second in-geography region. Both Saudi Arabia
East and UAE North run all environments including CVAL. There is no DR-floor CRG within the
Middle East geography itself.

| Region | Prod CRG | DR-floor CRG | NonProd CRG |
|--------|----------|-------------|-------------|
| Saudi Arabia East | For customers with Prod pin here | **In Europe** (designated region) | R&D workloads |
| UAE North | For customers with Prod pin here | **In Europe** (designated region) | R&D workloads |

CVAL runs alongside Prod in Saudi Arabia East and UAE North. There is no CVAL-sacrifice
arrangement for ME because the DR target is Europe, not a sibling ME region.

### 5.5 Zone Strategy

Azure CRGs support zone pinning. All Prod and DR-floor CRGs **must** pin to availability zones
so that the DR capacity contract is met not only in aggregate but per zone.

```
per-zone contract:
  drfloor_reserved_zone[n] >= prod_reserved_zone[n]   for each zone n ∈ {1, 2, 3}
```

Configuration specifies the zone distribution for each CRG:

```yaml
zones:
  - zone: "1"
    reservedCount: N
  - zone: "2"
    reservedCount: N
  - zone: "3"
    reservedCount: N
```

For regions that do not support 3 AZs, only the available zones are configured. Zone pinning
is not required for NonProd CRGs (no DR contract applies).

---

## 6. DR Capacity Pattern

### 6.1 Steady-State Architecture

In steady state, every customer runs Prod in their chosen Prod pin and has Dev/Test running in
their platform-assigned failover pin. The key property is that Dev/Test **occupies** the
DR-floor reservation — it does not run next to it on ad-hoc on-demand capacity.

```
Steady State:

  Prod pin (home region)              Failover pin (assigned region)
  ┌──────────────────────────┐        ┌──────────────────────────────┐
  │ Prod CRG                 │        │  DR-floor CRG                 │
  │ (crg-*-prod-{domain})    │        │  (crg-*-drfloor-{domain})     │
  │  ┌────────────────────┐  │        │  ┌───────────────────────────┐│
  │  │ Prod AKS node pool │  │        │  │ Customer Dev/Test node pool││
  │  │ (using CRG slots)  │  │        │  │ (occupying CRG slots)     ││
  │  └────────────────────┘  │        │  └───────────────────────────┘│
  │                          │        │                               │
  │  Live data PRIMARY        │───────▶│  Live data REPLICA (warm)     │
  └──────────────────────────┘        └──────────────────────────────┘
```

The Dev/Test node pools run on the reserved slots. This arrangement:
- Keeps the capacity ring-fenced so Azure cannot allocate it to other tenants.
- Keeps the Dev/Test workloads productive (not idle).
- Avoids paying for unused reservations in steady state (zero-cost idle slots).

### 6.2 DR Swap Mechanics

On disaster declaration for a customer, the sequence is:

1. **Stop new traffic** to the failed Prod pin (edge and APIM).
2. **Promote data replica** in the failover pin to primary.
3. **Drain Dev/Test node pools** from the DR-floor CRG in the failover pin. Node pools are
   removed from the reservation; the reservation itself **stays** and continues holding the SKU.
4. **Associate Prod node pools** to the same DR-floor CRG. Prod AKS nodes come up on capacity
   Azure already holds — no request for new regional quota during the incident.
5. **Route traffic** to the failover pin.
6. Non-production stays down in the failover pin until failback.

```
DR Declared:

  Prod pin                              Failover pin
  ┌──────────────┐                      ┌────────────────────────────────┐
  │ LOST / DRAINING │                   │  DR-floor CRG (intact)         │
  │ Prod CRG still │                   │  ┌──────────────────────────┐  │
  │ holds slots     │                  │  │ Dev/Test drained           │  │
  └──────────────┘                     │  │ ↓                          │  │
                                       │  │ Prod AKS node pools land   │  │
                                       │  │ on the same reserved slots  │  │
                                       │  └──────────────────────────┘  │
                                       │                                │
                                       │  Promoted data PRIMARY          │
                                       └────────────────────────────────┘
```

**Failback:** The original Prod pin kept its Prod CRG intact throughout the incident. On
failback, Prod returns to its original reserved slots without competing for on-demand capacity.
Once Prod has left the failover pin, the DR-floor CRG is free; Dev/Test returns to those same
reserved slots.

### 6.3 The Capacity Contract

The capacity contract is enforced per domain group, per SKU family and per availability zone:

```
Contract (per domain, per SKU, per zone):
  drfloor_CRG_reserved[failover_pin, domain, sku, zone]
      >= prod_CRG_reserved[home_pin, domain, sku, zone]
```

Because CRGs are split by domain group, the contract is evaluated **per domain**: each domain's
DR-floor CRG in the failover pin must mirror that same domain's Prod CRG in the home pin. One
domain's surplus DR-floor capacity does not offset another domain's shortfall, which keeps the
DR cost and the DR obligation with the same cost centre.

This contract must hold at all times, not only at initial provisioning. As Prod grows, the
DR-floor config is updated to match. The Quota & Capacity Engine (QCE) Phase 4 integration
(Section 11) tracks this contract continuously and raises alerts on violations.

For a customer growing Prod without a corresponding DR-floor update: the gap is flagged as a
capacity contract violation. Prod growth is not blocked, but the gap is tracked and triaged.

### 6.4 Shared Subscription Model and CRG Consumer Roles

The platform uses a **shared subscription model**: one Compute subscription per domain × environment spans multiple Azure regions, with the customer's primary AKS cluster in the Prod pin region and a DR standby AKS cluster in the failover pin region — both in the same subscription. CVAL subscriptions follow the same pattern.

**Figure: Shared Sub — Primary and DR in One Subscription**

```
  CVAL sub                              Prod sub
  ┌────────────────────────────────┐    ┌────────────────────────────────┐
  │ EUS2         │ CUS             │    │ EUS2         │ CUS             │
  │ IG1 primary  │ IG2 primary     │    │ IG1 primary  │ IG2 primary     │
  │ AKS+RG       │ AKS+RG          │    │ AKS+RG       │ AKS+RG          │
  │ IG2 DR (sec) │ IG1 DR (sec)    │    │ IG2 DR (sec) │ IG1 DR (sec)    │
  └────────────────────────────────┘    └────────────────────────────────┘
              │                                    ▲
              │   At DR: Prod consumes CVAL capacity│
              └────────────────────────────────────┘
```

**Key properties of the shared sub model:**

| Property | Detail |
|----------|--------|
| **Separate AKS + RG per IG** | DR copy of each instance group is a distinct AKS cluster and Resource Group in the paired region, within the same subscription |
| **Tag-driven identity** | Tags on clusters and node pools identify whether a resource is a primary or DR copy; these tags drive QCE capacity-need calculation (see §8.6) |
| **No second VNet** | The existing VNet in each region is reused; no IP address waste from duplicate VNet provisioning |
| **CVAL is the capacity source** | In steady state, CVAL clusters occupy the `drfloor` CRG slots. On a declared disaster, the Prod sub's DR clusters land on those same pre-held slots. CVAL DR drills share capacity only between CVAL subs |

**Worked customer placement example:**

The table below shows a 3-region worked example with 7 customers to illustrate the relationship between Prod placement, CVAL placement, and DR standby. Each customer is active-passive on exactly one pin pair.

| Region | Prod customers (active primary) | CVAL hosted | DR standby hosted (source region) |
|--------|---------------------------------|-------------|-----------------------------------|
| **R1** | Cust1, Cust3, Cust5 | Cust2, Cust7 | Cust2 DR (source R2), Cust7 DR (source R3) |
| **R2** | Cust2, Cust4 | Cust1, Cust5, Cust6 | Cust1 DR (source R1), Cust5 DR (source R1), Cust6 DR (source R3) |
| **R3** | Cust6, Cust7 | Cust3, Cust4 | Cust3 DR (source R1), Cust4 DR (source R2) |

For this example, the `drfloor` CRG in each region must hold capacity for:

- **R1 drfloor:** steady-state CVAL for Cust2 + Cust7; DR-event Prod for Cust2 (from R2) + Cust7 (from R3)
- **R2 drfloor:** steady-state CVAL for Cust1 + Cust5 + Cust6; DR-event Prod for Cust1 (R1) + Cust5 (R1) + Cust6 (R3)
- **R3 drfloor:** steady-state CVAL for Cust3 + Cust4; DR-event Prod for Cust3 (R1) + Cust4 (R2)

This means both CVAL subs and Prod subs must be **pre-registered** as consumers of each region's `drfloor` CRG (see §8.5).

### 6.5 Azure Constructs and Their Roles

Two Azure constructs interact here. They are **not interchangeable**:

| Construct | What it does | Role in DR |
|-----------|-------------|-----------|
| **Azure Reserved Instances (RI)** | Billing commitment — pre-pays for a SKU for 1 or 3 years and discounts matching usage. Does **not** hold the machine. | Cost reduction on the reserved slots. Apply where available, do not substitute for a CRG. |
| **Azure Capacity Reservation (CRG)** | Holds the actual VM SKU in the region and zone, whether a node is running or not. Azure guarantees the allocation. | The mechanism that makes the DR swap real. Without it, draining Dev/Test frees our nodes but does not stop Azure from allocating that SKU to another tenant during the surge. |

Combine both: cover the reserved SKUs with RIs for cost discount; use the CRG to hold the
machine.

---

## 7. CRG Sizing Model

### 7.1 Prod CRG Sizing

Each domain's Prod CRG in the home pin must cover that domain's Prod AKS node pools in that
region (the `platform` domain's Prod CRG covers Shared/AKS platform services), with a
configurable headroom buffer. All formulas in this section are evaluated per domain group.

```
Prod CRG reserved count (per SKU, per zone):
  = sum(prod_node_pools_in_region, sku, zone)
    + sum(shared_platform_node_pools_in_region, sku, zone)
    + headroom_buffer(sku, zone)

headroom_buffer = max(
    ceil(prod_node_count * headroom_pct),    # e.g., 20% default
    headroom_floor_nodes                      # e.g., minimum 2 nodes
)
```

Configuration parameters (all configurable per geography, per SKU family):

| Parameter | Default | Notes |
|-----------|---------|-------|
| `headroom_pct` | 20% | Growth headroom. P0 segments may use 35% (from QCE policy model). |
| `headroom_floor_nodes` | 2 | Minimum absolute headroom regardless of percentage. |
| `auto_resize_trigger_pct` | 85% | Alert when utilisation exceeds this fraction of reserved count. |

> **Blue/Green release-time sizing:** During a Blue/Green release validation window, both the active (Blue) and the incoming (Green) cluster slots may be live simultaneously, potentially doubling the domain's active node-pool count in the region. The `headroom_pct` buffer does not explicitly cover this scenario. Where Blue/Green double-slot periods are expected, a configurable `bluegreen_surge_pct` override (default: same as `headroom_pct`) can be set per domain to pre-provision additional reserved slots for the release window (see §9.1). Platform Engineering defines the per-domain default; domains requiring larger release-window capacity must request it via the expansion approval workflow (§10.4).

### 7.2 DR-floor CRG Sizing

The DR-floor CRG must satisfy the capacity contract:

```
DR-floor CRG reserved count (per domain D, per SKU, per zone):
  >= Prod CRG reserved count (domain D, per SKU, per zone) for all customer
     groups whose failover pin is this region

  = sum(
      prod_CRG_reserved[home_pin=P, domain=D, sku, zone]
      for all customer groups G where failover_pin(G) = this_region
    )
    + drfloor_buffer(D, sku, zone)   # optional, configurable per domain
```

**DR sizing is configurable bootstrap capacity.** There is no fixed percentage. The formula
above sets the floor equal to the aggregate Prod capacity that would land in this region on a
disaster event. A `drfloor_buffer` can be configured above that floor to absorb Prod growth in
the interim between sizing reviews.

For 2-region geographies: the DR-floor CRG in region 2 must absorb **all** Prod capacity from
region 1 in a single event (no fan-out possible).

For 3-region geographies: the DR-floor CRG in each failover region absorbs only the customer
groups assigned to it (fan-out placement distributes the load across failover pins).

### 7.3 NonProd CRG Sizing

NonProd CRGs cover R&D and platform testing workloads in the Development MG and
Non-Production MG.

```
NonProd CRG reserved count (per SKU, per zone):
  = sum(nonprod_node_pools_in_region, sku, zone)
    + nonprod_buffer(sku, zone)
```

| Parameter | Default | Notes |
|-----------|---------|-------|
| `nonprod_headroom_pct` | 10% | Lower than Prod; CVAL can be sacrificed. |
| `harvest_on_idle` | Yes | Unused NonProd reserved slots are harvested if idle > configurable threshold. |

### 7.4 SKU Strategy (Wave 1)

Based on the current estate analysis, the following SKUs form Wave 1 of CRG deployment:

| SKU | Family | Workload class | Priority |
|-----|--------|---------------|----------|
| `Standard_D8ads_v5` | DADSv5 | General compute | P1 (highest) |
| `Standard_D4ads_v5` | DADSv5 | General compute (smaller nodes) | P1 |
| `Standard_E8ads_v5` | EADSv5 | Memory-optimised | P2 |
| `Standard_E4ads_v5` | EADSv5 | Memory-optimised (smaller) | P2 |
| `Standard_D8as_v5` | DASv5 | General compute (alternative) | P3 |

> **GPU (NC40ads_H100_v5):** GPU SKUs are deferred to Wave 4 (Phase 4 of QCE rollout). CRG
> Sharing for GPU SKUs requires separate reservation groups from CPU SKUs; the naming convention
> accommodates this with a `prodgpu` CRG type (e.g., `crg-us-wus3-prodgpu-execml`).

**SKU substitution:** When a preferred SKU is unavailable in a region, the QCE supply manager
uses a configured substitution map (e.g., `DADSv5 → DADSv6 → DADSv7`). CRGs are created for
the substitute SKU and the config records the substitution reason.

### 7.5 Sizing Review Cadence

| Event | Action |
|-------|--------|
| Quarterly | Review all CRG sizes against current utilisation; resize where needed. |
| Prod growth > auto_resize_trigger_pct | Alert + expedited resize review. |
| New customer onboarding | Pre-flight check; resize DR-floor if contract would be violated. |
| New region added to catalogue | Deploy full CRG set (prod + drfloor + nonprod) before first workload lands. |
| Disaster declared | Record actual reserved-slot usage; use as input to next sizing review. |

---

## 8. Consumer Association Model

### 8.1 RBAC and Identity

AKS node pool association to a CRG is performed via the `capacityReservationGroupID` property
on the AKS `agentPool` resource. The association is managed by Platform Engineering through the
Cluster Provisioning Operator (CPO) in GitOps.

Domain teams do **not** select the CRG. The CPO reads the domain's capacity class (SKU, zone,
CRG type) from the deployment-group Git repository and resolves the correct CRG ID from the
central capacity catalogue.

**Required permissions (corrected in v0.4 per Microsoft Learn; `Reader` on the CRG is not
sufficient for AKS):**

| Principal | Required permission (shared / cross-subscription CRG) | Source |
|-----------|-------------------------------------------------------|--------|
| AKS cluster **user-assigned** managed identity (UAMI) | `Contributor` on the **resource group containing the CRG** (`rg-capacity-{geo}-{region-shortcode}`). A system-assigned identity is **not supported**. | MS Learn — AKS *Use capacity reservation groups* |
| **Caller** of the AKS API (the CPO service principal / workload identity) | `Microsoft.Compute/capacityReservationGroups/write` on the CRG. The granular `…/deploy/action` is **not sufficient for AKS**; a missing permission fails with `LinkedAuthorizationFailed`. | MS Learn — AKS *Use capacity reservation groups* |
| Consumer subscription grant to the provider-side CRG owner | `Microsoft.Compute/capacityReservationGroups/share/action`, granted **in the consumer subscription** | MS Learn — *Share a capacity reservation group* |

The CPO implements these grants with least-privilege custom roles (`CRG-Sharing-Manager`,
`CRG-AKS-Caller`, `CRG-Share-Grantor`; see the GAP-17 design §6.3). The UAMI role may be narrowed
from `Contributor` to a custom `CRG-AKS-Associate` role only after validation (GAP-17 design OQ-02).
Role-assignment propagation for AKS managed identities can take up to 60 minutes; the CPO waits
for propagation before verifying a registration.

### 8.2 AKS Node Pool Association

Each AKS node pool that requires reserved capacity specifies:
1. The CRG ID (resolved by the CPO from the capacity catalogue).
2. The availability zone (must match the CRG's zone reservation).
3. The VM SKU (must match a reservation in the CRG).

A node pool that does not match the CRG's SKU or zone configuration will fail to associate at
deploy time. The CPO validates this alignment before submitting the AKS API call.

Node pools that are intentionally **not** on reservation (burst, spot, experimental) leave
`capacityReservationGroupID` empty. These run on best-effort on-demand capacity.

**Shared / cross-subscription CRG rules (v0.4):**
- **Standard node pools only.** AKS node auto-provisioning (NAP) does not support shared or
  cross-subscription CRGs. Any node pool that associates with a CRG owned by the Platform Capacity
  subscription — in particular every DR node pool on a `drfloor`/`shared` CRG — must be a standard
  AKS node pool. The CPO rejects NAP-managed pools for CRG association (GAP-17 design VR-10).
- **Consumer-mapped logical zone.** Logical availability-zone numbers are mapped per subscription.
  The zone specified on a consumer node pool must be the consumer subscription's logical zone that
  maps to the same physical zone as the provider-side reservation. The CPO resolves this mapping
  (via the subscription `availabilityZoneMappings`) at pre-registration time and stores it on the
  registration, so DR node pools use the mapped zone, not the provider's zone number.
- **Missing reservation never blocks Prod.** If association is not possible (no registration,
  zone or SKU mismatch), the Prod node pool is created without a CRG on best-effort capacity and
  the risk is alerted; deployment is not blocked.

### 8.3 Domain Group Assignment Model

Each of the 19 domain groups has its own dedicated CRG per region per type. Node pools belonging
to a domain associate **only** with that domain's CRG — there is no shared pool.

```
Domain group → CRG assignment (deterministic, stored in central capacity catalogue):

  wms     → crg-{geo}-{region}-{type}-wms
  commerce → crg-{geo}-{region}-{type}-commerce
  genai   → crg-{geo}-{region}-{type}-genai
  …  (one entry per domain; 19 entries per region per CRG type)
  platform → crg-{geo}-{region}-{type}-platform
```

**100-consumer limit (Azure CRG Sharing Preview):** With the domain-split model, each CRG
serves only the subscriptions that belong to that domain. Even the largest domains (e.g.,
`commerce`, `catman`) have at most 10–20 Compute subscriptions across all environments in a
single region. The 100-consumer limit is not a binding constraint under this model. No ordinal
CRGs are required at current scale; a domain-specific ordinal extension
(`crg-{geo}-{region}-{type}-{domain}-02`) remains the overflow mechanism if a domain's
subscriber count exceeds 90, but is not expected in Wave 1 or Wave 2.

**Cost and approval isolation:** Because each CRG maps 1:1 to a domain group, every reservation
change is per-domain. Resizing `crg-us-wus3-prod-commerce` affects only the Commerce budget and
requires a capacity change request from the Commerce domain team, reviewed by Platform Engineering.
No other domain is affected.

**Revised consumer-count estimate (CVAL + Prod subs, per §8.5):**

Each `drfloor` CRG requires two consumer populations: CVAL subs (steady-state occupants) and Prod subs (pre-registered for DR swap). The effective consumer count per domain per drfloor CRG is therefore approximately double the CVAL-only estimate.

| Domain | CVAL subs (steady-state) | Prod subs pre-registered | Estimated drfloor consumers | Largest region |
|--------|--------------------------|--------------------------|-----------------------------|----------------|
| `platform` | ~16 | ~15 | ~31 | eastus2 |
| `commerce` | ~4 | ~4 | ~8 | eastus2 |
| `catman` | ~3 | ~2 | ~5 | eastus2 |
| `execml` | ~2 | ~2 | ~4 | eastus2 |
| All other domains | ≤ 2 | ≤ 1 | ≤ 3 | — |

> **Note:** The CVAL-only estimate was used in earlier revisions. The revised figures include Prod sub pre-registration (§8.5). Current peak is ~31 for the `platform` domain in eastus2 — still below the 90-consumer overflow threshold, but the `platform` domain should be monitored as legacy subscriptions are re-attributed (GAP-13) since re-classification will shift consumers between domains.

The 100-consumer Azure CRG Sharing limit is not expected to be reached in Wave 1 or Wave 2 under the domain-split model, but the revised count should be used for threshold monitoring.

### 8.4 CRG Sharing for Cross-Subscription Domains

Each domain has dedicated Compute subscriptions per environment × region (e.g.,
`sub-plat-compute-wms-prod-wus3-01`). The domain's CRG in West US 3 (`crg-us-wus3-prod-wms`)
accepts associations only from subscriptions belonging to the WMS domain group.

CRG Sharing Preview enables this cross-subscription model while keeping cost and capacity
isolated. The CRG lives in a Platform Capacity subscription. Each domain subscription's node
pool references the domain's CRG ARM ID as resolved by the CPO from the central capacity
catalogue. The CPO enforces that node pools only associate with their own domain's CRG —
cross-domain association is not permitted.

**Platform domain group:** Subscriptions tagged `Shared` or `AKS` (multi-tenant platform
services) and legacy subscriptions that could not be mapped to a named workload domain
(currently 6.9% of subscriptions, classified `defaulted` pending migration) are assigned to
the `platform` domain group. The `platform` CRG therefore carries the largest current
reservation. As legacy subscriptions are re-provisioned under per-domain Compute subscription
conventions, their workloads and their slice of the reservation migrate to the appropriate
domain CRG (see GAP-13).

### 8.5 Prod Subscription Pre-Registration on DR-floor CRGs

**Requirement (critical):** With CRG Sharing Preview, consumer association is not dynamically granted at DR time. For a DR swap to succeed, the **Prod subscription** from the failing region must be a **pre-registered consumer** of the `drfloor` CRG in the failover region before the disaster event. If the Prod sub is not pre-registered, the AKS node-pool association will fail during the incident.

The CPO must therefore, in steady state, register **two consumer populations** for every `drfloor` CRG:

| Consumer type | Subscription | Association status in steady state | Association status at DR |
|--------------|-------------|-----------------------------------|--------------------------|
| **CVAL subs** | Domain's CVAL/Dev/Test subs in the failover region | Active — CVAL clusters are running and occupying reserved slots | Drained — CVAL clusters removed from the reservation, slots freed for Prod |
| **Prod subs (pre-registered)** | Domain's Prod subs whose Prod pin is the paired home region | Pre-registered — no active node pools on this CRG, but the subscription is a declared consumer | Activated — Prod DR clusters associate and consume the freed slots |

**CPO responsibility:** When a new Prod subscription is created for a domain in a home region, the CPO must simultaneously:

1. Associate the subscription's clusters with the **home region's `prod` CRG**.
2. Register the subscription as a consumer of the **failover region's `drfloor` CRG** (even though no node pools will associate until a DR event).

**Consumer count implication:** See §8.3 (revised consumer count table). Both CVAL and Prod sub populations count towards the 100-consumer Azure CRG Sharing limit.

**Implementation (GAP-17 design):** Step 2 is specified in *GAP-17 Engineering Design — CPO
Pre-Registration of Prod Subscriptions on DR-floor CRGs* (Draft v0.3). Summary of the normative
points:

- **Interaction model.** Kubernetes CRDs are the **primary** interface: each registration is a
  `CRGPreRegistration` custom resource (`capacity.acrme.io/v1alpha1`, namespace `acrme-system`) for
  one `(prodSubscriptionId, sharedPoolCrgId)` pair, reconciled by `crgpreregistration-controller`
  in the `cpo` deployment. A thin **REST API** (`POST/GET/DELETE /api/v1/prereg`) is the
  **secondary** interface; it creates or deletes CRs only and holds no state. The Kubernetes API
  server is the source of truth.
- **Pre-registration is complete only when all hold and are verified:** the Prod sub is in the CRG
  `sharingProfile`; `share/action` is granted in the Prod sub; the cluster UAMI has the §8.1 role on
  the CRG resource group; the CPO AKS caller has `capacityReservationGroups/write` on the CRG; the
  logical-zone mapping is resolved; quota for the DR SKUs is checked.
- **Lifecycle.** `status.phase` follows the registration state machine (PENDING → RBAC_GRANTED →
  SHARED → PROPAGATION_WAIT → VERIFYING → ACTIVE_STANDBY ↔ IN_USE, with BLOCKED, RETRY_BACKOFF,
  FAILED, ACTIVE_STANDBY_DEGRADED and deregistration states). `sharingProfile` writes are
  read-modify-write with ETag concurrency under a per-CRG Kubernetes `Lease`; humans may not write
  `sharingProfile` on these CRGs (Azure Policy deny except the CPO identity and break-glass).
- **Validation.** A `ValidatingAdmissionWebhook` (`crgpreregistration.capacity.acrme.io`) enforces
  VR-01–VR-05 on create/update (including the `crg-type` ∈ {`drfloor`, `shared`} check and ENV-003);
  the controller re-validates the full rule set at each reconcile.
- **Onboarding gate G1 is non-blocking.** A Prod cluster may go `Ready` once its registration is
  `ACTIVE_STANDBY`; if registration is `BLOCKED`/`FAILED` after the timeout, the cluster is not
  blocked — the risk is raised and tracked.

**CRG lookup for DR node pools:** The CPO resolves the target CRG from the **node pool's Azure region**, not from the subscription name. A subscription named for region X may contain clusters in region Y (the DR standby). The CPO reads the cluster's region attribute from the AKS resource and maps it to the CRG in that region. The subscription name is not used for CRG routing (see GAP-16).

### 8.6 Cluster and Node-Pool Tag Model

The image-driven capacity sizing model ("tags identify DR resources and drive capacity-need calculation") requires that every AKS cluster and node pool carries tags that allow the QCE to distinguish primary from DR resources. The following tags are applied by the CPO at cluster and node-pool creation and are enforced via Azure Policy.

| Tag key | Applied to | Example values | Purpose |
|---------|-----------|----------------|---------|
| `resource-role` | AKS cluster, node pool | `prod-primary`, `cval-primary`, `dr-standby` | Identifies whether this resource is a live primary or a DR standby |
| `instance-group` | AKS cluster, node pool | `wms-0`, `wms-1` | The Stratosphere instance group this resource belongs to |
| `source-region` | DR standby clusters only | `eastus2` | The home region whose Prod pin this standby serves |
| `domain-group` | AKS cluster, node pool | `wms`, `commerce`, `platform` | Domain group for cost and CRG routing |
| `crg-type-target` | Node pool | `prod`, `drfloor` or `shared`, `nonprod` | The CRG type this node pool should associate with (`drfloor`/`shared` per the configured token, §5.2) |

**QCE sizing integration:** QCE uses `resource-role = cval-primary` to enumerate steady-state drfloor consumers and `resource-role = dr-standby` with `source-region` to calculate the required drfloor reservation size for each failover region. This supplements the capacity contract formula in §6.3 and §7.2 with live resource discovery.

---

## 9. Configuration Model

### 9.1 Illustrative Configuration Schema

The capacity reservation configuration is a versioned YAML document stored in the platform Git
repository. It is the single source of intent for all CRG creation, sizing, and assignment.
Field names are illustrative and will be finalised in engineering design.

```yaml
# azure-crg-config.yaml
# Capacity Reservation Group target-state configuration
# This file drives CRG creation, sizing, and domain assignment.
# Region catalogue is imported from the authoritative region config.

apiVersion: capacity-reservation/v1
metadata:
  description: "Azure CRG target-state configuration"
  managedBy: platform-engineering

# ── Global defaults ────────────────────────────────────────────────
defaults:
  headroom_pct: 20
  headroom_floor_nodes: 2
  drfloor_buffer_pct: 5          # additional buffer above capacity contract minimum
  nonprod_headroom_pct: 10
  auto_resize_trigger_pct: 85
  bluegreen_surge_pct: 20       # additional headroom during Blue/Green release windows (configurable per domain)
  cvalDrillIsolation:
    enabled: true               # CPO blocks Prod node-pool associations during declared CVAL drill windows
    enforceBy: cpo-runbook      # operational gate only; not enforced by Azure CRG API
  crgSharing:
    enabled: true
    maxConsumersPerCRG: 100
    ordinalThreshold: 90         # overflow only: create crg-...-{domain}-02 at 90 consumers

# ── CPO pre-registration of Prod subs on DR-floor CRGs (GAP-17; §8.5) ──
# Full semantics: GAP-17 Engineering Design §10. May also be delivered as the cluster-scoped
# CRGPreRegistrationOperatorConfig custom resource (capacity.acrme.io/v1alpha1, name: default);
# if both exist, the custom resource takes precedence.
preRegistration:
  enabled: true
  sharedPoolCrgType: shared                 # shared | drfloor (§5.2); recommended: shared
  featureFlag: crg-sharing-preview          # GAP-01
  reconcileIntervalMinutes: 60
  propagationWaitMinutes: 60                # AKS managed-identity role propagation up to 60 min
  onboardingGateTimeoutMinutes: 120         # G1; never blocks Prod cluster readiness
  missingPreRegGraceMinutes: 180
  retries: { baseBackoffSeconds: 15, maxBackoffSeconds: 900, maxRetries: 8, maxEtagConflicts: 5 }
  lock: { lockTtlSeconds: 120, renewSeconds: 30 }   # per-CRG Kubernetes Lease
  batching: { maxConsumersPerBatch: 20 }
  consumers: { consumerWarnThreshold: 90, hardConsumerLimit: 100 }
  rollbackMode: retain-safe                 # retain-safe | full
  allowEmptySharingProfile: false
  orphanAutoRemove: false
  uamiRole: Contributor                     # Contributor | CRG-AKS-Associate (after validation)
  syntheticProbe: { enabled: false, intervalDays: 30 }
  freezeOnAcrmeStates: [ INCIDENT_HOLD ]
  verifyOnlyOnAcrmeStates: [ DR_EVENT_ACTIVE, FAILBACK_PENDING ]
  audit: { workspace: law-platform-capacity, table: CpoPreRegAudit_CL, auditRetentionDays: 400, immutableExport: true }

# ── SKU strategy (Wave 1) ──────────────────────────────────────────
skuWaves:
  wave1:
    skus:
      - Standard_D8ads_v5
      - Standard_D4ads_v5
      - Standard_E8ads_v5
      - Standard_E4ads_v5
      - Standard_D8as_v5
  wave4:                         # GPU — deferred
    skus:
      - Standard_NC40ads_H100_v5
    crgType: "prodgpu"           # separate per-domain CRG series for GPU

skuSubstitutions:
  Standard_D8ads_v5: [Standard_D8ads_v6, Standard_D8ads_v7]
  Standard_E8ads_v5: [Standard_E8ads_v6, Standard_E8ads_v7]

# ── Geographies and regions ────────────────────────────────────────
# Region catalogue is loaded from the authoritative region config file.
# The 'crgTypes' block declares which CRG types to deploy in each region.
# 'zones' lists the AZs to split the reservation across.

geographies:
  - id: us
    model: 3-region
    regions:
      - shortcode: wus3
        name: West US 3
        armLocation: westus3
        classification: standard
        crgTypes: [prod, drfloor, nonprod]
        zones: ["1", "2", "3"]
      - shortcode: cus
        name: Central US
        armLocation: centralus
        classification: standard
        crgTypes: [prod, drfloor, nonprod]
        zones: ["1", "2", "3"]
      - shortcode: cac
        name: Canada Central
        armLocation: canadacentral
        classification: standard
        crgTypes: [prod, drfloor, nonprod]
        zones: ["1", "2", "3"]
      - shortcode: eus2
        name: East US 2
        armLocation: eastus2
        classification: restricted
        crgTypes: [prod]           # DR-floor not recommended in restricted regions
        zones: ["1", "2", "3"]

  - id: eu
    model: 2-region
    regions:
      - shortcode: swn
        name: Switzerland North
        armLocation: switzerlandnorth
        classification: standard
        crgTypes: [prod, drfloor, nonprod]
        zones: ["1", "2", "3"]
        extraDrfloorFor: [me]      # also hosts ME cross-geo DR-floor CRGs
      - shortcode: svc
        name: Sweden Central
        armLocation: swedencentral
        classification: standard
        crgTypes: [prod, drfloor, nonprod]
        zones: ["1", "2", "3"]
        extraDrfloorFor: []        # configurable; set to [me] to shift ME DR here

  - id: au
    model: 2-region
    regions:
      - shortcode: aue
        name: Australia East
        armLocation: australiaeast
        classification: standard
        crgTypes: [prod, drfloor, nonprod]
        zones: ["1", "2", "3"]
      - shortcode: ause
        name: Australia Southeast
        armLocation: australiasoutheast
        classification: standard
        crgTypes: [prod, drfloor, nonprod]
        zones: ["1", "2"]          # 2 AZs only

  - id: apac
    model: 2-region
    regions:
      - shortcode: sea
        name: Southeast Asia
        armLocation: southeastasia
        classification: standard
        crgTypes: [prod, drfloor, nonprod]
        zones: ["1", "2", "3"]
      - shortcode: ea
        name: East Asia
        armLocation: eastasia
        classification: standard
        crgTypes: [prod, drfloor, nonprod]
        zones: ["1", "2", "3"]
      - shortcode: jpe
        name: Japan East
        armLocation: japaneast
        classification: standard
        crgTypes: [prod, drfloor, nonprod]
        zones: ["1", "2", "3"]
        status: pending            # not yet added to catalogue

  - id: me
    model: cross-geo-dr
    drTargetGeo: eu                # DR-floor capacity is in EU, not ME
    drTargetRegion: swn            # specific EU region (configurable)
    regions:
      - shortcode: sae
        name: Saudi Arabia East
        armLocation: saudiarabiaeast
        classification: restricted-preview
        crgTypes: [prod, nonprod]  # no drfloor in-geo; it's in EU
        zones: ["1", "2", "3"]
      - shortcode: uaen
        name: UAE North
        armLocation: uaenorth
        classification: standard
        crgTypes: [prod, nonprod]
        zones: ["1", "2", "3"]

# ── Domain groups (one CRG per domain per region per type) ────────
# Each domain owns its CRGs: crg-{geo}-{region}-{crg-type}-{domain}.
# Any change to a domain block (new region, new SKU, reservedCount increase)
# is an expansion request and requires the approvers listed (Section 10.4).
domainGroups:
  - id: scpo
    costCentre: scpo-prod            # prod + drfloor charge
    nonprodCostCentre: scpo-rnd      # configurable; may be platform-rnd
    approvers: [scpo-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: catman
    costCentre: catman-prod            # prod + drfloor charge
    nonprodCostCentre: catman-rnd      # configurable; may be platform-rnd
    approvers: [catman-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: oby
    costCentre: oby-prod            # prod + drfloor charge
    nonprodCostCentre: oby-rnd      # configurable; may be platform-rnd
    approvers: [oby-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: wms
    costCentre: wms-prod            # prod + drfloor charge
    nonprodCostCentre: wms-rnd      # configurable; may be platform-rnd
    approvers: [wms-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: commerce
    costCentre: commerce-prod            # prod + drfloor charge
    nonprodCostCentre: commerce-rnd      # configurable; may be platform-rnd
    approvers: [commerce-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: tms
    costCentre: tms-prod            # prod + drfloor charge
    nonprodCostCentre: tms-rnd      # configurable; may be platform-rnd
    approvers: [tms-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: pexos
    costCentre: pexos-prod            # prod + drfloor charge
    nonprodCostCentre: pexos-rnd      # configurable; may be platform-rnd
    approvers: [pexos-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: pfnd
    costCentre: pfnd-prod            # prod + drfloor charge
    nonprodCostCentre: pfnd-rnd      # configurable; may be platform-rnd
    approvers: [pfnd-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: pdc
    costCentre: pdc-prod            # prod + drfloor charge
    nonprodCostCentre: pdc-rnd      # configurable; may be platform-rnd
    approvers: [pdc-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: ux
    costCentre: ux-prod            # prod + drfloor charge
    nonprodCostCentre: ux-rnd      # configurable; may be platform-rnd
    approvers: [ux-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: devx
    costCentre: devx-prod            # prod + drfloor charge
    nonprodCostCentre: devx-rnd      # configurable; may be platform-rnd
    approvers: [devx-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: genai
    costCentre: genai-prod            # prod + drfloor charge
    nonprodCostCentre: genai-rnd      # configurable; may be platform-rnd
    approvers: [genai-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: execml
    costCentre: execml-prod            # prod + drfloor charge
    nonprodCostCentre: execml-rnd      # configurable; may be platform-rnd
    approvers: [execml-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: panalytics
    costCentre: panalytics-prod            # prod + drfloor charge
    nonprodCostCentre: panalytics-rnd      # configurable; may be platform-rnd
    approvers: [panalytics-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: wfm
    costCentre: wfm-prod            # prod + drfloor charge
    nonprodCostCentre: wfm-rnd      # configurable; may be platform-rnd
    approvers: [wfm-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: planning
    costCentre: planning-prod            # prod + drfloor charge
    nonprodCostCentre: planning-rnd      # configurable; may be platform-rnd
    approvers: [planning-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: returns
    costCentre: returns-prod            # prod + drfloor charge
    nonprodCostCentre: returns-rnd      # configurable; may be platform-rnd
    approvers: [returns-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: e2efnd
    costCentre: e2efnd-prod            # prod + drfloor charge
    nonprodCostCentre: e2efnd-rnd      # configurable; may be platform-rnd
    approvers: [e2efnd-owner, finops]  # Platform Eng reviews technically
    crgTypes: [prod, drfloor, nonprod]
  - id: platform                   # Shared/AKS services + unmapped legacy subs
    costCentre: platform-shared
    nonprodCostCentre: platform-rnd
    approvers: [platform-eng-lead, finops]
    crgTypes: [prod, drfloor, nonprod]
# Optional per-domain overrides (illustrative):
#   regions: [wus3, cus]            # restrict a domain to listed regions
#   reservedCount: {...}            # per-SKU, per-zone counts set via approved PR
#   drfloor_buffer_pct: 10          # domain-specific DR buffer (configurable)

# ── Sizing overrides ───────────────────────────────────────────────
sizingOverrides:
  - geo: us
    region: eus2
    crgType: prod
    headroom_pct: 35          # higher headroom in restricted region (less on-demand safety net)
  - geo: eu
    region: swn
    crgType: drfloor
    drfloor_buffer_pct: 10   # extra buffer for ME cross-geo DR
```

### 9.2 Configuration Lifecycle

| Event | Config change | Automation |
|-------|--------------|-----------|
| New region added to catalogue | Add region block; set `status: pending` → `active` | CPO creates CRGs before first workload deployment |
| Region removed from catalogue | Mark `status: retiring`; drain consumers | CPO removes CRGs after zero consumers |
| Prod growth triggers resize alert | Update `reservedCount` via PR | QCE resize controller applies change |
| SKU substitution | Add to `skuSubstitutions` | CRG created for substitute SKU; original retained until migration complete |
| DR target region change (ME) | Update `drTargetRegion` | CPO creates new DR-floor CRG in new region; old one retained during transition |
| Domain expansion request (new region, new SKU, or `reservedCount` increase) | PR to the domain's block in `domainGroups` / region block | Approval gate (Section 10.4): Platform Eng technical review + domain owner + FinOps sign-off; on merge, CPO/QCE applies to the domain's Prod CRG and the paired DR-floor CRG |
| Domain capacity reduction | PR lowering `reservedCount` for the domain | Domain owner approval; CPO shrinks reservation after confirming no running VMs depend on the released slots |
| CVAL DR drill declared | Mark drill window active in CPO state store; CPO blocks Prod sub node-pool associations with the drfloor CRG for the drill duration | Operational gate — not enforced by Azure CRG API; relies on CPO discipline (GAP-19) |
| New domain onboarded | Add new entry to `domainGroups` with cost centre and approvers | CPO creates the domain's CRGs only in regions where capacity is approved (catalogue entry ≠ deployed resource) |
| Domain CRG consumer count reaches `ordinalThreshold` (overflow) | Add `-02` overflow for that domain only | CPO creates `crg-*-{type}-{domain}-02`; same cost centre and approvers |

---

## 10. Chargeback Model

### 10.1 Cost Responsibility

Reserved capacity cost (the "reservation charge" that accrues whether or not a VM is running in
the slot) is attributed as follows. Because every CRG belongs to exactly one domain group, cost
is charged **directly** to the owning domain: no pro-rata allocation is needed for the 18
workload domains.

| CRG type | Cost centre | Rationale |
|----------|-------------|-----------|
| `prod` | Domain's Production cost centre | Directly funds live customer workloads |
| `drfloor` | Domain's Production cost centre (DR portion) | The DR capacity is a Production reliability expenditure, not a NonProd expenditure |
| `nonprod` | Domain's R&D cost centre, or Platform Engineering R&D (configurable per domain via `nonprodCostCentre`) | No customer SLA; R&D budget |
| `platform` domain CRGs (all types) | Platform Engineering shared services budget | Shared/AKS multi-tenant services and unmapped legacy subscriptions; optional show-back to domains |

> **Middle East DR-floor in Europe:** ME cross-geo DR-floor CRG cost is attributed to the owning
> domain's Production cost centre with `geography = me`, not to a Europe budget, since the
> capacity exists to serve ME customers.

### 10.2 Tag Taxonomy

All CRG resources and their child reservations carry the following tags. Tags are applied at
CRG creation by the CPO and enforced via Azure Policy.

| Tag key | Example value | Purpose |
|---------|--------------|---------|
| `crg-type` | `prod` / `drfloor` / `nonprod` | CRG functional classification |
| `geography` | `us` / `eu` / `au` / `apac` / `me` | Geography identifier |
| `region` | `westus3` | Azure region name (for Cost Management filters) |
| `environment-class` | `production` / `nonprod` | Broad environment classification for ENV-003 |
| `managed-by` | `platform-engineering` | Ownership marker |
| `cost-centre` | `{domain}-prod` / `{domain}-rnd` / `platform-shared` | FinOps chargeback destination |
| `domain-group` | `wms` / `commerce` / `platform` | Domain group that owns the CRG (matches name suffix) |
| `approver-group` | `wms-owner` | Group whose approval is required for expansion |
| `dr-target-geo` | `eu` (on ME CRGs) | Records cross-geo DR relationship |

### 10.3 Billing Export Approach

Cost Management exports are configured at the Platform Capacity subscription and resource group
levels. No billing account IDs are hard-coded; exports use the standard MCA Cost Management
export format.

**Export filters for CRG cost isolation:**

| Use case | Filter |
|----------|--------|
| Total reserved capacity cost by CRG type | `resourceType = Microsoft.Compute/capacityReservationGroups` + `tags.crg-type` |
| DR cost by geography | `tags.crg-type = drfloor` + `tags.geography` |
| Domain-level cost | `tags.domain-group = {domain}` (or CRG name suffix `-{domain}`) |
| Domain cost by type | `tags.domain-group = {domain}` + `tags.crg-type` |
| Cross-geo DR cost (ME → EU) | `tags.crg-type = drfloor` + `tags.dr-target-geo = eu` |

**Show-back for the platform group (optional):** Only the `platform` domain CRGs are shared. If
FinOps wants to show their cost to domains, it can be distributed by proportional node-pool
association count per region in the QCE reporting module (FR-RPT-01) as a show-back report, not
a direct billing charge. Workload domain CRGs need no show-back.

**RI stacking:** Where Azure Reserved Instances are purchased to discount the reserved slots, RI
savings are attributed to the same tags as the underlying CRG capacity. RI coverage tracking
is handled by the FinOps team using Cost Management RI utilisation reports; it is not managed
by this design.

### 10.4 Expansion Approval Workflow

Any increase in a domain's reserved capacity is an **expansion** and goes through an approval
gate, because it raises that domain's committed spend. Expansion covers: a higher
`reservedCount` for an existing SKU/zone, a new SKU, or a domain CRG in a new region.

| Step | Actor | Output |
|------|-------|--------|
| 1. Request | Domain team (or QCE resize alert at `auto_resize_trigger_pct`) | Capacity change request: domain, region, SKU, zone, count, reason |
| 2. Impact calculation | QCE / CPO (automated) | Added slots, monthly PAYG cost, and the matching DR-floor change in the failover pin (DR auto-mirrors Prod, so one approval covers both) |
| 3. Technical review | Platform Engineering | SKU/zone availability, quota headroom, capacity-contract check |
| 4. Financial approval | Domain owner + FinOps | Sign-off against the domain's cost centre budget |
| 5. Apply | PR merged; CPO/QCE applies | Updated domain Prod CRG + DR-floor CRG; tags carry cost centre |

**Emergency path:** For a Prod incident where capacity is needed now, Platform Engineering may
apply the change first and obtain domain owner + FinOps approval afterwards (within a configured
window). Without a reservation, deployment proceeds on best-effort on-demand capacity: the
approval gate never blocks a deployment, it only governs what is reserved.

**Reductions** need domain owner approval only. **Approval thresholds** (for example,
auto-approve below a configured slot or cost delta) are configurable per domain.

---

## 11. Integration with Quota and Capacity Engine (QCE)

The Quota and Capacity Management Engine (QCE) is a separate system that manages Azure quota
across subscriptions. CRGs and quota are complementary:

- **Quota** = the maximum number of vCPUs Azure will allocate in a subscription/region.
- **CRG** = a held slot for a specific SKU, which consumes quota when the reservation is created
  but guarantees the machine will be available.

### 11.1 QCE Phase 4 — Capacity Reservations

Phase 4 of the QCE rollout adds capacity reservation tracking (`FR-CAP` requirements). Key
integration points with this design:

| QCE requirement | This design's response |
|-----------------|----------------------|
| FR-CAP-01: Ingest SKU availability per region/zone | CRG creation is gated on SKU availability; SKU restrictions are surfaced before reservation creation |
| FR-CAP-02: Flag "quota without capacity" | CRG creation failures (AllocationFailed on the reservation) are logged as capacity signals |
| FR-CAP-03: Record deployment allocation failures | Node-pool association failures are fed back to QCE as capacity signal events |
| FR-CAP-04 (Should): Track capacity reservations as supply source | CRG-held slots are recorded in QCE's capacity signal store; DR-floor CRG status is a first-class signal |

### 11.2 Pre-flight Gate Integration

The QCE pre-flight API (FR-INT-01) is extended to include a capacity reservation check:

```
Pre-flight check sequence:
  1. Quota check: does the target subscription have sufficient quota for the deployment?
  2. CRG check:  is there a CRG of the correct type in the target region for this domain?
                 Does it have sufficient reserved count for the requested node pool size?
  3. Zone check: is the requested zone aligned with the CRG zone configuration?

Result:
  PASS: quota ok AND CRG present with capacity
  WARN: quota ok BUT CRG absent or undersized → best-effort fallback; alert raised
  FAIL: quota insufficient → deployment blocked (quota, not CRG, is the gate)
```

**CRG absence is a WARN, not a FAIL.** Absent capacity reservation is a risk (best-effort
fallback), not a hard deployment gate (Principle P5). The gap is surfaced in alerts and tracked
to remediation.

### 11.3 Capacity Contract Monitoring

QCE continuously monitors the capacity contract (Section 6.3). A monitoring job runs on the
same schedule as QCE's inventory scan:

```
For each (domain, home_pin, failover_pin) triple:
  actual_drfloor = sum(drfloor_CRG_reserved[failover_pin, domain, sku, zone])
  required_drfloor = sum(prod_CRG_reserved[home_pin, domain, sku, zone])

  if actual_drfloor < required_drfloor:
    raise ALERT (severity: high, type: capacity_contract_violation)
    record violation in QCE state store
```

Violations are routed to the Platform Engineering capacity team for remediation. They are not
auto-remediated because a DR-floor resize requires a formal DR capacity review to ensure the
contract is re-established correctly.

---

## 12. Rollout Phases

The rollout is structured as four phases. Phase 1 starts immediately with the highest-risk
regions; subsequent phases expand coverage. Each phase has entry criteria, exit criteria, and a
target scope.

### Phase 1 — Prod Hot-Spots in Restricted Regions (Immediate)

**Objective:** Protect existing Prod workloads in restricted regions where on-demand capacity is
least reliable. These regions have the highest instance count and the highest risk of allocation
failure during regional events.

**Target scope:**
- East US 2 (restricted) — largest Prod footprint; Prod CRG for `D8ads_v5`, `E8ads_v5`
- West Europe (restricted) — second largest; Prod CRG for Wave 1 SKUs

**Entry criteria:** None. Start immediately.

**Exit criteria:**
- Prod CRGs deployed in East US 2 and West Europe for all Wave 1 SKUs.
- ≥ 80% of observed Prod instances in those regions are associated with a CRG.
- Monitoring dashboards live; alerts configured.

**What is NOT in scope for Phase 1:**
- DR-floor CRGs (not recommended in restricted regions as DR targets).
- NonProd CRGs (lower priority).
- Standard regions.

### Phase 2 — Standard Regions + DR-floor CRGs (Q1–Q2)

**Objective:** Deploy Prod, DR-floor, and NonProd CRGs in all standard regions. Establish the
DR capacity contract for the first time.

**Target scope:**
- US standard: West US 3, Central US, Canada Central
- Europe standard: Switzerland North, Sweden Central (including ME DR-floor in `swn`)
- Australia: Australia East, Australia Southeast

**Entry criteria:** Phase 1 exit criteria met.

**Exit criteria:**
- Prod + DR-floor + NonProd CRGs deployed in all 7 target standard regions.
- Capacity contract (Section 6.3) holds for all customer groups with home/failover pins in
  these regions.
- Domain → CRG catalogue published (one CRG per domain per region per type, deployed only
  where the domain has approved capacity) and CPO integration live.
- Expansion approval workflow (Section 10.4) live, with domain owners and FinOps approvers
  configured for all 19 domain groups.
- Cost Management exports reporting reserved cost per `domain-group` tag.
- QCE pre-flight WARN alert firing for any domain landing outside a CRG.

### Phase 3 — APAC + US 3-Region Fan-out (Q2–Q3)

**Objective:** Complete APAC coverage and enable US 3-region fan-out (Stage 4 of the
instance-group growth path).

**Target scope:**
- APAC: Southeast Asia, East Asia; Japan East when added to catalogue.
- US 3-region: Extend DR-floor CRGs to support Stage 4 fan-out placement (customers with Prod
  pin R1 assigned to two different failover pins rather than one).

**Entry criteria:** Phase 2 exit criteria met.

**Exit criteria:**
- Full CRG coverage in APAC standard regions.
- US Stage 4 fan-out placement feasible (capacity contracts updated for two failover targets
  per Prod pin).
- QCE capacity contract monitoring covering all geographies except Middle East.

### Phase 4 — Middle East + GPU SKUs (Q3–Q4)

**Objective:** Deploy ME CRGs and extend coverage to GPU SKUs. This phase aligns with QCE
Phase 4 (capacity reservation tracking).

**Target scope:**
- Middle East: Saudi Arabia East, UAE North (Prod + NonProd CRGs).
- Middle East cross-geo DR-floor: extend/validate the per-domain `crg-eu-swn-drfloor-me-{domain}`
  CRGs.
- GPU: `Standard_NC40ads_H100_v5` where available; dedicated per-domain `crg-*-prodgpu-{domain}`
  CRG series (expected mainly for `execml` and `genai`, subject to approval).

**Entry criteria:** Phase 3 exit criteria met. QCE Phase 4 capacity reservation tracking in
production.

**Exit criteria:**
- ME Prod and NonProd CRGs deployed in both ME regions.
- ME cross-geo DR-floor CRG in EU sized and under QCE monitoring.
- GPU CRGs deployed in regions where GPU SKUs are available.
- Full capacity contract monitoring across all geographies.

---

## 13. Known Gaps and Open Items

The following items are known at the time of this draft and require resolution before or during
rollout. Each item is tagged with the phase it most affects.

| ID | Item | Phase | Owner |
|----|------|-------|-------|
| GAP-01 | **CRG Sharing (Preview) GA status.** The design relies on CRG Sharing, which is currently in Preview. If GA is not reached before rollout, the alternative is per-subscription CRGs (significant fragmentation increase). Track GA timeline and confirm before Phase 2. | 2 | Platform Eng |
| GAP-02 | **Region → failover-pin assignment record.** The DR capacity contract requires knowing which customers have which Prod/failover pin pairs. No authoritative placement record exists today (the placement record is the future target from the instance-group model). CRGs must be pre-sized based on estimated aggregate capacity until placement records exist. | 1–2 | Stratosphere/Placement |
| GAP-03 | **QCE Phase 4 readiness.** CRG tracking in QCE is a Phase 4 deliverable. Until it lands, contract monitoring must be manual or done by a lightweight script. Define interim monitoring. | 2–3 | Cloud Ops |
| GAP-04 | **East US 2 and West Europe restricted-region strategy.** These restricted regions dominate the current Prod estate but should not be DR targets. A migration plan to shift Prod workloads towards standard regions is a prerequisite to making the DR model fully effective. This is a separate architectural initiative. | 1–2 | Platform Eng + Domain teams |
| GAP-05 | **Middle East DR target confirmation.** The design defaults ME DR to Switzerland North. The authoritative selection of the EU DR target region for ME requires a formal capacity and latency assessment. | 4 | Cloud Ops + Infra |
| GAP-06 | **GPU CRG feasibility.** H100 GPU SKUs (NC40ads_H100_v5) have experienced allocation failures in the current estate. CRG support for GPU SKUs must be validated in the target regions before Phase 4 commitment. | 4 | Platform Eng |
| GAP-07 | **Platform group consumer count.** The `platform` domain group (Shared/AKS services plus unmapped legacy subscriptions) has the largest consumer count (31 subscriptions in the busiest region). This is well below the overflow threshold today, but Shared/AKS node pools are not separately tracked; monitor so that a `-platform-02` overflow CRG is created before the 100-consumer limit. | 2 | Cloud Ops |
| GAP-08 | **RI stacking coverage.** Azure Reserved Instances can discount the CRG-held slots but must be purchased separately. No RI coverage exists today. A joint FinOps + Platform Eng review should determine RI purchase scope alongside Phase 2 CRG deployment. | 2 | FinOps |
| GAP-09 | **Central India anomaly.** Approximately 74 instances are running in Central India, which is not in the target region catalogue. These should be inventoried and migrated to in-catalogue regions. No CRG is planned for Central India. | 1 | Cloud Ops |
| GAP-10 | **Deployment-group definition.** The platform definition of "deployment group" and its mapping to the segmentation hierarchy remain unconfirmed (from project status). Until confirmed, the domain-group → subscription mapping used in Section 8 is based on the new-platform subscription grid pattern. | 1–2 | Platform Arch |
| GAP-11 | **NonProd CRG harvest policy.** Section 7.3 describes harvesting idle NonProd reserved slots. The harvest trigger (`idleDaysBeforeHarvest`) requires alignment with platform R&D cycle times; too aggressive a harvest could block sprint-cycle workloads. | 3 | Platform Eng + R&D leads |
| GAP-12 | **Australia Southeast zone count.** Australia Southeast supports only 2 AZs. The DR-floor capacity contract must be validated for zone-level coverage in this region, since the per-zone constraint (Section 5.5) cannot be distributed across 3 zones. | 2 | Cloud Ops |
| GAP-13 | **Legacy shared subscriptions default to `platform`.** Of 1,416 subscriptions, 6.9% could not be mapped to a domain and default to `platform`; this includes the legacy `sub-by-cld-solutions-*` subscriptions holding 15,801 of 21,481 Wave 1 VMs. As a result about 80% of modelled reservation cost lands in `platform`. The domain cost split is only meaningful once these VMs are re-attributed to domains (by migration to domain subscriptions or a tag-based VM-to-domain mapping). | 2 | Platform Eng + FinOps + Domain teams |
| GAP-14 | **Cost-model region list vs region catalogue.** The domain cost model (`azure_crg_cost_model.xlsx`) was built on a 15-region list (including East US, West Europe, North Europe, UK South/West) that differs from the Section 4.1 catalogue (which includes Canada Central, Sweden Central, Japan East, Saudi Arabia East). The two must be reconciled before CRG sizing is finalised. | 2 | Platform Arch + FinOps |
| GAP-15 | **CRG count growth.** The full catalogue is 19 domains × 3 types per region (855 entries across the modelled regions), but only 70 carry capacity today. Domain CRGs should be created only when a domain has, or is approved for, capacity in that region (a catalogue entry is not a deployed resource). CPO automation is required to keep management overhead low. | 2 | Platform Eng |
| GAP-16 | **CPO CRG routing must use node-pool region, not subscription name.** The shared sub model places Prod and DR clusters in different regions within the same subscription. The subscription name may encode a home region (e.g. `sub-plat-compute-wms-prod-wus3-01`) but the subscription spans two regions. The CPO must resolve the target CRG from the AKS cluster or node pool's Azure region attribute, not from the subscription name. This must be specified in the CPO design before Phase 2. | 2 | Platform Eng |
| GAP-17 | **Prod sub pre-registration on drfloor CRGs is not currently automated.** The CPO must register every domain's Prod subscription as a consumer of the failover region's drfloor CRG at Prod-sub creation time, before any DR event. The current CPO design does not include this step. This is a blocking prerequisite for Phase 2: without pre-registration, the DR swap will fail at the worst possible moment. **Status (v0.4): Design drafted** — *GAP-17 Engineering Design — CPO Pre-Registration* Draft v0.3 (CRD-primary `CRGPreRegistration` controller, REST secondary); §8.1, §8.2, §8.5 and §9.1 updated accordingly. **Remaining:** R0–R5 build and rollout per that design; open questions OQ-01–OQ-06 (incl. UAMI least-privilege role validation). | 1 | Platform Eng + Cloud Ops |
| GAP-18 | **drfloor consumer count model was understated.** Prior consumer count estimates covered CVAL/Dev/Test subs only. With Prod sub pre-registration (§8.5), the effective consumer count per drfloor CRG is approximately double. Current peak is ~31 (platform domain, eastus2), still below the 90-consumer overflow threshold. As legacy subs are re-attributed (GAP-13) and new domains onboarded, this count must be tracked. The drfloor CRG overflow mechanism (§8.3) must be tested before large-scale Phase 2 rollout. | 2 | Platform Eng + Cloud Ops |
| GAP-19 | **CVAL drill isolation is operational-only, not enforced by Azure CRG API.** Once Prod subs are pre-registered as drfloor consumers (§8.5), Azure CRG Sharing applies no conditional access — any registered consumer can associate at any time. Isolation of Prod subs during CVAL DR drills relies entirely on a CPO runbook gate. If the CPO gate fails (a bug, an emergency path bypass, or a manual association), Prod clusters could consume CVAL-reserved slots during a drill. A formal runbook, alerting, and an audit log of all drfloor associations are required. | 2 | Platform Eng + Cloud Ops |
| GAP-20 | **Cluster and node-pool tag model is not yet specified.** The shared sub model relies on tags to identify DR resources and drive QCE capacity sizing (§8.6). The required tags (`resource-role`, `instance-group`, `source-region`, `domain-group`, `crg-type-target`) must be standardised, applied by the CPO at cluster creation, and enforced by Azure Policy. Without these tags, QCE cannot programmatically distinguish primary from DR resources for drfloor sizing calculations. | 2 | Platform Eng + QCE team |

---

## Appendix A: CRG Deployment Summary Table

Each region carries up to one CRG per domain group per CRG type. The table shows the naming
pattern per region; `{domain}` is one of the 19 identifiers in Section 5.3. A domain CRG is
deployed only where that domain has (or is approved for) capacity (GAP-15). The cost model
currently identifies 70 active domain CRGs; the full list with slots and monthly cost per CRG is
in the `CRG Catalogue` sheet of `azure_crg_cost_model.xlsx`.

| Geography | Region | Prod CRG | DR-floor CRG | NonProd CRG |
|-----------|--------|----------|-------------|-------------|
| US | West US 3 | `crg-us-wus3-prod-{domain}` | `crg-us-wus3-drfloor-{domain}` | `crg-us-wus3-nonprod-{domain}` |
| US | Central US | `crg-us-cus-prod-{domain}` | `crg-us-cus-drfloor-{domain}` | `crg-us-cus-nonprod-{domain}` |
| US | Canada Central | `crg-us-cac-prod-{domain}` | `crg-us-cac-drfloor-{domain}` | `crg-us-cac-nonprod-{domain}` |
| US | East US 2 *(restricted)* | `crg-us-eus2-prod-{domain}` | *(not planned)* | *(not planned)* |
| Europe | Switzerland North | `crg-eu-swn-prod-{domain}` | `crg-eu-swn-drfloor-{domain}` + `crg-eu-swn-drfloor-me-{domain}` ¹ | `crg-eu-swn-nonprod-{domain}` |
| Europe | Sweden Central | `crg-eu-svc-prod-{domain}` | `crg-eu-svc-drfloor-{domain}` | `crg-eu-svc-nonprod-{domain}` |
| Australia | Australia East | `crg-au-aue-prod-{domain}` | `crg-au-aue-drfloor-{domain}` | `crg-au-aue-nonprod-{domain}` |
| Australia | Australia Southeast | `crg-au-ause-prod-{domain}` | `crg-au-ause-drfloor-{domain}` | `crg-au-ause-nonprod-{domain}` |
| APAC | Southeast Asia | `crg-apac-sea-prod-{domain}` | `crg-apac-sea-drfloor-{domain}` | `crg-apac-sea-nonprod-{domain}` |
| APAC | East Asia | `crg-apac-ea-prod-{domain}` | `crg-apac-ea-drfloor-{domain}` | `crg-apac-ea-nonprod-{domain}` |
| APAC | Japan East *(pending)* | `crg-apac-jpe-prod-{domain}` | `crg-apac-jpe-drfloor-{domain}` | `crg-apac-jpe-nonprod-{domain}` |
| Middle East | Saudi Arabia East *(preview/restricted)* | `crg-me-sae-prod-{domain}` | *(in EU, see ¹)* | `crg-me-sae-nonprod-{domain}` |
| Middle East | UAE North | `crg-me-uaen-prod-{domain}` | *(in EU, see ¹)* | `crg-me-uaen-nonprod-{domain}` |

¹ `crg-eu-swn-drfloor-me-{domain}` are dedicated per-domain ME cross-geo DR-floor CRGs in
Switzerland North. They are tagged `geography: me`, `dr-target-geo: eu` and `domain-group:
{domain}`, and sized independently of the EU DR-floor CRGs. Cost goes to the domain's Prod cost
centre.

---

## Appendix B: Instance-Group Stage Readiness vs CRG Readiness

The CRG deployment phases align with the platform's instance-group adoption stages. CRGs are a
prerequisite for each stage gate, not an afterthought.

| Instance-Group Stage | CRG requirement | Phase |
|---------------------|----------------|-------|
| Stage 1: Region-active `{service}-0` | Prod CRG in home pin; DR-floor CRG in failover pin (even if on-demand today, reserve before first Stage 1 drill) | Phase 1–2 |
| Stage 2: Opposite realm sets | DR-floor CRG in both regions sized for the full realm set's Prod | Phase 2 |
| Stage 3: Multiple projects on same pin pair | DR-floor CRG sized for the **sum** of all projects failing in simultaneously | Phase 2–3 |
| Stage 4: Three-region fan-out | DR-floor CRG in a third region; resize second-region DR-floor to reflect fan-out reduction | Phase 3 |
| Stage 5: Four-region geography | DR-floor CRGs across all four regions; sizing accounts for three-way failover split | Beyond current roadmap |

---

## Appendix C: Glossary

| Term | Definition |
|------|-----------|
| **CRG** | Azure Capacity Reservation Group — the ARM resource that holds VM capacity. |
| **CRG Sharing (Preview)** | Azure feature allowing a CRG in one resource group to be associated by node pools in up to 100 different subscriptions/resource groups. |
| **DR-floor** | The minimum reserved capacity maintained in a failover pin to ensure the DR swap can land. Occupied by Dev/Test in steady state. |
| **`drfloor` / `shared` token** | Alternative `{crg-type}` tokens for the DR-floor CRG type (§5.2, §5.3). `shared` is preferred for new deployments; both are valid and must be accepted by all tooling. Selected by `preRegistration.sharedPoolCrgType`. |
| **`CRGPreRegistration`** | Kubernetes custom resource (`capacity.acrme.io/v1alpha1`) representing one Prod-subscription pre-registration on a DR-floor CRG; the primary CPO interface for GAP-17 (REST API is secondary). |
| **Prod pin** | The Azure region a customer has chosen as their primary (home) Production region. |
| **Failover pin** | The Azure region the platform assigns as the DR target for a customer group. |
| **DR swap** | The capacity swap sequence: drain Dev/Test from the DR-floor reservation, land Prod on the same held slots. |
| **Capacity contract** | The invariant: DR-floor CRG reserved count ≥ Prod CRG reserved count, per SKU and zone. |
| **Consumer** | An AKS node pool that associates with a CRG via `capacityReservationGroupID`. |
| **Domain group** | One of 19 cost and governance units (18 workload domains plus `platform`) that own CRGs and their cost. |
| **Domain CRG** | A CRG owned by a single domain group in one region for one CRG type, named `crg-{geo}-{region}-{crg-type}-{domain}`. |
| **Overflow CRG** | A second CRG for the same domain, region and type (`-{domain}-02`), created only if that domain's consumer count approaches the 100-consumer limit. |
| **Expansion request** | A change that raises a domain's reserved capacity; requires the approval workflow in Section 10.4. |
| **Shared sub model** | A Compute subscription that spans multiple Azure regions, holding a primary AKS cluster in the Prod pin region and a DR standby cluster in the failover pin region in the same subscription. CVAL subscriptions follow the same pattern. |
| **Prod sub pre-registration** | The act of declaring a domain's Prod subscription as a consumer of the failover region's drfloor CRG before any DR event, so that Prod node pools can associate with the reservation immediately on disaster declaration. |
| **CVAL drill isolation** | The operational constraint that Prod subscription node pools must not associate with the drfloor CRG during a declared CVAL DR drill window; enforced by a CPO runbook gate (GAP-19). |
| **Blue/Green surge** | The period during a release-validation window when both the active (Blue) and incoming (Green) AKS cluster slots are live simultaneously, potentially doubling the domain's active capacity demand in the region. |
| **ENV-003** | Design rule: Prod-class CRGs and NonProd-class CRGs are always separate resources in separate subscriptions. |
| **QCE** | Quota and Capacity Management Engine — the system that manages Azure quota across subscriptions; integrates with CRGs at Phase 4. |
| **RI** | Azure Reserved Instance — a billing commitment that discounts usage. Does not hold capacity. |
| **CPO** | Cluster Provisioning Operator — the GitOps operator that provisions AKS clusters and associates node pools with CRGs. |
