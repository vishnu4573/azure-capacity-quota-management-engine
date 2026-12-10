"""Compatibility wrapper for ``acrme-cost-model summary-domain``.

Usage: ``python scripts/update_summary_md.py [--dry-run] [--root DIR]``.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from acrme_cost_model.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["summary-domain", *sys.argv[1:]]))
