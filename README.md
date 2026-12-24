# azure-capacity-quota-management-engine

Work on the Azure Capacity and Quota Management engine (ACRME): the target-state design for Azure
Capacity Reservation Groups (CRGs), the CPO automation that pre-registers Prod subscriptions on
DR-floor / shared CRGs, the supporting research, and the domain-level CRG cost model.

## Repository layout

| Path | Contents |
|------|----------|
| [`docs/architecture/`](docs/architecture/) | **Azure CRG Phase 2 Target-State Architecture** (Draft v0.4) — CRG types and naming (`prod`, `drfloor`/`shared`, `nonprod`), per-geo distribution, DR capacity pattern, sizing, consumer association and RBAC, configuration schema, chargeback, QCE integration, rollout, known gaps (GAP-01–GAP-20) |
| [`docs/analysis/`](docs/analysis/) | Focused architecture analyses, starting with CRG Sharing + AKS + NAP compatibility while preserving the subscription and domain-group model |
| [`docs/design/`](docs/design/) | **GAP-17 Engineering Design — CPO Pre-Registration of Prod Subscriptions on DR-floor CRGs** (Draft v0.4) — Kubernetes CRD `CRGPreRegistration` as the primary interface, REST API as secondary; state machine, reconcile loop, validation rules, audit, configuration, testing and rollout |
| [`docs/research/`](docs/research/) | Azure On-Demand Capacity Reservation / CRG research report and the costing (FinOps) supplement |
| [`docs/diagrams/`](docs/diagrams/) | draw.io diagrams and Mermaid `.mmd` views: the disaster recovery reference model, CRG subscription topology, DR capacity swap, pre-registration state machine, CPO registration workflow, and domain CRG / AKS architecture. `_azure` / Azure-icon variants retain their source Azure SVG icons |
| [`cost-model/`](cost-model/) | Scripts and outputs for the domain-level CRG cost model (`azure_crg_cost_model.xlsx`, summary, tie-outs). See [`cost-model/README.md`](cost-model/README.md) |

Each document is provided as Markdown (source of truth) with an exported PDF alongside it.

## Document relationships

```
docs/research/  ──►  docs/architecture/azure_crg_phase2_architecture.md  ◄──  cost-model/
                                    ├──►  docs/analysis/
                                    │
                                    └──►  docs/design/gap17_cpo_drfloor_preregistration_design.md
                                                  │  (GAP-17)
                                                  ▼
                                             docs/diagrams/
```

## Opening the diagrams

Open any `.drawio` file at <https://app.diagrams.net> (File → Open from → Device) or in the draw.io
desktop app / VS Code extension. Every diagram now also has a `.mmd` source that renders in the
[documentation site](docs/diagrams/index.md) or any Mermaid 11.3+-compatible Markdown viewer. Azure variants use
Mermaid image nodes pointing at the same Azure SVG sources embedded in their draw.io files.

## Regenerating the PDFs

```bash
pandoc docs/architecture/azure_crg_phase2_architecture.md -o docs/architecture/azure_crg_phase2_architecture.pdf \
  --pdf-engine=xelatex --toc -V geometry:margin=2cm -V mainfont="DejaVu Sans" -V monofont="DejaVu Sans Mono" -V fontsize=10pt
```

Use the same command for the other Markdown documents.

## Local documentation site

The repository's Markdown is presented as a local [Zensical](https://zensical.org) site. `tools/docs_site.py`
stages the curated pages listed in its `SOURCES` into `.docs-build/` and runs Zensical. Nothing is published.
The desktop site uses the Standard collapsible layout by default, with independently hideable navigation and
table-of-contents sidebars plus persisted Wide, Focus, and Navigation-Free reading modes.

```bash
python3 -m venv .venv-docs
.venv-docs/bin/python -m pip install -r requirements-docs.txt   # zensical==0.1.6
.venv-docs/bin/python tools/docs_site.py build                  # strict build into site/
.venv-docs/bin/python tools/docs_site.py serve                  # http://127.0.0.1:8000
```

See [docs/zensical-local-setup.md](docs/zensical-local-setup.md) and
[docs/zensical-page-management.md](docs/zensical-page-management.md).
