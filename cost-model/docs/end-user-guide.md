# Cost Model: End-User Guide

This guide is for capacity planners and reviewers who run the CRG Wave 1 cost model, change its inputs, or read
its outputs. To build, test or change the code, see the [Maintainer's Guide](maintainer-guide.md).

## 1. What it produces

| Output | Contents |
|--------|----------|
| `output/azure_crg_cost_model.xlsx` | 12 sheets: `Summary`, `Estate`, `CRG Sizing`, `CRG Pricing`, `DR Pairs`, `Wave1 SKUs`, `GPU Excluded` (pooled regional model), plus `Domain Summary`, `CRG Catalogue`, `Domain Mapping`, `Domain CRG Sizing`, `Domain CRG Pricing` (domain split). Cells are live Excel formulas, so editing an input cell on `Summary` recalculates the workbook. |
| `output/model_tieouts.json` | Totals computed independently in Python (reserved slots, monthly and annual cost per bucket). The workbook formulas must agree with them. |
| `output/domain_tieouts.json` | Domain-split totals: CRG counts, mapped subscriptions, classification method counts, per-domain cost. |
| `output/azure_crg_cost_summary.md` | The narrative summary (sections 1–5). |
| `output/azure_retail_prices.json` | Cached Linux pay-as-you-go hourly USD prices per SKU and region. |

## 2. Before you start

1. Install Python 3.11–3.13.
2. Get the three inventory exports and place them in `cost-model/data/`, as described in
   [`data/README.md`](../data/README.md). They contain internal estate data and are **never committed**.
3. Install the package:

```bash
cd cost-model
python3 -m venv .venv && . .venv/bin/activate
pip install -e .
acrme-cost-model --version
```

## 3. Commands

```text
acrme-cost-model [global options] <command>
```

| Command | What it does | Network |
|---------|--------------|---------|
| `all` | Runs `build`, then `domain`, then `summary`, then `summary-domain` in one pass, using the cached prices | No |
| `build` | Builds the 7 pooled sheets and `model_tieouts.json` | No |
| `domain` | Adds or replaces the 5 domain sheets and writes `domain_tieouts.json` (needs the workbook from `build`) | No |
| `summary` | Writes sections 1–4 of the summary (overwrites the file) | No |
| `summary-domain` | Adds or replaces section 5 of the summary | No |
| `prices` | Refreshes `azure_retail_prices.json` from the public Azure Retail Prices API | Yes |
| `classifier-report` | Read-only JSON report of subscription-to-domain classification coverage | No |

| Global option | Default | Meaning |
|---------------|---------|---------|
| `--dry-run` | off | Compute and validate everything and print the result, but write no file |
| `--root DIR` | `$ACRME_COST_MODEL_DIR` or `cost-model/` | Directory containing `data/` and `output/` |
| `--prod-headroom` | `1.20` | Prod reservation multiplier (model input) |
| `--drfloor-multiplier` | `1.00` | DR-floor slots as a multiple of paired Prod (model input) |
| `--nonprod-headroom` | `1.10` | NonProd reservation multiplier (model input) |
| `--log-level` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `--correlation-id` | new UUID | Stamped on every log line so a run can be traced |

> The three multipliers are **scenario inputs, not policy**. The Phase 2 architecture deliberately states no
> fixed DR percentage. The defaults reproduce the committed model. Reserved slots per SKU are
> `ROUNDUP(current × multiplier)`, and zero stays zero.

## 4. Worked examples

**Preview a full run without touching any file:**

```bash
acrme-cost-model all --dry-run > /tmp/preview.json
python3 -c "import json; t=json.load(open('/tmp/preview.json'))['model_tieouts']; print(t['tot_all_res'], round(t['tot_all_cost'], 2))"
```

**Regenerate every committed output after new inventory exports arrive:**

```bash
acrme-cost-model all
git diff --stat output/            # review what changed before committing
```

**Model a scenario (DR-floor at 0.5× paired Prod) in a scratch copy, so the committed outputs stay untouched:**

```bash
mkdir -p /tmp/scenario && cp -r data output /tmp/scenario/
acrme-cost-model all --root /tmp/scenario --drfloor-multiplier 0.5
```

**Refresh prices, preview first.** The dry run lists every price that would change:

```bash
acrme-cost-model prices --dry-run | python3 -c "import json,sys; d=json.load(sys.stdin); print(len(d['changed_prices']), 'prices would change')"
acrme-cost-model prices && acrme-cost-model all
```

**Check classifier coverage:**

```bash
acrme-cost-model classifier-report
```

The old script names still work, for example `python scripts/build_crg_cost_model.py --dry-run`. They call
the same CLI.

## 5. Reading the logs and exit codes

Logs go to stderr as one JSON object per line. Command results (tie-outs, reports, dry-run previews) go to
stdout, so you can pipe them.

```json
{"ts": "2026-12-10T11:09:46.777850+00:00", "level": "INFO", "logger": "acrme.cost_model", "event": "command.start", "correlation_id": "demo-1", "command": "summary", "dry_run": true, "root": "…/cost-model"}
```

| Exit code | Meaning | What to do |
|-----------|---------|------------|
| `0` | Success | — |
| `1` | Unexpected error | Re-run with `--log-level DEBUG` and raise an issue with the correlation ID |
| `2` | Input or validation error: a missing input file, a wrong CSV schema, an invalid multiplier, or prices missing for a catalogue region | Fix the input named in the `command.input_error` log line |
| `3` | The Azure Retail Prices API still failed after all retries | Wait and re-run `prices`; the cached prices are unchanged |

## 6. Undoing a run

Every write is atomic: each file is written to a temporary file and renamed into place, so a failed run never
leaves a half-written file. To discard a run's output, restore the committed versions:

```bash
git checkout -- output/
```
