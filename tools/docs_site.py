#!/usr/bin/env python3
"""Stage the curated ACRME documentation and build or serve it with Zensical.

Markdown sources stay in their usual repository folders. This wrapper copies only the
approved pages and assets listed in ``SOURCES`` into ``.docs-build/`` (preserving their
repository-relative paths), copies ``docs/index.md`` as the site home page, rewrites
relative links so they resolve inside the staged tree, and turns links to approved
repository-only files (``REPO_LINKS``) into GitHub URLs. Any other relative link that
would not resolve aborts the run, so the site never ships a broken link.

Exit codes: 0 success, 1 unexpected error, 2 validation error (missing source, broken
link, bad arguments), 3 Zensical failed.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import shutil
import subprocess
import sys
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Final

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
STAGING_DIR_NAME: Final = ".docs-build"
CONFIG_FILE: Final = "zensical.toml"
REPO_URL: Final = "https://github.com/vishnu4573/azure-capacity-quota-management-engine"
REPO_BRANCH: Final = "main"
HOME_SOURCE: Final = "docs/index.md"
HOME_TARGET: Final = "index.md"

EXIT_OK: Final = 0
EXIT_UNEXPECTED: Final = 1
EXIT_VALIDATION: Final = 2
EXIT_ZENSICAL: Final = 3

# Pages and assets copied into the build, relative to the repository root. Keep the
# order aligned with ``nav`` in zensical.toml. Never list credentials, deployment YAML,
# raw inventory data (cost-model/data/) or contributor-only pages here.
SOURCES: Final[tuple[str, ...]] = (
    # Site-wide collapsible layout
    "docs/assets/stylesheets/collapsible-layout.css",
    "docs/assets/javascripts/collapsible-layout.js",
    # Architecture
    "docs/architecture/azure_crg_phase2_architecture.md",
    "docs/architecture/azure_crg_phase2_architecture.pdf",
    # Focused analysis
    "docs/analysis/crg_sharing_aks_nap_compatibility.md",
    # GAP-17 pre-registration
    "docs/design/gap17_cpo_drfloor_preregistration_design.md",
    "docs/design/gap17_cpo_drfloor_preregistration_design.pdf",
    "docs/design/gap17-end-user-guide.md",
    "docs/design/gap17-maintainer-guide.md",
    "deploy/README.md",
    "docs/design/gap17-sandbox-end-user-guide.md",
    "docs/design/gap17-sandbox-maintainer-guide.md",
    "docs/design/gap17-sandbox-landing-zone-end-user-guide.md",
    "docs/design/gap17-sandbox-landing-zone-maintainer-guide.md",
    # Cost model
    "cost-model/README.md",
    "cost-model/docs/end-user-guide.md",
    "cost-model/docs/maintainer-guide.md",
    "cost-model/output/azure_crg_cost_summary.md",
    # Research
    "docs/research/azure_capacity_reservation_research.md",
    "docs/research/azure_capacity_reservation_research.pdf",
    "docs/research/azure_capacity_reservation_costing_supplement.md",
    "docs/research/azure_capacity_reservation_costing_supplement.pdf",
    # Diagrams (Mermaid sources render in the site; draw.io files are editable downloads)
    "docs/diagrams/index.md",
    "docs/diagrams/diagram1_crg_topology.drawio",
    "docs/diagrams/diagram1_crg_topology.mmd",
    "docs/diagrams/diagram1_crg_topology_azure.drawio",
    "docs/diagrams/diagram1_crg_topology_azure.mmd",
    "docs/diagrams/diagram2_dr_capacity_swap.drawio",
    "docs/diagrams/diagram2_dr_capacity_swap.mmd",
    "docs/diagrams/diagram2_dr_capacity_swap_azure.drawio",
    "docs/diagrams/diagram2_dr_capacity_swap_azure.mmd",
    "docs/diagrams/diagram7_disaster_recovery_reference_model.mmd",
    "docs/diagrams/diagram3_preregistration_state_machine.drawio",
    "docs/diagrams/diagram3_preregistration_state_machine.mmd",
    "docs/diagrams/diagram4_cpo_registration_workflow.drawio",
    "docs/diagrams/diagram4_cpo_registration_workflow.mmd",
    "docs/diagrams/diagram4_cpo_workflow_azure.drawio",
    "docs/diagrams/diagram4_cpo_workflow_azure.mmd",
    "docs/diagrams/diagram5_domain_crg_aks_architecture.drawio",
    "docs/diagrams/diagram5_domain_crg_aks_architecture.mmd",
    "docs/diagrams/diagram6_azure_icons_architecture.drawio",
    "docs/diagrams/diagram6_azure_icons_architecture.mmd",
    # Contributing
    "docs/zensical-local-setup.md",
    "docs/binding-rules-audit.md",
)

# Repository files and folders that pages may link to but that stay out of the site.
# Links to these (or to anything below a listed folder) become GitHub URLs in the
# staged copy. Paths are relative to the repository root.
REPO_LINKS: Final[tuple[str, ...]] = (
    "README.md",
    "requirements-dev.txt",
    "requirements-docs.txt",
    "requirements-sandbox.txt",
    "zensical.toml",
    "tools",
    "deploy/crds",
    "deploy/kopf",
    "deploy/rbac",
    "deploy/samples",
    "deploy/sandbox",
    "deploy/tests",
    "docs/README.md",
    "docs/zensical-page-management.md",
    "docs/architecture",
    "docs/design",
    "docs/research",
    "docs/diagrams",
    "cost-model",
    "ci",
)

_FENCE_RE: Final = re.compile(r"^\s*(```|~~~)")
_LINK_RE: Final = re.compile(r"(!?\[[^\]\n]*\]\()([^)\s]+)((?:\s+\"[^\"]*\")?\))")
_INCLUDE_MERMAID_RE: Final = re.compile(r"^<!--\s*include-mermaid:\s*(\S+\.mmd)\s*-->\s*$")

LOGGER: Final = logging.getLogger("acrme.docs_site")


class DocsSiteError(Exception):
    """Validation failure that should end the run with ``EXIT_VALIDATION``."""


class _JsonFormatter(logging.Formatter):
    """One JSON object per line with the run's correlation ID."""

    def __init__(self, correlation_id: str) -> None:
        super().__init__()
        self._correlation_id = correlation_id

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
            "correlationId": self._correlation_id,
        }
        extra = getattr(record, "fields", None)
        if isinstance(extra, dict):
            payload.update(extra)
        return json.dumps(payload, default=str)


