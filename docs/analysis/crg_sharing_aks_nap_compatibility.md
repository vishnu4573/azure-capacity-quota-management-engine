# CRG Sharing, AKS, and Node Auto-Provisioning Compatibility

| Field | Value |
|---|---|
| Document type | Working architecture analysis |
| Status | Draft v0.1 |
| Date | 2026-12-22 |
| Scope | CRG Sharing with AKS and Node Auto-Provisioning (NAP), while preserving the current subscription topology, central CRG ownership, and domain-group split |
| Related design | [Azure CRG Phase 2 architecture](../architecture/azure_crg_phase2_architecture.md) and [GAP-17 pre-registration design](../design/gap17_cpo_drfloor_preregistration_design.md) |

## 1. Executive Decision

**The current architecture can support AKS + NAP only as a two-lane capacity model. It cannot
directly bind NAP-created nodes to a centrally owned, cross-subscription shared CRG.**

The recommended model is:

1. Keep every shared `prod`, `shared`/`drfloor`, and `nonprod` CRG in the central Platform Capacity
   subscription.
2. Keep the existing one-CRG-per-domain-per-region-per-type split.
3. Use **standard AKS node pools** for the guaranteed capacity floor. These pools associate with
   the central domain CRG through CRG Sharing.
4. Use **NAP-managed node pools without a CRG** for elastic or burst capacity. This lane is
   best-effort and is not counted as guaranteed Prod or DR capacity.
5. Use the same `domain-group` identity, tags, quota controls, and CPO catalogue for both lanes.

This preserves the existing subscription design and central capacity governance. The cost model
needs an explicit capacity-lane split before it can become an accurate NAP-aware sizing or
forecasting model.

## 2. Direct Answers

| Question | Assessment |
|---|---|
| Can the current central CRG be shared with AKS clusters in workload subscriptions? | **Yes**, for standard AKS node pools, after the consumer is pre-registered and the documented identity and caller permissions are in place. |
| Can NAP-managed nodes consume a central shared CRG? | **No, not currently.** NAP supports CRGs only when the group is `Targeted` and is in the same subscription and region as the cluster. Shared and cross-subscription groups are unsupported by NAP. |
| Can NAP and a shared-CRG standard pool exist on the same AKS cluster? | **Yes.** The standard pool can remain fixed-size and CRG-bound while a separate NAP pool handles elastic demand. |
| Can the current subscription topology remain unchanged? | **Yes**, under the two-lane model. No AKS cluster or domain workload needs to move to the Platform Capacity subscription. |
| Can the domain split remain unchanged? | **Yes.** The standard lane keeps using `crg-{geo}-{region}-{type}-{domain}`; the NAP lane retains the same `domain-group` tags and cost-centre attribution even though it has no shared CRG association. |
| Does the current cost model fully represent this pattern? | **No.** It currently treats inventory desired capacity as reservation demand and does not distinguish standard, shared-CRG, NAP, spot, or on-demand elastic capacity. |

## 3. Azure Product Constraints

As of 2026-12-22, the following constraints drive the design:

