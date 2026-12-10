"""Shared pytest options for deploy/tests.

Tests marked ``integration`` (live Kubernetes API server) or ``azure_live`` (Azure credentials and a sandbox
subscription) are skipped unless the matching flag is passed. The markers are registered in the root
pyproject.toml, so ``--strict-markers`` catches typos.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
# The GAP-17 reference model reads regions from the cost-model catalogue (single source of truth).
_COST_MODEL_SRC = str(REPO / "cost-model" / "src")
if _COST_MODEL_SRC not in sys.path:
    sys.path.insert(0, _COST_MODEL_SRC)

_OPT_IN = {
    "integration": ("--integration", "needs a live Kubernetes API server; pass --integration to run"),
    "azure_live": ("--azure-live", "needs Azure credentials; pass --azure-live to run"),
}


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("acrme", "ACRME opt-in test tiers")
    group.addoption("--integration", action="store_true", default=False, help="run tests marked integration")
    group.addoption("--azure-live", action="store_true", default=False, help="run tests marked azure_live")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for marker, (flag, reason) in _OPT_IN.items():
        if config.getoption(flag):
            continue
        skip = pytest.mark.skip(reason=reason)
        for item in items:
            if marker in item.keywords:
                item.add_marker(skip)
