# Exploration scripts (archived)

One-off, read-only scripts used during the December 2026 inventory analysis. They print findings to
stdout and write nothing. They are kept for traceability of the numbers quoted in the cost summary
narrative and are **not** part of the supported tooling:

- excluded from `ruff` and `mypy` (see `cost-model/pyproject.toml`);
- not covered by the binding-rule audit beyond Rule 8 (no secrets) and Rule 9 (read-only, safe to re-run).

Use `acrme-cost-model classifier-report` for the supported classification report.

```bash
cd cost-model
python scripts/explore/explore_inventory.py
```
