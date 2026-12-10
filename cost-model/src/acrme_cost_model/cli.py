"""Command-line entry point: ``acrme-cost-model <command> [--dry-run]``.

Exit codes: 0 success, 1 unexpected error, 2 missing input / invalid input / validation failure,
3 transient-error retries exhausted (Retry Prices API).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import openpyxl
from openpyxl import Workbook

from acrme_cost_model import __version__
from acrme_cost_model.catalogue import validate_catalogue
from acrme_cost_model.hierarchy import parse_hierarchy_file
from acrme_cost_model.inventory import InputSchemaError, load_inventory, load_prices, write_json, write_text
from acrme_cost_model.logging_utils import CorrelatedLogger, configure_logging
from acrme_cost_model.paths import CostModelPaths, InputMissingError
from acrme_cost_model.prices import fetch_all_prices, http_get_json, missing_regions
from acrme_cost_model.retry import RetryExhaustedError, RetryPolicy
from acrme_cost_model.sizing import SizingAssumptions
from acrme_cost_model.summary_md import render_base_summary, render_domain_section
from acrme_cost_model.workbook_base import base_tieouts, compute_base_model, render_base_workbook
from acrme_cost_model.workbook_domain import (
    compute_domain_model,
    detailed_method_counts,
    domain_tieouts,
    render_domain_sheets,
)

EXIT_OK: Final[int] = 0
EXIT_UNEXPECTED: Final[int] = 1
EXIT_INPUT: Final[int] = 2
EXIT_RETRY_EXHAUSTED: Final[int] = 3


@dataclass(frozen=True, slots=True)
class Context:
    """Per-invocation settings shared by every command."""

    paths: CostModelPaths
    assumptions: SizingAssumptions
    dry_run: bool
    log: CorrelatedLogger


def _save_workbook(wb: Workbook, path: Path) -> None:
    """Save atomically: write a sibling temp file, then replace the target."""
    tmp = path.with_name(path.stem + ".tmp.xlsx")
    wb.save(tmp)
    tmp.replace(path)


def _emit(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, indent=2) + "\n")


def cmd_prices(ctx: Context) -> int:
    """Refresh ``output/azure_retail_prices.json`` from the public Azure Retail Prices API."""
    policy = RetryPolicy()

    def on_retry(attempt: int, delay: float, exc: BaseException) -> None:
        ctx.log.event("prices.retry", logging.WARNING, attempt=attempt, delay_s=round(delay, 2), error=str(exc))

    prices = fetch_all_prices(lambda url: http_get_json(url, policy, on_retry))
    gaps = missing_regions(prices)
    ctx.log.event("prices.fetched", skus=len(prices), regions_missing=gaps)
    if gaps:
        ctx.log.event("prices.incomplete", logging.ERROR, regions_missing=gaps)
        return EXIT_INPUT
    if ctx.dry_run:
        old = json.loads(ctx.paths.prices_json.read_text("utf-8")) if ctx.paths.prices_json.is_file() else {}
        changed = {
            f"{sku}/{reg}": {"old": old.get(sku, {}).get(reg, {}).get("retailPrice"), "new": rec["retailPrice"]}
            for sku, regs in prices.items()
            for reg, rec in regs.items()
            if old.get(sku, {}).get(reg, {}).get("retailPrice") != rec["retailPrice"]
        }
        ctx.log.event("prices.dry_run", changed=len(changed))
        _emit({"dry_run": True, "changed_prices": changed})
        return EXIT_OK
    ctx.paths.output.mkdir(parents=True, exist_ok=True)
    write_json(ctx.paths.prices_json, prices)
    ctx.log.event("prices.written", path=str(ctx.paths.prices_json))
    return EXIT_OK


def _build_base(ctx: Context) -> tuple[Workbook, dict[str, Any]]:
    ctx.paths.require(ctx.paths.by_subscription_csv, ctx.paths.prices_json)
    df_sub = load_inventory(ctx.paths.by_subscription_csv)
    prices = load_prices(ctx.paths.prices_json)
    model = compute_base_model(df_sub, ctx.assumptions)
    wb, refs = render_base_workbook(model, prices, ctx.assumptions)
    tie = base_tieouts(model, refs, prices, ctx.assumptions)
    ctx.log.event("base.computed", tot_all_res=tie["tot_all_res"], tot_all_cost=tie["tot_all_cost"])
    return wb, tie


def _build_domain(ctx: Context, wb: Workbook) -> dict[str, Any]:
    ctx.paths.require(ctx.paths.by_subscription_csv, ctx.paths.hierarchy_txt, ctx.paths.prices_json)
    df_sub = load_inventory(ctx.paths.by_subscription_csv)
    prices = load_prices(ctx.paths.prices_json)
    hierarchy = parse_hierarchy_file(ctx.paths.hierarchy_txt)
    if not hierarchy:
        raise InputSchemaError(f"no subscriptions parsed from {ctx.paths.hierarchy_txt}")
    model = compute_domain_model(df_sub, hierarchy, ctx.assumptions)
    entries = render_domain_sheets(wb, model, ctx.assumptions)
    tie = domain_tieouts(model, entries, prices, ctx.assumptions)
    ctx.log.event(
        "domain.computed",
        crgs=tie["total_crgs_catalogue"],
        active=tie["active_crgs_catalogue"],
        monthly=tie["total_domain_monthly_cost"],
    )
    return tie


def cmd_build(ctx: Context) -> int:
    """Build the 7-sheet pooled regional workbook and ``model_tieouts.json``."""
    wb, tie = _build_base(ctx)
    if not ctx.dry_run:
        ctx.paths.output.mkdir(parents=True, exist_ok=True)
        _save_workbook(wb, ctx.paths.workbook)
        write_json(ctx.paths.model_tieouts, tie)
        ctx.log.event("base.written", workbook=str(ctx.paths.workbook))
    _emit({"dry_run": ctx.dry_run, "model_tieouts": tie})
    return EXIT_OK


def cmd_domain(ctx: Context) -> int:
    """Append (or replace) the 5 domain sheets in the workbook and write ``domain_tieouts.json``."""
    ctx.paths.require(ctx.paths.workbook)
    wb = openpyxl.load_workbook(ctx.paths.workbook)
    tie = _build_domain(ctx, wb)
    if not ctx.dry_run:
        _save_workbook(wb, ctx.paths.workbook)
        write_json(ctx.paths.domain_tieouts, tie)
        ctx.log.event("domain.written", workbook=str(ctx.paths.workbook))
    _emit({"dry_run": ctx.dry_run, "domain_tieouts": tie})
    return EXIT_OK


def _read_json(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text("utf-8"))
    return data


def cmd_summary(ctx: Context) -> int:
    """Write sections 1-4 of ``azure_crg_cost_summary.md`` (overwrites the file)."""
    ctx.paths.require(ctx.paths.by_subscription_csv, ctx.paths.prices_json, ctx.paths.model_tieouts)
    df_sub = load_inventory(ctx.paths.by_subscription_csv)
    prices = load_prices(ctx.paths.prices_json)
    model = compute_base_model(df_sub, ctx.assumptions)
    text = render_base_summary(
        df_sub, model, prices, _read_json(ctx.paths.model_tieouts), ctx.assumptions.hours_per_month
    )
    return _write_summary(ctx, text)


def cmd_summary_domain(ctx: Context) -> int:
    """Append (or replace) section 5 of ``azure_crg_cost_summary.md``."""
    ctx.paths.require(ctx.paths.summary_md, ctx.paths.domain_tieouts, ctx.paths.model_tieouts)
    existing = ctx.paths.summary_md.read_text("utf-8")
    text = render_domain_section(existing, _read_json(ctx.paths.domain_tieouts), _read_json(ctx.paths.model_tieouts))
    return _write_summary(ctx, text)


def _write_summary(ctx: Context, text: str) -> int:
    if ctx.dry_run:
        ctx.log.event("summary.dry_run", chars=len(text))
        sys.stdout.write(text + "\n")
        return EXIT_OK
    write_text(ctx.paths.summary_md, text)
    ctx.log.event("summary.written", path=str(ctx.paths.summary_md), chars=len(text))
    return EXIT_OK


def cmd_all(ctx: Context) -> int:
    """build -> domain -> summary -> summary-domain, from the cached prices (no network)."""
    wb, base = _build_base(ctx)
    dom = _build_domain(ctx, wb)
    df_sub = load_inventory(ctx.paths.by_subscription_csv)
    prices = load_prices(ctx.paths.prices_json)
    model = compute_base_model(df_sub, ctx.assumptions)
    text = render_base_summary(df_sub, model, prices, base, ctx.assumptions.hours_per_month)
    text = render_domain_section(text, dom, base)
    if not ctx.dry_run:
        ctx.paths.output.mkdir(parents=True, exist_ok=True)
        _save_workbook(wb, ctx.paths.workbook)
        write_json(ctx.paths.model_tieouts, base)
        write_json(ctx.paths.domain_tieouts, dom)
        write_text(ctx.paths.summary_md, text)
        ctx.log.event("all.written", output=str(ctx.paths.output))
    _emit({"dry_run": ctx.dry_run, "model_tieouts": base, "domain_tieouts": dom})
    return EXIT_OK


def cmd_classifier_report(ctx: Context) -> int:
    """Read-only report of subscription classification coverage (replaces test_domain_classifier.py)."""
    ctx.paths.require(ctx.paths.hierarchy_txt, ctx.paths.by_subscription_csv)
    hierarchy = parse_hierarchy_file(ctx.paths.hierarchy_txt)
    df_sub = load_inventory(ctx.paths.by_subscription_csv)
    model = compute_domain_model(df_sub, hierarchy, ctx.assumptions)
    domains: dict[str, int] = {}
    for sub in hierarchy:
        domains[sub.domain_group] = domains.get(sub.domain_group, 0) + 1
    _emit(
        {
            "subscriptions": len(hierarchy),
            "by_method": dict(detailed_method_counts(hierarchy).most_common()),
            "by_domain": dict(sorted(domains.items(), key=lambda kv: -kv[1])),
            "active_wave1_subscriptions_by_method": dict(
                detailed_method_counts(hierarchy, model.active_w1_vms).most_common()
            ),
        }
    )
    return EXIT_OK


COMMANDS: Final = {
    "prices": cmd_prices,
    "build": cmd_build,
    "domain": cmd_domain,
    "summary": cmd_summary,
    "summary-domain": cmd_summary_domain,
    "all": cmd_all,
    "classifier-report": cmd_classifier_report,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="acrme-cost-model", description="ACRME CRG Wave 1 cost model")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("command", choices=sorted(COMMANDS), help="step to run")
    parser.add_argument("--root", help="cost-model directory (default: $ACRME_COST_MODEL_DIR or cost-model/)")
    parser.add_argument("--dry-run", action="store_true", help="compute and validate only; write nothing")
    parser.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))
    parser.add_argument("--correlation-id", help="correlation ID to stamp on every log line (default: new UUID)")
    for name, default in (("prod-headroom", 1.20), ("drfloor-multiplier", 1.00), ("nonprod-headroom", 1.10)):
        parser.add_argument(f"--{name}", type=float, default=default, help=f"model input (default {default})")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, run one command, and map failures to exit codes."""
    args = build_parser().parse_args(argv)
    log = configure_logging(args.log_level, args.correlation_id)
    try:
        validate_catalogue()
        assumptions = SizingAssumptions(
            prod_headroom=args.prod_headroom,
            drfloor_multiplier=args.drfloor_multiplier,
            nonprod_headroom=args.nonprod_headroom,
        )
        assumptions.validate()
        ctx = Context(CostModelPaths.resolve(args.root), assumptions, args.dry_run, log)
        log.event("command.start", command=args.command, dry_run=args.dry_run, root=str(ctx.paths.root))
        code = COMMANDS[args.command](ctx)
        log.event("command.end", command=args.command, exit_code=code)
        return code
    except (InputMissingError, InputSchemaError, ValueError, KeyError) as exc:
        log.event("command.input_error", logging.ERROR, command=args.command, error=f"{type(exc).__name__}: {exc}")
        return EXIT_INPUT
    except RetryExhaustedError as exc:
        log.event("command.retry_exhausted", logging.ERROR, command=args.command, error=str(exc))
        return EXIT_RETRY_EXHAUSTED
    except Exception:
        log.exception("command.unexpected_error", fields={"command": args.command})
        return EXIT_UNEXPECTED


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
