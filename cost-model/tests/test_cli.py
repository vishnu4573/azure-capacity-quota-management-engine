"""End-to-end CLI tests on synthetic inputs, plus an opt-in regression test on the real (uncommitted) data."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from openpyxl import load_workbook

from acrme_cost_model.cli import EXIT_INPUT, EXIT_OK, main
from acrme_cost_model.workbook_domain import DOMAIN_SHEETS
from tests.conftest import COST_MODEL_DIR

OUTPUTS = ("azure_crg_cost_model.xlsx", "model_tieouts.json", "domain_tieouts.json", "azure_crg_cost_summary.md")


def _snapshot(root: Path) -> dict[str, float]:
    return {p.name: p.stat().st_mtime for p in (root / "output").iterdir()}


def test_all_end_to_end(synthetic_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["all", "--root", str(synthetic_root), "--correlation-id", "e2e"]) == EXIT_OK
    for name in OUTPUTS:
        assert (synthetic_root / "output" / name).is_file(), name
    assert not list((synthetic_root / "output").glob("*.tmp*"))
    wb = load_workbook(synthetic_root / "output" / "azure_crg_cost_model.xlsx")
    for sheet in DOMAIN_SHEETS:
        assert sheet in wb.sheetnames
    base = json.loads((synthetic_root / "output" / "model_tieouts.json").read_text("utf-8"))
    assert base
    summary = (synthetic_root / "output" / "azure_crg_cost_summary.md").read_text("utf-8")
    assert summary.startswith("# Azure Capacity Reservation Group (CRG)")
    assert '"correlation_id": "e2e"' in capsys.readouterr().err


def test_steps_are_idempotent(synthetic_root: Path) -> None:
    assert main(["all", "--root", str(synthetic_root)]) == EXIT_OK
    first = {n: (synthetic_root / "output" / n).read_bytes() for n in OUTPUTS if n.endswith((".json", ".md"))}
    assert main(["all", "--root", str(synthetic_root)]) == EXIT_OK
    second = {n: (synthetic_root / "output" / n).read_bytes() for n in first}
    assert first == second


def test_individual_steps_match_all(synthetic_root: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    other = tmp_path_factory.mktemp("steps")
    shutil.copytree(synthetic_root, other, dirs_exist_ok=True)
    assert main(["all", "--root", str(synthetic_root)]) == EXIT_OK
    for step in ("build", "domain", "summary", "summary-domain"):
        assert main([step, "--root", str(other)]) == EXIT_OK, step
    for name in ("model_tieouts.json", "domain_tieouts.json", "azure_crg_cost_summary.md"):
        assert (synthetic_root / "output" / name).read_bytes() == (other / "output" / name).read_bytes(), name


def test_dry_run_writes_nothing(synthetic_root: Path) -> None:
    before = _snapshot(synthetic_root)
    assert main(["all", "--root", str(synthetic_root), "--dry-run"]) == EXIT_OK
    assert _snapshot(synthetic_root) == before


def test_missing_input_exits_2(tmp_path: Path) -> None:
    assert main(["build", "--root", str(tmp_path)]) == EXIT_INPUT


def test_invalid_assumption_exits_2(synthetic_root: Path) -> None:
    assert main(["build", "--root", str(synthetic_root), "--drfloor-multiplier", "-1"]) == EXIT_INPUT


def test_classifier_report(synthetic_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["classifier-report", "--root", str(synthetic_root)]) == EXIT_OK
    report = json.loads(capsys.readouterr().out)
    assert report["subscriptions"] == 5
    assert report["by_method"]["defaulted"] == 1


@pytest.mark.skipif(
    not (COST_MODEL_DIR / "data" / "azure-vm-sku-by-subscription.csv").is_file(),
    reason="real inventory export is not committed; regression runs only where it is present",
)
def test_regression_against_committed_outputs(tmp_path: Path) -> None:
    shutil.copytree(COST_MODEL_DIR / "data", tmp_path / "data")
    shutil.copytree(COST_MODEL_DIR / "output", tmp_path / "output")
    assert main(["all", "--root", str(tmp_path)]) == EXIT_OK
    for name in ("model_tieouts.json", "domain_tieouts.json", "azure_crg_cost_summary.md"):
        expected = (COST_MODEL_DIR / "output" / name).read_bytes()
        assert (tmp_path / "output" / name).read_bytes() == expected, name
