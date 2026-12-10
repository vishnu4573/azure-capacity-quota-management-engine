# CRG Wave 1 Cost Model

The `acrme-cost-model` Python package builds two outputs from the Azure VM inventory exports and Azure Retail
Prices:

- `output/azure_crg_cost_model.xlsx`: the per-region, per-SKU and per-domain CRG cost model.
- `output/azure_crg_cost_summary.md`: the narrative summary.

| Guide | Audience |
|-------|----------|
| [End-User Guide](docs/end-user-guide.md) | Running the model, changing inputs, reading the outputs |
| [Maintainer's Guide](docs/maintainer-guide.md) | Building, testing, releasing, dependencies, day-2 runbooks |

## Layout

| Path | Purpose |
|------|---------|
| `src/acrme_cost_model/` | Typed package. Each module has one responsibility: `cli`, `inventory`, `hierarchy`, `classifier`, `sizing`, `prices`, `retry`, `workbook_*`, `summary_md`, `logging_utils`, `paths` |
| `scripts/` | Thin compatibility wrappers around the CLI (old script names). `scripts/explore/` holds one-off exploration scripts that are not part of the pipeline |
| `tests/` | pytest suite. It uses synthetic fixtures only; the real-data regression test is skipped when `data/` is absent |
| `data/` | **Input** inventory exports. These are not committed; see [`data/README.md`](data/README.md) |
| `output/` | Generated artefacts: workbook, summary, retail price cache, tie-out JSON |

## Quick start

```bash
cd cost-model
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

acrme-cost-model all --dry-run     # compute and validate everything, write nothing
acrme-cost-model all               # write workbook, tie-outs and summary (uses cached prices)
pytest -q                          # run the test suite
```

Exit codes: `0` ok · `1` unexpected error · `2` input or validation error · `3` retries exhausted.
