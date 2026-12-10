# Cost Model: Maintainer's Guide

This guide covers building, testing, configuring, releasing and operating the `acrme-cost-model` package. For
running the model, see the [End-User Guide](end-user-guide.md).

## 1. Architecture

```text
inventory CSV ─► inventory.load_inventory ─┐
hierarchy TXT ─► hierarchy.parse_hierarchy_file ─► classifier.classify_subscription ─┤
prices JSON  ◄── prices.fetch_all_prices (retry.with_retry) │
                                            ▼
                          sizing (reserve, dr_reserved, monthly_cost)
                                            ▼
          workbook_base.compute_base_model / workbook_domain.compute_domain_model
                 │                                   │
     render_*_workbook / sheets (Excel formulas)   *_tieouts (independent Python totals)
                 ▼                                   ▼
        azure_crg_cost_model.xlsx         model_tieouts.json / domain_tieouts.json
                                            ▼
                                summary_md ► azure_crg_cost_summary.md
```

| Module | Single responsibility |
|--------|-----------------------|
| `cli.py` | Argument parsing, command dispatch, mapping exceptions to exit codes, atomic writes |
| `paths.py` | Resolve the root (`--root`, `$ACRME_COST_MODEL_DIR`, or the package's parent) and check that inputs exist |
| `inventory.py` | Load and schema-check the inventory CSV (`InputSchemaError`) |
| `hierarchy.py` / `classifier.py` | Parse the management-group tree; classify subscriptions into domain groups |
| `catalogue.py` | Region catalogue, DR pairs (`DR_BACKS`), Wave 1 SKUs, the domain list. **The single source for catalogue facts.** |
| `sizing.py` | Reservation and cost arithmetic (`SizingAssumptions`, `reserve`, `dr_reserved`) |
| `prices.py` / `retry.py` | Azure Retail Prices client; bounded exponential backoff with full jitter |
| `workbook_base.py` / `workbook_domain.py` / `styles.py` | Render the Excel sheets and compute the tie-outs |
| `summary_md.py` | Render the Markdown summary |
| `logging_utils.py` | JSON-lines logger with a correlation ID and secret/PII redaction |

**Invariant.** Every workbook total is computed twice: once as an Excel formula and once in Python (the
tie-outs). Any change to a formula must be mirrored in `sizing.py` or `*_tieouts`, and the reverse is also
true. The real-data regression test checks the committed JSON against a fresh computation.

## 2. Build and local setup

```bash
cd cost-model
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
```

Dependencies are declared with bounded ranges in `pyproject.toml` (Rule 11):

| Package | Range | Why |
|---------|-------|-----|
| `pandas` | `>=2.2,<4` | CSV loading and grouping |
| `openpyxl` | `>=3.1,<3.2` | Workbook rendering. The upper bound is held at the minor version because styling APIs change between minors |
| `pytest`, `mypy`, `ruff`, `pandas-stubs`, `types-openpyxl` | see `pyproject.toml` | Dev only |

The package supports Python 3.11–3.13. It needs no credentials: the Azure Retail Prices API is public and
unauthenticated.

## 3. Verification (run before every commit)

```bash
ruff check src scripts tests && ruff format --check src scripts tests
mypy                       # strict, configured in pyproject.toml
mypy --strict tests
pytest -q                  # synthetic fixtures; the real-data regression runs only when data/ is present
```

CI runs the same commands (`.github/workflows/ci.yml`).

| Test file | Covers |
|-----------|--------|
| `tests/test_domain_logic.py` | Catalogue integrity, classifier rules, sizing arithmetic (including the ROUNDUP float-noise guard), price selection |
| `tests/test_resilience.py` | Retry policy bounds, full jitter, Retry-After parsing and capping, non-retryable errors, retry exhaustion, price filtering and pagination, log redaction, correlation IDs, missing-input messages |
| `tests/test_cli.py` | `all` end to end on a synthetic root, idempotent re-runs, individual steps equal to `all`, `--dry-run` writes nothing, exit code 2 for missing input and invalid assumptions, `classifier-report`, and the real-data regression (skipped without `data/`) |

## 4. Configuration

| Setting | Where | Default |
|---------|-------|---------|
| Root directory | `--root` or `$ACRME_COST_MODEL_DIR` | `cost-model/` |
| Sizing multipliers | `--prod-headroom`, `--drfloor-multiplier`, `--nonprod-headroom` | 1.20 / 1.00 / 1.10 |
| Hours per month | `SizingAssumptions.hours_per_month` | 730 |
| Retry policy | `retry.RetryPolicy` | 6 attempts, 1 s base, 60 s cap, full jitter. Retries 408, 429, 500, 502, 503 and 504, and honours a capped `Retry-After` |
| Prices endpoint | `prices.API_BASE` / `API_VERSION` | `https://prices.azure.com/api/retail/prices`, `2023-01-01-preview` |

**Hard-coded narrative to review when the data changes.** `summary_md.py` contains three hand-written
constants: `_ZERO_W1_IMPACT` (per-region notes for regions with no Wave 1 VMs), `_OUT_OF_CATALOGUE` (notes
for regions outside the catalogue) and `_DATA_QUALITY_BULLETS`. They describe the current inventory. After new
exports arrive, read section 4 of the regenerated summary and update these constants if the facts changed.

## 5. Day-2 runbooks

### 5.1 New inventory exports arrived

1. Copy the files into `data/`. Never `git add` them; `.gitignore` already excludes them.
2. `acrme-cost-model all --dry-run`. It must exit `0`. Exit `2` names the missing file or bad column.
3. `acrme-cost-model classifier-report`. Compare the `defaulted` and `fuzzy` counts in `by_method` with the
   previous run. If new subscriptions fell through to `defaulted`, add aliases to `classifier.py`, with a test.
4. `acrme-cost-model all`, then `git diff --stat output/`, then review section 4 of the summary (§4 above).
5. Commit `output/` on a feature branch and open a PR.

### 5.2 Refresh retail prices

The Azure Retail Prices API is a public, unauthenticated HTTPS endpoint, so the CLI calls it directly.
**Rule 2 scope:** when an engineer or AI agent refreshes or inspects prices interactively, use the Azure MCP
`pricing` tool. The CLI path is for reproducible batch runs and CI.

```bash
acrme-cost-model prices --dry-run     # lists every price that would change; exits 2 if a catalogue region has no price
acrme-cost-model prices
acrme-cost-model all
```

Exit `3` means the API still failed after six attempts. The cache is untouched; re-run later.

### 5.3 A catalogue change (new region, DR pair, SKU or domain)

1. Edit `catalogue.py` only. Every module reads from it.
2. If you add a domain, also update the `domainGroup` enum in
   `deploy/crds/crgpreregistrations.capacity.acrme.io.yaml`. `deploy/tests/test_crds.py` fails if the two
   differ.
3. Run `pytest -q`, then `acrme-cost-model all`, and review the diff.

### 5.4 Rollback

| What | How |
|------|-----|
| A bad generated output | `git checkout -- output/` (writes are atomic, so files are never half-written) |
| A bad code change | `git revert <sha>` on a branch, then open a PR |
| A bad price refresh | `git checkout -- output/azure_retail_prices.json && acrme-cost-model all` |

### 5.5 Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| Exit 2, `InputMissingError` | A file is absent from `data/` or `output/` | Add the file, or run the producing command first (`domain` needs `build`'s workbook) |
| Exit 2, `InputSchemaError` | The CSV columns changed | Update `inventory.REQUIRED_COLUMNS` and the loader, with a test |
| Exit 2, `prices.incomplete` | The API returned no Linux PAYG price for a catalogue region | Check the SKU/region in the Azure MCP `pricing` tool; adjust `PRICED_SKUS` or the catalogue |
| Tie-out JSON differs but the inputs didn't change | A formula/Python mismatch was introduced | Run `pytest -q`; the regression test pinpoints the key |

## 6. Logging

`logging_utils` writes one JSON object per line to stderr, with `ts`, `level`, `logger`, `event` and
`correlation_id`, plus event fields. Keys that match secret or PII patterns (token, password, secret, key,
email, …) are replaced with `***REDACTED***`. Pass `--correlation-id` from the calling pipeline to join logs
across systems.