def configure_logging(correlation_id: str, level: int = logging.INFO) -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_JsonFormatter(correlation_id))
    LOGGER.handlers[:] = [handler]
    LOGGER.setLevel(level)
    LOGGER.propagate = False


def _log(event: str, level: int = logging.INFO, **fields: object) -> None:
    LOGGER.log(level, event, extra={"fields": fields})


@dataclass(frozen=True)
class StagePlan:
    """What staging would write: ``copies`` maps staged path -> source path."""

    copies: dict[str, str]
    broken_links: list[str] = field(default_factory=list)


def staged_path(source: str) -> str:
    return HOME_TARGET if source == HOME_SOURCE else source


def _is_external(target: str) -> bool:
    return target.startswith(("http://", "https://", "mailto:", "#", "/")) or ":" in target.split("/")[0]


def _repo_link_url(repo_path: str, root: Path) -> str | None:
    """GitHub URL for an approved repository-only path, else ``None``."""
    for allowed in REPO_LINKS:
        if repo_path == allowed or repo_path.startswith(allowed + "/"):
            kind = "tree" if (root / repo_path).is_dir() else "blob"
            return f"{REPO_URL}/{kind}/{REPO_BRANCH}/{repo_path}"
    return None


def _normalise(path: PurePosixPath) -> str | None:
    parts: list[str] = []
    for part in path.parts:
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(part)
    return "/".join(parts)


def rewrite_link(target: str, source: str, staged: set[str], root: Path) -> str | None:
    """Return the staged-tree link for ``target`` found in ``source``, or ``None`` if broken."""
    if _is_external(target):
        return target
    path_part, sep, anchor = target.partition("#")
    if not path_part:
        return target
    repo_path = _normalise(PurePosixPath(source).parent / path_part)
    if repo_path is None:
        return None
    if repo_path in staged:
        here = PurePosixPath(staged_path(source)).parent
        there = PurePosixPath(staged_path(repo_path))
        rel = _relative(there, here)
        return rel + (sep + anchor if sep else "")
    if (root / repo_path).exists():
        url = _repo_link_url(repo_path, root)
        if url is not None:
            return url + (sep + anchor if sep else "")
    return None


def _relative(target: PurePosixPath, start: PurePosixPath) -> str:
    t_parts, s_parts = list(target.parts), [p for p in start.parts if p != "."]
    common = 0
    while common < min(len(t_parts), len(s_parts)) and t_parts[common] == s_parts[common]:
        common += 1
    return "/".join([".."] * (len(s_parts) - common) + t_parts[common:])


def transform_markdown(text: str, source: str, staged: set[str], root: Path) -> tuple[str, list[str]]:
    """Rewrite links outside code fences and expand ``include-mermaid`` markers."""
    out: list[str] = []
    broken: list[str] = []
    in_fence = False
    for line in text.splitlines(keepends=True):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            out.append(line)
            continue
        if in_fence:
            out.append(line)
            continue
        include = _INCLUDE_MERMAID_RE.match(line.strip())
        if include:
            mmd = root / (PurePosixPath(source).parent / include.group(1)).as_posix()
            if not mmd.is_file():
                broken.append(f"{source}: include-mermaid {include.group(1)} not found")
                out.append(line)
                continue
            body = mmd.read_text(encoding="utf-8").rstrip("\n")
            out.append(f"```mermaid\n{body}\n```\n")
            continue

        def _sub(match: re.Match[str]) -> str:
            new = rewrite_link(match.group(2), source, staged, root)
            if new is None:
                broken.append(f"{source}: {match.group(2)}")
                return match.group(0)
            return f"{match.group(1)}{new}{match.group(3)}"

        out.append(_LINK_RE.sub(_sub, line))
    return "".join(out), broken


