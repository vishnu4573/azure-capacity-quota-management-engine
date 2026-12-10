"""Filesystem layout of the cost model (inputs in data/, generated artefacts in output/)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final

ENV_ROOT: Final[str] = "ACRME_COST_MODEL_DIR"
_DEFAULT_ROOT: Final[Path] = Path(__file__).resolve().parents[2]


class InputMissingError(FileNotFoundError):
    """A required input file is absent."""


@dataclass(frozen=True, slots=True)
class CostModelPaths:
    """Resolved paths for one cost-model working directory."""

    root: Path

    @classmethod
    def resolve(cls, root: str | Path | None = None) -> CostModelPaths:
        """Resolve from ``root``, else ``$ACRME_COST_MODEL_DIR``, else the ``cost-model/`` directory."""
        chosen = root if root is not None else os.environ.get(ENV_ROOT)
        return cls(Path(chosen).resolve() if chosen else _DEFAULT_ROOT)

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def output(self) -> Path:
        return self.root / "output"

    @property
    def by_subscription_csv(self) -> Path:
        return self.data / "azure-vm-sku-by-subscription.csv"

    @property
    def inventory_csv(self) -> Path:
        return self.data / "azure-vm-sku-inventory.csv"

    @property
    def hierarchy_txt(self) -> Path:
        return self.data / "azure-management-group-hierarchy.txt"

    @property
    def prices_json(self) -> Path:
        return self.output / "azure_retail_prices.json"

    @property
    def workbook(self) -> Path:
        return self.output / "azure_crg_cost_model.xlsx"

    @property
    def model_tieouts(self) -> Path:
        return self.output / "model_tieouts.json"

    @property
    def domain_tieouts(self) -> Path:
        return self.output / "domain_tieouts.json"

    @property
    def summary_md(self) -> Path:
        return self.output / "azure_crg_cost_summary.md"

    def require(self, *paths: Path) -> None:
        """Raise InputMissingError naming every missing path."""
        missing = [str(p) for p in paths if not p.is_file()]
        if missing:
            raise InputMissingError("missing required input(s): " + ", ".join(missing))
