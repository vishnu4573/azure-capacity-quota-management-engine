# CRG Domain Cost Model

Builds `output/azure_crg_cost_model.xlsx` (per-region / per-SKU / per-domain CRG cost model) and
`output/azure_crg_cost_summary.md` from the Azure VM inventory exports and Azure Retail Prices.

## Layout

| Path | Purpose |
|------|---------|
| `scripts/` | Python scripts (see run order below) |
| `data/` | **Input** inventory exports — not committed (see [`data/README.md`](data/README.md)) |
| `output/` | Generated artefacts: cost model workbook, summary, retail price cache, tie-out JSON |

All scripts resolve paths from the `cost-model/` directory. Override with
`ACRME_COST_MODEL_DIR=/path/to/dir` (the directory must contain `data/` and `output/`).

## Requirements

Python 3.10+, `pandas`, `openpyxl`.

```bash
pip install pandas openpyxl
```

## Run order

```bash
cd cost-model/scripts
python3 fetch_azure_prices.py      # optional: refresh output/azure_retail_prices.json from the Azure Retail Prices API
python3 build_crg_cost_model.py    # builds output/azure_crg_cost_model.xlsx + output/model_tieouts.json
python3 add_domain_sheets.py       # adds per-domain sheets + output/domain_tieouts.json
python3 write_summary_md.py        # writes output/azure_crg_cost_summary.md
python3 update_summary_md.py       # adds the domain split to the summary
```

`test_domain_classifier.py` checks the subscription → domain-group classifier against the
management-group hierarchy. `explore_*.py` are one-off inventory exploration scripts.

Re-running `build_crg_cost_model.py` and `add_domain_sheets.py` against the original inputs
reproduces the committed tie-out JSON files exactly.
