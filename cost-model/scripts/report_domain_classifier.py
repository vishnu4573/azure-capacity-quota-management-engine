"""Compatibility wrapper for ``acrme-cost-model classifier-report``.

Usage: ``python scripts/report_domain_classifier.py [--root DIR]``.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from acrme_cost_model.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["classifier-report", *sys.argv[1:]]))