1. A standard AKS node pool can associate with a CRG by ARM resource ID. For a shared
   cross-subscription group, the AKS cluster user-assigned managed identity and AKS API caller
   need the permissions documented in the existing [architecture](../architecture/azure_crg_phase2_architecture.md#81-rbac-and-identity).
2. NAP associates nodes through
   `AKSNodeClass.spec.capacityReservation.groupID`, not the standard `az aks nodepool --crg-id`
   path.
3. A NAP `AKSNodeClass` must reference a **`Targeted` CRG in the same subscription and region as
   the cluster**. NAP does not support shared or cross-subscription CRGs.
4. A NAP CRG association is a hard launch constraint, not a preference. If the class or group is
   unusable, NAP does not silently launch an unassociated node from that class.
5. A CRG association does not cap node creation at the reservation quantity. Associated nodes above
   the reserved quantity can use on-demand capacity and are outside the reserved-capacity SLA.
6. Changing a NAP `AKSNodeClass` CRG reference marks existing nodes as drifted and can replace
   them. A capacity change should therefore be managed as a controlled pool/class transition.
7. CRG Sharing remains Preview. It shares an entire CRG, supports an explicit list of no more than
   100 consumer subscriptions, and does not support VMSS reprovisioning from a shared CRG during a
   zone outage.
8. Existing standard node pools become fixed-size when Cluster Autoscaler (CAS) is disabled.
   CAS and NAP can coexist behind a preview feature and mutually exclusive taints/tolerations, but
   that mode can double-provision. It should be a migration path or controlled exception, not the
   default operating model.

## 4. What the Current Design Already Supports

The current repository design already contains several required controls:

| Current capability | NAP compatibility consequence |
|---|---|
| Central Platform Capacity subscription owns all CRGs | Keep unchanged for the guaranteed lane. |
| One CRG per domain, region, and type | Keep unchanged. It provides billing and blast-radius isolation before the NAP lane is considered. |
| CRG Sharing pre-registration for Prod subscriptions | Keep unchanged for standard DR node pools. Pre-registration is not consumed by NAP. |
| Cluster/node-pool tags include `domain-group`, `resource-role`, `crg-type-target`, `instance-group`, and `source-region` | Reuse these tags for NAP pools and add an explicit capacity-lane field. |
| CPO routes a pool to a CRG using the actual cluster region | Keep unchanged for standard pools; NAP should not receive a central shared CRG ID. |
| Missing reservation is a WARN and not a deployment block | Keep unchanged. A missing shared CRG can fall back to NAP or on-demand capacity, but the residual DR risk must be visible. |
| CPO rejects NAP for shared CRGs | This is correct and should remain a hard policy. |

The architecture therefore needs an extension, not a subscription redesign. Its existing statement
that shared-CRG DR node pools are standard node pools remains valid.

## 5. Current Cost-Model Gap

The committed Wave 1 model uses
`vm_count_or_vmss_desired_capacity`, groups by subscription, region, management group, and SKU,
then applies a reservation multiplier. It does not receive:

- node provisioning mode (`standard` or `NAP`);
- AKS node-pool or `AKSNodeClass` identity;
- capacity lane (`shared-crg`, `nap-elastic`, `nap-local-crg`, `spot`);
- an existing or requested CRG association;
- reserved baseline versus elastic maximum;
- NAP SKU selection constraints;
- zone-level reserved floor;
- upgrade surge requirements.

The model still provides a conservative upper bound when it reserves capacity for every observed VM.
It is not, however, a faithful operational answer for a hybrid cluster because:

- dynamic NAP SKU selection cannot be represented by one fixed Wave 1 SKU inventory row;
- reserving every NAP node defeats NAP's elastic purpose;
- NAP on-demand usage is billed and observed separately from centrally held reservation cost;
- shared CRG coverage and NAP elasticity can be double-counted unless they are explicit dimensions.

The current model should be labelled **baseline / pre-NAP** until the additional inputs and
capacity-lane formulas are implemented.

## 6. Recommended Target Pattern

### 6.1 Subscription and ownership view

```text
Platform Capacity subscription
  Domain capacity resource groups
    crg-{geo}-{region}-prod-{domain}
    crg-{geo}-{region}-shared-{domain}
    crg-{geo}-{region}-nonprod-{domain}

Domain workload subscription
  AKS Standard cluster with NAP enabled
    Standard CRG floor pools
      fixed or centrally controlled node counts
      explicit SKU + consumer-mapped zone
      capacityReservationGroupID = central shared CRG
    NAP elastic pools
      AKSNodeClass without capacityReservation.groupID
      explicit SKU/family, zone, CPU and memory limits
      best-effort on-demand or Spot capacity
```

The domain subscription remains a CRG consumer. The platform subscription remains the capacity
provider and cost owner. No shared-CRG ID is placed on an NAP `AKSNodeClass`.

### 6.2 Workload scheduling

Use mutually exclusive pool policies:

| Workload class | Required lane | Guarantee |
|---|---|---|
| Critical Prod baseline / DR minimum | Standard node pool bound to the central shared domain CRG | Reserved floor, subject to matching SKU, quantity, zone, quota, and permissions |
| Elastic Prod or non-SLA burst | NAP pool with no CRG | Best-effort on-demand capacity |
| Interruptible batch | NAP Spot pool with limits, or a dedicated standard Spot pool if operationally required | No reserved-capacity guarantee |
| Test/validation occupying a DR floor | Standard node pool bound to `shared`/`drfloor` | Reserved floor used in steady state |

Taints, tolerations, node affinity, and NAP NodePool weights must ensure critical pods cannot
silently move to the elastic lane and that elastic pods do not consume the reserved floor.

### 6.3 DR behavior

The existing DR swap remains a standard-node-pool operation:

1. CPO pre-registers the Prod subscription on the domain's failover `shared`/`drfloor` CRG.
2. At DR declaration, steady-state CVAL/Dev/Test standard pools are drained or scaled down.
3. Prod standard DR pools are created or scaled with the shared CRG ID and consumer-mapped logical
   zone.
4. NAP becomes an overflow lane after the guaranteed floor. A NAP allocation failure does not
   invalidate the reserved floor, but it is explicitly outside the DR capacity contract.

If a workload requires NAP-created nodes to receive the same DR guarantee as its baseline, the
requirement cannot be satisfied with a centrally shared CRG under current Azure constraints.

## 7. Proposed Data and Sizing Extension

Add a capacity-lane dimension to the capacity catalogue, QCE inventory, and cost model.

| Field | Example | Purpose |
|---|---|---|
| `provisioning_mode` | `standard`, `nap` | Identifies the AKS control plane that creates the VM. |
| `capacity_lane` | `shared-crg`, `nap-elastic`, `nap-local-crg`, `spot` | Drives reservation and cost behavior. |
| `guaranteed_floor_nodes` | `12` | Standard pool baseline included in shared CRG sizing. |
| `elastic_budget` | CPU `500`, memory `2Ti` | NAP limit; not reserved automatically. |
| `allowed_skus` | `D4ads_v5`, `D8ads_v5` | Constrains NAP selection and validates reservation SKU coverage. |
| `zone_policy` | `consumer-mapped-1-2-3` | Ensures standard CRG pools use the correct logical zone; constrains NAP placement. |
| `crg_id` | ARM resource ID or empty | Empty is required for central-shared-CRG NAP pools. |
| `domain_group` | `commerce` | Preserves the existing domain split. |
| `resource_role` | `prod-primary`, `dr-standby` | Preserves the DR sizing relationship. |

Recommended sizing rules:

```text
shared_prod_floor(D, R, SKU, Z)
  = critical_standard_floor(D, R, SKU, Z)
  + required_upgrade_surge
  + configured_headroom

shared_dr_floor(D, F, SKU, Z)
  = sum(shared_prod_floor for home regions that fail over to F)
  + configured_DR_buffer

nap_elastic_forecast(D, R)
  = separate P95/P99 node-hour, vCPU-hour, or memory-hour forecast

central_reserved_cost(D)
  = shared_prod_floor_cost + shared_dr_floor_cost

consumer_elastic_cost(D)
  = observed or forecast NAP on-demand / Spot cost
```

The NAP forecast must not be added to the shared CRG count without an explicit policy that converts
some of it into a guaranteed standard-pool floor.

## 8. Subscription and RBAC Impact

### 8.1 Recommended lane: no subscription change

- Platform Capacity subscription: owns and bills the domain CRGs.
- Domain workload subscriptions: remain the AKS and quota owners.
- CPO: retains sharing, RBAC, catalogue, zone mapping, and DR orchestration responsibilities.
- Cluster UAMI: obtains the documented association permission on the CRG resource group.
- CPO/API caller: receives `capacityReservationGroups/write` on the shared CRG.
- Consumer subscription: grants the documented `share/action` authority.

For least privilege, the existing analysis option of one resource group per domain in the central
capacity subscription should be evaluated. It does not change the subscription topology and avoids
giving a domain cluster identity `Contributor` across all domain CRGs in a region.

### 8.2 Conditional exception: local NAP CRG

NAP can use a CRG only when that group is in the same workload subscription and region. Such a group
must be `Targeted` and would move the reservation charge from the central Platform Capacity
subscription to the workload subscription.

A local CRG can still be centrally created and governed by policy, but it no longer uses CRG
Sharing and no longer preserves the current central provider billing model. Treat this as a named
exception for a workload that cannot accept best-effort NAP. It should use separate:

- tags and catalogue entries identifying `capacity_lane = nap-local-crg`;
- consumer-subscription cost attribution;
- lifecycle and resize approvals;
- monitoring for unused local reservations.

It must not be presented as central shared capacity.

## 9. Options Assessment

| Option | Preserves subscriptions | Preserves central provider CRG | Supports NAP guarantee | Same domain split | Recommendation |
|---|---|---|---|---|---|
| Standard shared-CRG floor + NAP elastic | Yes | Yes | For the floor only | Yes | **Preferred** |
| Local same-subscription NAP CRG | Yes | No | Yes | Yes, through tags/catalogue | Exception only |
| NAP directly on current shared CRG | Yes | Yes | No; unsupported | Yes | Do not design around it |
| Move domain AKS clusters into central capacity subscription | No | Yes | Potentially with a local CRG in that subscription | Difficult | Reject |
| Duplicate all domain CRGs into each consumer subscription | Yes | No | Yes | Yes, but fragmented | Reject except exceptional workloads |
| Wait for Azure NAP shared-CRG support | Yes | Yes | Only if product support lands | Yes | Monitor as a future simplification |

## 10. Validation Plan

Start with one low-risk domain, one standard region, and a provider/consumer subscription pair.

1. Create or select the existing per-domain central CRG and sharing registration.
2. Enable NAP on an AKS Standard cluster with `--node-provisioning-default-pools None`.
3. Disable CAS on the CRG-bound standard pools, or explicitly approve and isolate a temporary
   CAS/NAP coexistence configuration.
4. Create the standard pool with the central shared CRG ID, approved SKU, and consumer-mapped zone.
5. Create a NAP `NodePool` and `AKSNodeClass` with no `capacityReservation.groupID`.
6. Use taints/tolerations to prove that critical workloads land only on the CRG-bound pool and
   elastic workloads land only on NAP nodes.
7. Verify the Azure resource records show:
   - the standard VMSS associated with the shared CRG;
   - NAP VMSS/VMs not associated with the shared CRG.
8. Fill the CRG and attempt one extra standard node to confirm overflow behavior is recorded as
   on-demand capacity rather than assumed to be reserved.
9. Run the existing DR drill flow and confirm that NAP is not required to establish the contracted
   DR floor.
10. Reconcile Cost Management, QCE inventory, tags, and the model so the reservation charge and
    NAP on-demand charge are attributed once.

## 11. Decisions Needed Before Implementation

1. Define the guaranteed capacity floor by domain, workload class, SKU, and zone.
2. Confirm AKS Standard with NAP as the target cluster model. AKS Automatic should not be assumed
   where explicit shared-CRG standard pools or Day-0 customization are required.
3. Decide whether shared-CRG standard pools are fixed-size or use the CAS/NAP coexistence exception.
4. Define whether Blue/Green surge is reserved in the guaranteed floor or allowed on NAP/on-demand.
5. Set NAP CPU, memory, SKU, zone, Spot, and disruption limits for each domain.
6. Decide whether the DR service objective guarantees only the baseline or includes a measured
   percentage of elastic demand.
7. Decide whether to move central CRGs into one resource group per domain to reduce the UAMI
   permission blast radius.
8. Define the conditions under which a local same-subscription NAP CRG is approved.
9. Retain a feature-monitoring item for NAP support of shared/cross-subscription CRGs.

## 12. Proposed Delivery Sequence

1. **Analysis and policy:** approve the two-lane model, guaranteed-floor definition, and NAP
   exception policy.
2. **Schema extension:** add the capacity-lane fields to CPO configuration, tags, QCE inventory, and
   the cost-model input contract.
3. **Model extension:** calculate shared-CRG floor and NAP elastic cost separately; add tie-outs and
   focused tests.
4. **Sandbox proof:** validate shared standard pools plus unassociated NAP in the same cluster.
5. **Single-domain pilot:** select a non-critical domain in one standard region and exercise scale,
   upgrade, DR drill, cost attribution, and rollback.
6. **Broader rollout:** extend per domain only after the pilot proves that scheduling, quota,
   reservation usage, and billing all reconcile.

## 13. References

- [Assign capacity reservation groups to AKS node pools](https://learn.microsoft.com/azure/aks/use-capacity-reservation-groups)
- [Configure AKSNodeClass resources for NAP](https://learn.microsoft.com/azure/aks/node-auto-provisioning-aksnodeclass)
- [Overview of NAP in AKS](https://learn.microsoft.com/azure/aks/node-auto-provisioning)
- [Migrate from Cluster Autoscaler to NAP](https://learn.microsoft.com/azure/aks/migrate-from-autoscaler-to-node-auto-provisioning)
- [Share a Capacity Reservation Group (Preview)](https://learn.microsoft.com/azure/virtual-machines/capacity-reservation-group-share)
- [Cost model overview](../../cost-model/README.md)
