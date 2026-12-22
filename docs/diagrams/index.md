# Diagrams

Every draw.io diagram has a matching Mermaid `.mmd` source. The Mermaid versions below render in this site and can
be opened in any Mermaid-compatible Markdown editor. The original draw.io files remain available for exact
positioning and editing at <https://app.diagrams.net> (File -> Open from -> Device), in the draw.io desktop app, or
in the VS Code draw.io extension.

The Azure Mermaid diagrams preserve the Azure2 and Azure service SVG URLs embedded by their draw.io counterparts.
They use Mermaid 11.3+ image nodes; on an older renderer, use the plain Mermaid view or download the original
draw.io version.

| Diagram | Plain Mermaid / draw.io | Azure Mermaid / draw.io |
|---------|-------------------------|-------------------------|
| Disaster recovery reference model | [Mermaid](diagram7_disaster_recovery_reference_model.mmd) | - |
| CRG subscription topology | [Mermaid](diagram1_crg_topology.mmd) / [draw.io](diagram1_crg_topology.drawio) | [Mermaid](diagram1_crg_topology_azure.mmd) / [draw.io](diagram1_crg_topology_azure.drawio) |
| DR capacity swap | [Mermaid](diagram2_dr_capacity_swap.mmd) / [draw.io](diagram2_dr_capacity_swap.drawio) | [Mermaid](diagram2_dr_capacity_swap_azure.mmd) / [draw.io](diagram2_dr_capacity_swap_azure.drawio) |
| Pre-registration state machine | [Mermaid](diagram3_preregistration_state_machine.mmd) / [draw.io](diagram3_preregistration_state_machine.drawio) | - |
| CPO registration workflow | [Mermaid](diagram4_cpo_registration_workflow.mmd) / [draw.io](diagram4_cpo_registration_workflow.drawio) | [Mermaid](diagram4_cpo_workflow_azure.mmd) / [draw.io](diagram4_cpo_workflow_azure.drawio) |
| Domain CRG / AKS architecture | [Mermaid](diagram5_domain_crg_aks_architecture.mmd) / [draw.io](diagram5_domain_crg_aks_architecture.drawio) | [Mermaid](diagram6_azure_icons_architecture.mmd) / [draw.io](diagram6_azure_icons_architecture.drawio) |

## Disaster recovery reference model

<!-- include-mermaid: diagram7_disaster_recovery_reference_model.mmd -->

> **Reference scope.** This overview combines the Phase 2 architecture's DR capacity pattern and
> CPO pre-registration model with the GAP-17 DR hand-off. The source documents remain authoritative
> for workload failover details, data-recovery procedures and registration behavior.

## CRG subscription topology

### Plain

<!-- include-mermaid: diagram1_crg_topology.mmd -->

### Azure icons

<!-- include-mermaid: diagram1_crg_topology_azure.mmd -->

## DR capacity swap

### Plain

<!-- include-mermaid: diagram2_dr_capacity_swap.mmd -->

### Azure icons

<!-- include-mermaid: diagram2_dr_capacity_swap_azure.mmd -->

## Pre-registration state machine

<!-- include-mermaid: diagram3_preregistration_state_machine.mmd -->

> **Normative source.** This diagram is an overview. The
> [GAP-17 design §5](../design/gap17_cpo_drfloor_preregistration_design.md#5-registration-state-machine) state
> table is authoritative. It also defines `DEREGISTER_HELD`, `BLOCKED → PENDING` once the cause clears, drift from
> `ACTIVE_STANDBY` back to `PENDING`, `FAILED → PENDING` through T8/T10, and `ACTIVE_STANDBY_DEGRADED` as a
> quota-headroom (PR-g) shortfall.

## CPO registration workflow

### Plain

<!-- include-mermaid: diagram4_cpo_registration_workflow.mmd -->

### Azure icons

<!-- include-mermaid: diagram4_cpo_workflow_azure.mmd -->

## Domain CRG / AKS architecture

### Plain

<!-- include-mermaid: diagram5_domain_crg_aks_architecture.mmd -->

### Azure icons

<!-- include-mermaid: diagram6_azure_icons_architecture.mmd -->
