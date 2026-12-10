"""Compatibility wrapper for ``acrme-cost-model prices``.

Usage: ``python scripts/fetch_azure_prices.py [--dry-run] [--root DIR]``.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from acrme_cost_model.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["prices", *sys.argv[1:]]))
