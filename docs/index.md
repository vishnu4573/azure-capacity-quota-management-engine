# ACRME Documentation

The Azure Capacity & Quota Management Engine (ACRME) is the target-state design and tooling for Azure Capacity
Reservation Groups (CRGs) in CRG Phase 2: the CRG estate, the CPO automation that pre-registers Prod
subscriptions on shared capacity pool CRGs (GAP-17), the research behind it, and the domain-level cost model.

## Start here

| If you want to… | Read |
|-----------------|------|
| Understand the CRG target state | [Azure CRG Phase 2 architecture](architecture/azure_crg_phase2_architecture.md) |
| Assess CRG Sharing with AKS and NAP | [CRG Sharing + AKS + NAP compatibility analysis](analysis/crg_sharing_aks_nap_compatibility.md) |
| Pre-register a Prod subscription | [GAP-17 End-User Guide](design/gap17-end-user-guide.md) |
| Deploy or operate pre-registration | [GAP-17 Maintainer's Guide](design/gap17-maintainer-guide.md) and [Kubernetes manifests](../deploy/README.md) |
| Read the full GAP-17 specification | [GAP-17 engineering design](design/gap17_cpo_drfloor_preregistration_design.md) |
| Run or change the cost model | [Cost model overview](../cost-model/README.md), [End-User Guide](../cost-model/docs/end-user-guide.md), [Maintainer's Guide](../cost-model/docs/maintainer-guide.md) |
| See the current cost summary | [CRG cost summary](../cost-model/output/azure_crg_cost_summary.md) |
| Look at the diagrams | [Diagrams](diagrams/index.md) |
| Check compliance with the project rules | [Binding rules audit](binding-rules-audit.md) |

## Design invariants

- No fixed DR percentage is stated; sizing assumptions in the cost model are configurable inputs, not policy.
- A missing reservation never blocks a Prod deployment: gate G1 is non-blocking and best-effort.
- Prod and NonProd CRGs stay separate (ENV-003).
- No region is tied to a single environment.
- `shared` is the preferred shared-pool CRG token; `drfloor` stays valid.

## About this site

This is a local, curated view of the repository's Markdown. Sources stay in their repository folders; see
[Local docs setup](zensical-local-setup.md) to build and preview it. Nothing is published.
