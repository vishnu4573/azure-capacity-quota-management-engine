"""Command line: bootstrap | test | report | teardown | sweep | all.

Exit codes: 0 ok, 1 unexpected, 2 configuration/validation, 3 Azure/Kubernetes operation failed,
4 tests failed, 5 teardown incomplete (resources may still exist and bill; run ``sweep``).
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import signal
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from types import FrameType
from typing import Any

from gap17_sandbox import landing_zone
from gap17_sandbox.bootstrap import describe_plan, run_bootstrap
from gap17_sandbox.config import RUN_ID_RE, SandboxConfig, new_run_id, parse_config
from gap17_sandbox.context import Context
from gap17_sandbox.errors import (
    EXIT_OK,
    EXIT_TEARDOWN_INCOMPLETE,
    EXIT_TESTS_FAILED,
    EXIT_UNEXPECTED,
    ConfigError,
    SandboxError,
)
from gap17_sandbox.logs import JsonLogger
from gap17_sandbox.report import write_report
from gap17_sandbox.state import RunState, create_run_dir
from gap17_sandbox.teardown import ORDER, Outcome, run_sweep, run_teardown
from gap17_sandbox.tiers import TIERS, load_results, run_tests, tier_command


def _read_raw(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    try:
        return tomllib.loads(path.read_text("utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc


def _tiers(value: str) -> tuple[str, ...]:
    chosen = tuple(t.strip() for t in value.split(",") if t.strip())
    unknown = [t for t in chosen if t not in TIERS]
    if unknown or not chosen:
        raise argparse.ArgumentTypeError(f"tiers must be a comma list of {', '.join(TIERS)}")
    return chosen


def _new_context(raw: dict[str, Any], cfg: SandboxConfig, run_id: str | None) -> Context:
    rid = run_id or new_run_id(cfg.run_prefix)
    if not RUN_ID_RE.match(rid):
        raise ConfigError("run id must be 6-24 lowercase letters/digits, starting with a letter")
    run_dir = create_run_dir(cfg.runs_dir, rid)
    log = JsonLogger(rid, file=run_dir / "logs.jsonl")
    state = RunState.new(rid, cfg.ttl_hours, raw, run_dir)
    return Context(cfg, state, run_dir, log)


def _dry_context(raw: dict[str, Any], cfg: SandboxConfig, run_id: str | None) -> Context:
    rid = run_id or new_run_id(cfg.run_prefix)
    state = RunState(run_id=rid, created_at="<now>", expires_at=f"<now + {cfg.ttl_hours}h>", config=raw)
    return Context(cfg, state, cfg.runs_dir / rid, JsonLogger(rid))


def load_context(run_dir: Path) -> Context:
    state = RunState.load(run_dir)
    cfg = dataclasses.replace(parse_config(state.config), runs_dir=run_dir.parent)
    return Context(cfg, state, run_dir, JsonLogger(state.run_id, file=run_dir / "logs.jsonl"))


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _teardown_exit(outcomes: list[Outcome]) -> int:
    return EXIT_OK if all(o.ok for o in outcomes) else EXIT_TEARDOWN_INCOMPLETE


# -- commands ------------------------------------------------------------------------------------------------
def cmd_bootstrap(args: argparse.Namespace) -> int:
    raw = _read_raw(args.config)
    cfg = parse_config(raw, base_dir=Path.cwd())
    if args.dry_run:
        _print({"dry_run": True, "plan": describe_plan(_dry_context(raw, cfg, args.run_id))})
        return EXIT_OK
    ctx = _new_context(raw, cfg, args.run_id)
    run_bootstrap(ctx)
    print(f"run directory: {ctx.run_dir}\nsource {ctx.run_dir / 'env.sh'} to run the live tiers by hand")
    return EXIT_OK


def cmd_test(args: argparse.Namespace) -> int:
    ctx = load_context(args.run_dir)
    results = run_tests(ctx, args.tiers)
    return EXIT_OK if all(r.ok for r in results) else EXIT_TESTS_FAILED


def cmd_report(args: argparse.Namespace) -> int:
    ctx = load_context(args.run_dir)
    print(write_report(ctx, load_results(ctx)))
    return EXIT_OK


def cmd_teardown(args: argparse.Namespace) -> int:
    ctx = load_context(args.run_dir)
    outcomes = run_teardown(ctx, dry_run=args.dry_run)
    _print([dataclasses.asdict(o) for o in outcomes])
    return _teardown_exit(outcomes)


def cmd_sweep(args: argparse.Namespace) -> int:
    raw = _read_raw(args.config)
    cfg = parse_config(raw, base_dir=Path.cwd())
    if args.run_id is not None and not RUN_ID_RE.match(args.run_id):
        raise ConfigError("--run-id is malformed")
    ctx = _dry_context(raw, cfg, args.run_id or "sweep" + new_run_id("x")[1:])
    outcomes = run_sweep(ctx, args.run_id, include_unexpired=args.include_unexpired, dry_run=args.dry_run)
    _print([dataclasses.asdict(o) for o in outcomes])
    return _teardown_exit(outcomes)


def cmd_all(args: argparse.Namespace) -> int:
    raw = _read_raw(args.config)
    cfg = parse_config(raw, base_dir=Path.cwd())
    if args.dry_run:
        dry = _dry_context(raw, cfg, args.run_id)
        _print(
            {
                "dry_run": True,
                "1_bootstrap": describe_plan(dry),
                "2_tests": [" ".join(tier_command(t, Path(f"<run>/tests/{t}.junit.xml"))) for t in args.tiers],
                "3_teardown_order": "skipped (--keep)" if args.keep else sorted(ORDER, key=ORDER.__getitem__),
                "4_report": ["results.json", "report.md", "report.html", "SHA256SUMS"],
            }
        )
        return EXIT_OK
    ctx = _new_context(raw, cfg, args.run_id)
    code = EXIT_OK
    results = []
    try:
        run_bootstrap(ctx)
        results = run_tests(ctx, args.tiers)
        if not all(r.ok for r in results):
            code = EXIT_TESTS_FAILED
    except SandboxError as exc:
        ctx.log.error("suite.failed", error=str(exc), exit_code=exc.exit_code)
        code = exc.exit_code
    except KeyboardInterrupt:
        ctx.log.error("suite.interrupted")
        code = EXIT_UNEXPECTED
    except Exception as exc:
        ctx.log.error("suite.unexpected", error=repr(exc))
        code = EXIT_UNEXPECTED
    finally:
        if args.keep:
            ctx.log.warning("teardown.skipped", reason="--keep", cleanup=f"teardown --run-dir {ctx.run_dir}")
        else:
            if _teardown_exit(run_teardown(ctx)) != EXIT_OK:
                code = EXIT_TEARDOWN_INCOMPLETE
        write_report(ctx, results)
    print(f"report: {ctx.run_dir / 'report.md'} (exit {code})")
    return code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gap17_sandbox", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("bootstrap", help="create the prerequisites (Azure sandbox + kind) for a new run")
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--run-id", help="explicit run id (default: generated)")
    p.add_argument("--dry-run", action="store_true", help="print the plan; no Azure or process calls")
    p.set_defaults(func=cmd_bootstrap)

    p = sub.add_parser("test", help="run the test tiers against a bootstrapped run")
    p.add_argument("--run-dir", type=Path, required=True)
    p.add_argument("--tiers", type=_tiers, default=TIERS)
    p.set_defaults(func=cmd_test)

    p = sub.add_parser("report", help="(re)write report.md / report.html / results.json / SHA256SUMS")
    p.add_argument("--run-dir", type=Path, required=True)
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("teardown", help="delete everything the run created (reverse order, verified)")
    p.add_argument("--run-dir", type=Path, required=True)
    p.add_argument("--dry-run", action="store_true", help="list what would be deleted; no calls")
    p.set_defaults(func=cmd_teardown)

    p = sub.add_parser("sweep", help="find and delete suite-tagged leftovers (e.g. after a lost run directory)")
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--run-id", help="only this run")
    p.add_argument("--include-unexpired", action="store_true", help="without --run-id: also runs not yet expired")
    p.add_argument("--dry-run", action="store_true", help="discover (read-only) and list; no deletes")
    p.set_defaults(func=cmd_sweep)

    p = sub.add_parser("all", help="bootstrap -> test -> teardown -> report (teardown always runs)")
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--run-id")
    p.add_argument("--tiers", type=_tiers, default=TIERS)
    p.add_argument("--keep", action="store_true", help="skip teardown (debugging); run teardown yourself later")
    p.add_argument("--dry-run", action="store_true", help="print the whole plan; no calls")
    p.set_defaults(func=cmd_all)

    landing_zone.register(sub)
    return parser


def _sigterm(_signum: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt  # CI cancellation: unwind into the teardown in cmd_all's finally block


def main(argv: Sequence[str] | None = None) -> int:
    signal.signal(signal.SIGTERM, _sigterm)
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except SandboxError as exc:
        JsonLogger(getattr(args, "run_id", None) or "-").error("command.failed", command=args.command, error=str(exc))
        return exc.exit_code
    except KeyboardInterrupt:
        return EXIT_UNEXPECTED


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