def plan_stage(root: Path = REPO_ROOT, sources: Iterable[str] = SOURCES) -> StagePlan:
    """Validate sources and links without writing anything."""
    source_list = [HOME_SOURCE, *sources]
    missing = [s for s in source_list if not (root / s).is_file()]
    if missing:
        raise DocsSiteError(f"missing SOURCES entries: {', '.join(missing)}")
    if len(set(source_list)) != len(source_list):
        raise DocsSiteError("duplicate SOURCES entries")
    staged = set(source_list)
    broken: list[str] = []
    for src in source_list:
        if src.endswith(".md"):
            _, bad = transform_markdown((root / src).read_text(encoding="utf-8"), src, staged, root)
            broken.extend(bad)
    return StagePlan(copies={staged_path(s): s for s in source_list}, broken_links=broken)


def stage(root: Path = REPO_ROOT, sources: Iterable[str] = SOURCES, dry_run: bool = False) -> StagePlan:
    """Recreate the staging directory from ``sources``. Idempotent: every run starts clean."""
    plan = plan_stage(root, sources)
    if plan.broken_links:
        for item in plan.broken_links:
            _log("docs.link_broken", logging.ERROR, link=item)
        raise DocsSiteError(f"{len(plan.broken_links)} broken link(s); see log")
    staging = root / STAGING_DIR_NAME
    _log("docs.stage.plan", files=len(plan.copies), staging=str(staging), dryRun=dry_run)
    if dry_run:
        for dest, src in sorted(plan.copies.items()):
            _log("docs.stage.would_copy", source=src, target=dest)
        return plan
    if staging.exists():
        shutil.rmtree(staging)
    staged = set(plan.copies.values())
    for dest, src in plan.copies.items():
        target = staging / dest
        target.parent.mkdir(parents=True, exist_ok=True)
        if src.endswith(".md"):
            text, _ = transform_markdown((root / src).read_text(encoding="utf-8"), src, staged, root)
            target.write_text(text, encoding="utf-8")
        else:
            shutil.copy2(root / src, target)
    _log("docs.stage.done", files=len(plan.copies))
    return plan


def zensical_command(action: str, dev_addr: str | None, external_origin: str | None) -> list[str]:
    cmd = [sys.executable, "-m", "zensical", action, "--config-file", CONFIG_FILE]
    if action == "build":
        cmd += ["--clean", "--strict"]
    else:
        if dev_addr:
            cmd += ["--dev-addr", dev_addr]
        if external_origin:
            cmd += ["--external-origin", external_origin]
    return cmd


def run_zensical(cmd: Sequence[str], root: Path = REPO_ROOT) -> int:
    _log("docs.zensical.start", command=" ".join(cmd[1:]))
    try:
        result = subprocess.run(cmd, cwd=root, check=False)  # noqa: S603 - fixed argv, no shell
    except KeyboardInterrupt:
        _log("docs.zensical.stopped")
        return EXIT_OK
    _log("docs.zensical.end", returncode=result.returncode)
    return EXIT_OK if result.returncode == 0 else EXIT_ZENSICAL


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)
    stage_p = sub.add_parser("stage", help="Validate and stage the curated pages only")
    stage_p.add_argument("--dry-run", action="store_true", help="List what would be staged; write nothing")
    sub.add_parser("build", help="Stage, then run a strict, clean Zensical build into site/")
    serve_p = sub.add_parser("serve", help="Stage, then serve a live preview (restart after source changes)")
    serve_p.add_argument("--dev-addr", default=None, help="IP:PORT, default from zensical.toml (127.0.0.1:8000)")
    serve_p.add_argument("--external-origin", default=None, help="Proxy URL allowed to reach the preview")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    configure_logging(str(uuid.uuid4()))
    args = build_parser().parse_args(argv)
    _log("command.start", command=args.command)
    try:
        if args.command == "stage":
            stage(dry_run=args.dry_run)
            code = EXIT_OK
        else:
            stage()
            code = run_zensical(
                zensical_command(args.command, getattr(args, "dev_addr", None), getattr(args, "external_origin", None))
            )
    except DocsSiteError as exc:
        _log("command.validation_error", logging.ERROR, error=str(exc))
        return EXIT_VALIDATION
    except Exception as exc:
        _log("command.unexpected_error", logging.ERROR, error=repr(exc))
        return EXIT_UNEXPECTED
    _log("command.end", command=args.command, exitCode=code)
    return code


if __name__ == "__main__":
    sys.exit(main())
