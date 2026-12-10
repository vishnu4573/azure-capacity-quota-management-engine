"""Compatibility wrapper for ``acrme-cost-model domain``.

Usage: ``python scripts/add_domain_sheets.py [--dry-run] [--root DIR]``.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from acrme_cost_model.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["domain", *sys.argv[1:]]))
