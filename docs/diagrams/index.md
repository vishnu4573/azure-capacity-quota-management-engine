# Diagrams

draw.io files cannot render inside this site. Download a file and open it at <https://app.diagrams.net>
(File → Open from → Device), in the draw.io desktop app, or in the VS Code draw.io extension. `_azure` variants use
Azure icons.

| Diagram | Plain | Azure icons |
|---------|-------|-------------|
| CRG subscription topology | [diagram1_crg_topology.drawio](diagram1_crg_topology.drawio) | [diagram1_crg_topology_azure.drawio](diagram1_crg_topology_azure.drawio) |
| DR capacity swap | [diagram2_dr_capacity_swap.drawio](diagram2_dr_capacity_swap.drawio) | [diagram2_dr_capacity_swap_azure.drawio](diagram2_dr_capacity_swap_azure.drawio) |
| Pre-registration state machine | [diagram3_preregistration_state_machine.drawio](diagram3_preregistration_state_machine.drawio) | — |
| CPO registration workflow | [diagram4_cpo_registration_workflow.drawio](diagram4_cpo_registration_workflow.drawio) | [diagram4_cpo_workflow_azure.drawio](diagram4_cpo_workflow_azure.drawio) |
| Domain CRG / AKS architecture | [diagram5_domain_crg_aks_architecture.drawio](diagram5_domain_crg_aks_architecture.drawio) | [diagram6_azure_icons_architecture.drawio](diagram6_azure_icons_architecture.drawio) |

## Pre-registration state machine (Mermaid)

Source: [diagram3_preregistration_state_machine.mmd](diagram3_preregistration_state_machine.mmd). The site build
renders the file below; on GitHub, open the `.mmd` link.

<!-- include-mermaid: diagram3_preregistration_state_machine.mmd -->

> **Normative source.** This diagram is an overview. The
> [GAP-17 design §5](../design/gap17_cpo_drfloor_preregistration_design.md#5-registration-state-machine) state
> table is authoritative. It also defines `DEREGISTER_HELD`, `BLOCKED → PENDING` once the cause clears, drift from
> `ACTIVE_STANDBY` back to `PENDING`, `FAILED → PENDING` through T8/T10, and `ACTIVE_STANDBY_DEGRADED` as a
> quota-headroom (PR-g) shortfall.
