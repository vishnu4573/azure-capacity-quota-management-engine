"""Run the three pytest tiers against the bootstrapped sandbox and parse their JUnit XML."""

from __future__ import annotations

import os
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Final

from gap17_sandbox.bootstrap import live_env
from gap17_sandbox.context import Context

TIERS: Final = ("offline", "integration", "azure_live")
OQ_LINE: Final = re.compile(r"^(OQ-\d\d) result: (.*)$", re.MULTILINE)
# pytest exit codes: 0 passed, 1 failures, 5 nothing collected (all deselected) - see pytest docs "Exit codes".
_PYTEST_OK: Final = frozenset({0, 5})


@dataclass
class Case:
    classname: str
    name: str
    outcome: str  # passed | failed | error | skipped
    message: str = ""


@dataclass
class TierResult:
    tier: str
    exit_code: int
    command: list[str]
    junit: str
    log: str
    cases: list[Case] = field(default_factory=list)
    oq_lines: dict[str, list[str]] = field(default_factory=dict)
    skipped_reason: str = ""

    @property
    def counts(self) -> dict[str, int]:
        out = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
        for case in self.cases:
            out[case.outcome] = out.get(case.outcome, 0) + 1
        return out

    @property
    def ok(self) -> bool:
        return self.exit_code in _PYTEST_OK and not self.counts["failed"] and not self.counts["error"]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["counts"] = self.counts
        data["ok"] = self.ok
        return data


def tier_command(tier: str, junit: Path) -> list[str]:
    base = [sys.executable, "-m", "pytest", "-rA", f"--junitxml={junit}", "-o", "junit_family=xunit2"]
    if tier == "offline":
        return [*base, "-q", "deploy/tests", "tools/tests", "-m", "not integration and not azure_live"]
    if tier == "integration":
        return [*base, "-s", "deploy/tests", "-m", "integration", "--integration"]
    if tier == "azure_live":
        return [*base, "-s", "deploy/tests/gap17", "-m", "azure_live", "--azure-live"]
    raise ValueError(f"unknown tier {tier}")


def parse_junit(path: Path) -> list[Case]:
    if not path.is_file():
        return []
    # The XML is written by pytest in this run's own directory, not taken from an untrusted source.
    root = ET.parse(path).getroot()  # noqa: S314
    cases: list[Case] = []
    for tc in root.iter("testcase"):
        outcome, message = "passed", ""
        for tag in ("failure", "error", "skipped"):
            child = tc.find(tag)
            if child is not None:
                outcome = "failed" if tag == "failure" else tag
                message = (child.get("message") or "")[:500]
                break
        cases.append(Case(tc.get("classname", ""), tc.get("name", ""), outcome, message))
    return cases


def tier_env(ctx: Context, tier: str) -> dict[str, str]:
    env: dict[str, str] = {}
    if tier in ("integration", "azure_live"):
        env.update(live_env(ctx))
    kubectl_dir = ctx.state.outputs.get("kubectl_dir")
    if tier == "integration" and kubectl_dir:
        env["PATH"] = f"{kubectl_dir}{os.pathsep}{os.environ.get('PATH', '')}"
    return env


def run_tier(ctx: Context, tier: str) -> TierResult:
    out_dir = ctx.run_dir / "tests"
    junit, log_path = out_dir / f"{tier}.junit.xml", out_dir / f"{tier}.log"
    cmd = tier_command(tier, junit)
    if tier == "integration" and not ctx.cfg.kubernetes.enabled:
        return TierResult(tier, 0, cmd, str(junit), str(log_path), skipped_reason="kubernetes.enabled = false")
    if tier == "integration" and "kind_cluster" not in {r.kind for r in ctx.state.live_resources()}:
        return TierResult(tier, 0, cmd, str(junit), str(log_path), skipped_reason="no kind cluster in this run")
    if tier == "azure_live" and "capacity_reservation_group" not in {r.kind for r in ctx.state.live_resources()}:
        return TierResult(tier, 0, cmd, str(junit), str(log_path), skipped_reason="no sandbox CRG in this run")
    ctx.log.info("tests.tier.start", tier=tier, command=" ".join(cmd))
    proc = ctx.proc.run(cmd, env=tier_env(ctx, tier), timeout=3600)
    log_path.write_text(proc.stdout + "\n--- stderr ---\n" + proc.stderr, "utf-8")
    lines: dict[str, list[str]] = {}
    for oq, text in OQ_LINE.findall(proc.stdout):
        lines.setdefault(oq, []).append(text.strip())
    result = TierResult(tier, proc.returncode, cmd, str(junit), str(log_path), parse_junit(junit), lines)
    ctx.log.info("tests.tier.done", tier=tier, exit=proc.returncode, counts=result.counts)
    return result


def run_tests(ctx: Context, tiers: tuple[str, ...] = TIERS) -> list[TierResult]:
    ctx.state.set_phase("test", "running")
    results = [run_tier(ctx, t) for t in tiers]
    ctx.state.probes["tiers"] = [r.to_dict() for r in results]
    ctx.state.set_phase("test", "passed" if all(r.ok for r in results) else "failed")
    return results


def load_results(ctx: Context) -> list[TierResult]:
    """Rebuild tier results from state (used by a standalone ``report``)."""
    out: list[TierResult] = []
    for raw in ctx.state.probes.get("tiers", []):
        data = {k: v for k, v in raw.items() if k not in ("counts", "ok")}
        data["cases"] = [Case(**c) for c in data.get("cases", [])]
        out.append(TierResult(**data))
    return out
