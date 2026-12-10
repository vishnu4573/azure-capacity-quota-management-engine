# azure-capacity-quota-management-engine

Work on the Azure Capacity and Quota Management engine (ACRME): the target-state design for Azure
Capacity Reservation Groups (CRGs), the CPO automation that pre-registers Prod subscriptions on
DR-floor / shared CRGs, the supporting research, and the domain-level CRG cost model.

## Repository layout

| Path | Contents |
|------|----------|
| [`docs/architecture/`](docs/architecture/) | **Azure CRG Phase 2 Target-State Architecture** (Draft v0.4) — CRG types and naming (`prod`, `drfloor`/`shared`, `nonprod`), per-geo distribution, DR capacity pattern, sizing, consumer association and RBAC, configuration schema, chargeback, QCE integration, rollout, known gaps (GAP-01–GAP-20) |
| [`docs/design/`](docs/design/) | **GAP-17 Engineering Design — CPO Pre-Registration of Prod Subscriptions on DR-floor CRGs** (Draft v0.3) — Kubernetes CRD `CRGPreRegistration` as the primary interface, REST API as secondary; state machine, reconcile loop, validation rules, audit, configuration, testing and rollout |
| [`docs/research/`](docs/research/) | Azure On-Demand Capacity Reservation / CRG research report and the costing (FinOps) supplement |
| [`docs/diagrams/`](docs/diagrams/) | draw.io diagrams: CRG subscription topology, DR capacity swap, pre-registration state machine (`.drawio` + Mermaid `.mmd`), CPO registration workflow, domain CRG / AKS architecture. `_azure` variants use Azure icons |
| [`cost-model/`](cost-model/) | Scripts and outputs for the domain-level CRG cost model (`azure_crg_cost_model.xlsx`, summary, tie-outs). See [`cost-model/README.md`](cost-model/README.md) |

Each document is provided as Markdown (source of truth) with an exported PDF alongside it.

## Document relationships

```
docs/research/  ──►  docs/architecture/azure_crg_phase2_architecture.md  ◄──  cost-model/
                                   │  (GAP-17)
                                   ▼
                     docs/design/gap17_cpo_drfloor_preregistration_design.md
                                   │
                                   ▼
                           docs/diagrams/
```

## Opening the diagrams

Open any `.drawio` file at <https://app.diagrams.net> (File → Open from → Device) or in the draw.io
desktop app / VS Code extension. The `.mmd` file renders in any Mermaid viewer.

## Regenerating the PDFs

```bash
pandoc docs/architecture/azure_crg_phase2_architecture.md -o docs/architecture/azure_crg_phase2_architecture.pdf \
  --pdf-engine=xelatex --toc -V geometry:margin=2cm -V mainfont="DejaVu Sans" -V monofont="DejaVu Sans Mono" -V fontsize=10pt
```

Use the same command for the other Markdown documents.
