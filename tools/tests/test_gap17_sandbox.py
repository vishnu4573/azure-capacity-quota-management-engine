"""Offline tests for the GAP-17 sandbox suite: no network, no Azure SDK, no docker/kind (all faked)."""

from __future__ import annotations

import functools
import hashlib
import io
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gap17_sandbox import arm as arm_mod
from gap17_sandbox import bootstrap, cli, teardown
from gap17_sandbox.arm import ArmClient, ArmError
from gap17_sandbox.bootstrap import build_plan, live_env, run_bootstrap
from gap17_sandbox.config import RUN_ID_RE, RetrySettings, new_run_id, parse_config
from gap17_sandbox.context import Context
from gap17_sandbox.errors import (
    EXIT_CONFIG,
    EXIT_OK,
    EXIT_TEARDOWN_INCOMPLETE,
    EXIT_TESTS_FAILED,
    ConfigError,
    SafetyError,
)
from gap17_sandbox.logs import REDACTED, JsonLogger, redact
from gap17_sandbox.report import oq_verdicts, write_report
from gap17_sandbox.resources import Names
from gap17_sandbox.retry import Backoff, parse_retry_after
from gap17_sandbox.state import RunState, create_run_dir
from gap17_sandbox.teardown import discover, run_sweep, run_teardown, teardown_order
from gap17_sandbox.tiers import Case, TierResult, parse_junit, run_tests, tier_command
from sandbox_fakes import CONSUMER, SUB, FakeArm, FakeRunner, err, junit_xml, raw_config

RUN = "sbxtest0001"


class Clock:
    """Fake monotonic clock: every reading advances 100 s, so poll loops hit their deadline quickly."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 100.0
        return self.now


def make_ctx(
    tmp_path: Path,
    fake: FakeArm | None = None,
    runner: FakeRunner | None = None,
    raw: dict[str, Any] | None = None,
    run_id: str = RUN,
) -> Context:
    raw = raw or raw_config()
    cfg = parse_config(raw, base_dir=tmp_path)
    run_dir = create_run_dir(tmp_path / "runs", run_id)
    log = JsonLogger(run_id, file=run_dir / "logs.jsonl", stream=io.StringIO())
    transport = fake or FakeArm()
    return Context(
        cfg,
        RunState.new(run_id, cfg.ttl_hours, raw, run_dir),
        run_dir,
        log,
        transport_factory=lambda: transport,
        runner=runner or FakeRunner(),
        sleep=lambda _s: None,
        monotonic=Clock(),
    )


def client(fake: FakeArm, attempts: int = 3) -> ArmClient:
    retry = RetrySettings(base_seconds=1, max_backoff_seconds=4, max_attempts=attempts)
    return ArmClient(fake, retry, JsonLogger("t", stream=io.StringIO()), sleep=lambda _s: None, monotonic=Clock())


# -- config --------------------------------------------------------------------------------------------------
def test_config_defaults_and_lowercasing() -> None:
    cfg = parse_config(raw_config(provider_subscription_id=SUB.upper()))
    assert cfg.azure.provider_subscription_id == SUB
    assert cfg.sharing_enabled and cfg.workload_subscription_id == CONSUMER
    assert cfg.azure.allow_writes and cfg.azure.probe_abac and not cfg.azure.create_aks


@pytest.mark.parametrize(
    ("override", "fragment"),
    [
        ({"provider_subscription_id": "not-a-guid"}, "provider_subscription_id"),
        ({"consumer_subscription_id": SUB}, "must differ"),
        ({"zone": "4"}, "zone"),
        ({"capacity": 11}, "capacity"),
        ({"capacity": 0}, "capacity"),
        ({"poll_timeout_seconds": 10}, "poll_timeout_seconds"),
        ({"location": "East US"}, "location"),
        ({"allow_writes": "yes"}, "true or false"),
    ],
)
def test_config_rejects_invalid_azure_values(override: dict[str, Any], fragment: str) -> None:
    with pytest.raises(ConfigError, match=fragment) as info:
        parse_config(raw_config(**override))
    assert info.value.exit_code == EXIT_CONFIG


def test_config_requires_digest_pinned_node_image() -> None:
    raw = raw_config()
    raw["kubernetes"] = {"node_image": "kindest/node:v1.35.8"}
    with pytest.raises(ConfigError, match="pinned"):
        parse_config(raw)


def test_config_rejects_bad_retry_and_prefix() -> None:
    raw = raw_config()
    raw["retry"] = {"base_seconds": 10, "max_backoff_seconds": 5}
    with pytest.raises(ConfigError, match="retry"):
        parse_config(raw)
    raw = raw_config()
    raw["sandbox"] = {"run_prefix": "Bad-Prefix"}
    with pytest.raises(ConfigError, match="run_prefix"):
        parse_config(raw)


def test_new_run_id_is_unique_and_valid() -> None:
    ids = {new_run_id("sbx") for _ in range(50)}
    assert len(ids) == 50
    assert all(RUN_ID_RE.match(i) for i in ids)


def test_run_dir_is_never_reused(tmp_path: Path) -> None:
    create_run_dir(tmp_path, RUN)
    with pytest.raises(ConfigError, match="already exists"):
        create_run_dir(tmp_path, RUN)


# -- logging / redaction -------------------------------------------------------------------------------------
def test_redaction_masks_secrets_but_keeps_identifiers() -> None:
    jwt = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4eXoxMjM0NTYifQ.c2lnbmF0dXJlMTIzNDU2"
    data = {
        "clientSecret": "s3cr3t",
        "access_token": "tok",
        "headers": {"Authorization": "Bearer abc.def"},
        "note": f"Bearer abcdef and {jwt}",
        "url": "https://x.blob.core.windows.net/c?sv=1&sig=SIGVALUE&se=2",
        "conn": "Endpoint=x;SharedAccessKey=KEYVALUE;",
        "signed": "keep-me",
        "subscriptionId": SUB,
    }
    out = json.dumps(redact(data))
    for secret in ("s3cr3t", '"tok"', "abc.def", "abcdef", jwt, "SIGVALUE", "KEYVALUE"):
        assert secret not in out
    assert "keep-me" in out and SUB in out and REDACTED in out


def test_logger_writes_json_lines_with_ids(tmp_path: Path) -> None:
    stream = io.StringIO()
    log = JsonLogger(RUN, file=tmp_path / "l.jsonl", stream=stream)
    child = log.child()
    log.info("a", password="p")  # noqa: S106 - exercising redaction
    child.warning("b")
    lines = [json.loads(x) for x in (tmp_path / "l.jsonl").read_text().splitlines()]
    assert [x["event"] for x in lines] == ["a", "b"]
    assert all(x["run_id"] == RUN for x in lines)
    assert lines[0]["correlation_id"] != lines[1]["correlation_id"]
    assert lines[0]["password"] == REDACTED
    assert stream.getvalue().count("\n") == 2


# -- backoff / ARM client ------------------------------------------------------------------------------------
def test_backoff_is_full_jitter_and_bounded() -> None:
    seen: list[tuple[float, float]] = []

    def uniform(a: float, b: float) -> float:
        seen.append((a, b))
        return b

    backoff = Backoff(RetrySettings(base_seconds=2, max_backoff_seconds=10, max_attempts=6), uniform)
    assert [backoff.delay(i) for i in range(5)] == [2, 4, 8, 10, 10]
    assert all(a == 0.0 for a, _ in seen)
    assert backoff.delay(0, retry_after=3) == 3
    assert backoff.delay(0, retry_after=999) == 10


def test_parse_retry_after() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    assert parse_retry_after("7") == 7.0
    assert parse_retry_after("Thu, 10 Dec 2026 12:00:30 GMT", now) == 30.0
    assert parse_retry_after("garbage") is None
    assert parse_retry_after(None) is None


def test_arm_retries_429_then_succeeds() -> None:
    fake = FakeArm()
    path = f"/subscriptions/{SUB}/resourceGroups/rg-x"
    fake.inject[("GET", path)] = [err(429, "TooManyRequests"), err(503, "ServerBusy")]
    fake.store[path.lower()] = {"id": path, "tags": {}}
    result = client(fake).get(path, "2021-04-01")
    assert result is not None and result.status == 200
    assert len(fake.calls) == 3


def test_arm_gives_up_after_max_attempts() -> None:
    fake = FakeArm()
    path = f"/subscriptions/{SUB}/resourceGroups/rg-x"
    fake.inject[("GET", path)] = [err(429, "TooManyRequests")] * 5
    with pytest.raises(ArmError) as info:
        client(fake, attempts=3).get(path, "2021-04-01")
    assert info.value.status == 429 and info.value.code == "TooManyRequests"
    assert len(fake.calls) == 3


def test_arm_retries_transport_error_once() -> None:
    fake = FakeArm()
    path = f"/subscriptions/{SUB}/resourceGroups/rg-x"
    fake.transport_error_once("GET", path)
    assert client(fake).get(path, "2021-04-01") is None  # 404 after the retry
    assert len(fake.calls) == 2


def test_arm_put_raises_on_client_error_and_honours_ok_codes() -> None:
    fake = FakeArm()
    path = f"/subscriptions/{SUB}/providers/Microsoft.Authorization/roleAssignments/x"
    fake.inject[("PUT", path)] = [err(400, "BadRequest"), err(409, "RoleAssignmentExists")]
    with pytest.raises(ArmError, match="BadRequest"):
        client(fake).put(path, "2022-04-01", {}, timeout_s=60)
    result = client(fake).put(path, "2022-04-01", {}, timeout_s=60, ok_codes=frozenset({"RoleAssignmentExists"}))
    assert result.error_code() == "RoleAssignmentExists"


# -- bootstrap -----------------------------------------------------------------------------------------------
def test_plan_order(tmp_path: Path) -> None:
    names = [s.name for s in build_plan(make_ctx(tmp_path))]
    assert names == [
        "preflight",
        "capacity-resource-group",
        "capacity-reservation-group",
        "capacity-reservation",
        "share-crg",
        "cluster-uami",
        "cpo-uami",
        "custom-roles",
        "oq02-cluster-uami-contributor",
        "oq03-cpo-abac-probe",
        "write-env",
    ]


def test_plan_without_consumer_has_no_sharing(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, raw=raw_config(consumer_subscription_id=""))
    assert "share-crg" not in [s.name for s in build_plan(ctx)]


def test_bootstrap_creates_records_and_env(tmp_path: Path) -> None:
    fake = FakeArm()
    ctx = make_ctx(tmp_path, fake)
    run_bootstrap(ctx)
    kinds = [r.kind for r in ctx.state.resources]
    for kind in (
        "resource_group",
        "capacity_reservation_group",
        "capacity_reservation",
        "sharing",
        "user_assigned_identity",
        "role_definition",
        "role_assignment",
    ):
        assert kind in kinds
    assert kinds.count("role_definition") == 3 and kinds.count("user_assigned_identity") == 2
    assert ctx.state.phases["bootstrap"] == "done"
    crg = fake.store[ctx.names.crg_id.lower()]
    assert crg["properties"]["sharingProfile"]["subscriptionIds"] == [{"id": f"/subscriptions/{CONSUMER}"}]
    assert crg["tags"]["crg-type"] == "shared"
    env = json.loads((ctx.run_dir / "env.json").read_text())
    assert set(env) >= {
        "ACRME_LIVE_SUBSCRIPTION_ID",
        "ACRME_LIVE_CRG_ID",
        "ACRME_LIVE_CLUSTER_UAMI_PRINCIPAL_ID",
        "ACRME_LIVE_CPO_PRINCIPAL_ID",
        "ACRME_LIVE_ALLOW_WRITES",
    }
    assert "export ACRME_LIVE_CRG_ID=" in (ctx.run_dir / "env.sh").read_text()
    assert ctx.state.probes["crg_get_etag"] == 'W/"1"'
    assert ctx.state.probes["oq03_abac"]["accepted"] is True
    assert any(p.name.endswith(".json") for p in (ctx.run_dir / "evidence" / "azure").iterdir())
    # Persisted ledger can be re-loaded (crash resume).
    assert len(RunState.load(ctx.run_dir).resources) == len(ctx.state.resources)


def test_bootstrap_is_idempotent(tmp_path: Path) -> None:
    fake = FakeArm()
    ctx = make_ctx(tmp_path, fake)
    run_bootstrap(ctx)
    before = len(ctx.state.resources)
    principal = ctx.state.outputs["cpo_principal_id"]
    run_bootstrap(ctx)
    assert len(ctx.state.resources) == before
    assert ctx.state.outputs["cpo_principal_id"] == principal


def test_bootstrap_refuses_untagged_existing_resource_group(tmp_path: Path) -> None:
    fake = FakeArm()
    ctx = make_ctx(tmp_path, fake)
    rg = ctx.names.capacity_rg_id
    fake.store[rg.lower()] = {"id": rg, "tags": {"owner": "someone-else"}}
    with pytest.raises(SafetyError):
        run_bootstrap(ctx)
    assert ctx.state.phases["bootstrap"].startswith("failed at capacity-resource-group")
    assert not ctx.state.resources  # nothing recorded, so teardown can never touch it


def test_abac_rejection_is_recorded_and_falls_back(tmp_path: Path) -> None:
    fake = FakeArm(reject_conditions="AuthorizationConditionNotSupported")
    ctx = make_ctx(tmp_path, fake)
    run_bootstrap(ctx)
    probe = ctx.state.probes["oq03_abac"]
    assert probe["attempted"] is True and probe["accepted"] is False
    assert probe["code"] == "AuthorizationConditionNotSupported" and probe["status"] == 400
    assert (ctx.run_dir / "evidence" / "azure" / "oq03-abac-probe.json").is_file()
    ra = fake.store[ctx.names.role_assignment_id(ctx.names.capacity_rg_id, "cpo-prereg-operator").lower()]
    assert "condition" not in ra["properties"] or not ra["properties"]["condition"]


def test_live_env_without_writes_or_kubernetes(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, raw=raw_config(allow_writes=False))
    env = live_env(ctx)
    assert "ACRME_LIVE_ALLOW_WRITES" not in env and "KUBECONFIG" not in env


def test_kind_cluster_created_and_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = raw_config()
    raw["kubernetes"] = {"enabled": True}
    runner = FakeRunner()
    ctx = make_ctx(tmp_path, runner=runner, raw=raw)
    monkeypatch.setattr(bootstrap, "preflight_docker", lambda _r: None)
    monkeypatch.setattr(bootstrap, "resolve_tool", lambda name, *_a, **_k: Path(f"/opt/fake/{name}"))
    monkeypatch.setattr(teardown, "resolve_tool", lambda name, *_a, **_k: Path(f"/opt/fake/{name}"))
    run_bootstrap(ctx)
    assert runner.clusters == {f"acrme-{RUN}"}
    applied = [c for c in runner.calls if "apply" in c and "--server-side" in c]
    assert len(applied) == 2  # CRDs, then RBAC
    assert (ctx.run_dir / "evidence" / "kubernetes" / "samples-dry-run-server.txt").is_file()
    assert live_env(ctx)["KUBECONFIG"] == str(ctx.kubeconfig)
    ctx.kubeconfig.write_text("secret-ish")
    outcomes = run_teardown(ctx)
    assert all(o.ok for o in outcomes)
    assert outcomes[-1].kind == "kind_cluster" and outcomes[-1].result == "deleted"
    assert runner.clusters == set() and not ctx.kubeconfig.exists()


# -- teardown ------------------------------------------------------------------------------------------------
def test_teardown_deletes_everything_in_reverse_order(tmp_path: Path) -> None:
    fake = FakeArm()
    ctx = make_ctx(tmp_path, fake)
    run_bootstrap(ctx)
    outcomes = run_teardown(ctx)
    assert all(o.ok for o in outcomes), outcomes
    order = [o.kind for o in outcomes]
    assert order.index("sharing") < order.index("capacity_reservation") < order.index("capacity_reservation_group")
    assert order.index("role_assignment") < order.index("role_definition") < order.index("user_assigned_identity")
    assert order[-1] == "resource_group"
    assert not [k for k in fake.store if not k.endswith("/providers/microsoft.compute")]
    assert ctx.state.phases["teardown"] == "done"
    assert not ctx.state.live_resources()
    assert json.loads((ctx.run_dir / "teardown.json").read_text())


def test_teardown_is_idempotent_and_resumable(tmp_path: Path) -> None:
    fake = FakeArm()
    ctx = make_ctx(tmp_path, fake)
    run_bootstrap(ctx)
    run_teardown(ctx)
    assert run_teardown(ctx) == []  # every record already marked deleted
    # A fresh process (crash resume) loading the ledger finds nothing left to do either.
    resumed = cli.load_context(ctx.run_dir)
    resumed.transport_factory = lambda: fake
    assert run_teardown(resumed) == []


def test_teardown_after_partial_bootstrap(tmp_path: Path) -> None:
    fake = FakeArm()
    ctx = make_ctx(tmp_path, fake)
    fake.inject[("PUT", ctx.names.reservation_id)] = [err(409, "QuotaExceeded")]
    with pytest.raises(ArmError):
        run_bootstrap(ctx)
    outcomes = run_teardown(ctx)
    assert all(o.ok for o in outcomes)
    assert {o.kind for o in outcomes} == {"capacity_reservation", "capacity_reservation_group", "resource_group"}
    assert next(o for o in outcomes if o.kind == "capacity_reservation").result == "already-gone"


def test_teardown_refuses_resource_that_lost_its_tag(tmp_path: Path) -> None:
    fake = FakeArm()
    ctx = make_ctx(tmp_path, fake)
    run_bootstrap(ctx)
    fake.store[ctx.names.capacity_rg_id.lower()]["tags"] = {}
    outcomes = run_teardown(ctx)
    rg = next(o for o in outcomes if o.kind == "resource_group")
    assert rg.result == "refused"
    assert cli._teardown_exit(outcomes) == EXIT_TEARDOWN_INCOMPLETE
    assert ctx.names.capacity_rg_id.lower() in fake.store


def test_teardown_reports_undeletable_resource(tmp_path: Path) -> None:
    fake = FakeArm()
    ctx = make_ctx(tmp_path, fake)
    run_bootstrap(ctx)
    fake.undeletable.add(ctx.names.reservation_id.lower())
    outcomes = run_teardown(ctx)
    cr = next(o for o in outcomes if o.kind == "capacity_reservation")
    assert cr.result == "failed"
    assert next(o for o in outcomes if o.kind == "resource_group").ok  # one failure never stops the rest
    assert ctx.state.phases["teardown"] == "incomplete"
    assert [r.kind for r in ctx.state.live_resources()] == ["capacity_reservation"]


def test_teardown_dry_run_makes_no_calls(tmp_path: Path) -> None:
    fake = FakeArm()
    ctx = make_ctx(tmp_path, fake)
    run_bootstrap(ctx)
    calls = len(fake.calls)
    outcomes = run_teardown(ctx, dry_run=True)
    assert outcomes and all(o.result == "would-delete" for o in outcomes)
    assert len(fake.calls) == calls


def test_teardown_order_skips_adopted_records(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    run_bootstrap(ctx)
    ctx.state.resources[0].created = False
    assert ctx.state.resources[0] not in teardown_order(ctx.state.resources)


# -- sweep ---------------------------------------------------------------------------------------------------
def _expire(fake: FakeArm, rg_id: str) -> None:
    fake.store[rg_id.lower()]["tags"]["expires-at"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()


def test_sweep_deletes_only_expired_suite_runs(tmp_path: Path) -> None:
    fake = FakeArm()
    old = make_ctx(tmp_path, fake, run_id="sbxold00001")
    run_bootstrap(old)
    fresh = make_ctx(tmp_path, fake, run_id="sbxnew00001")
    run_bootstrap(fresh)
    _expire(fake, old.names.capacity_rg_id)
    foreign = f"/subscriptions/{SUB}/resourceGroups/rg-not-ours"
    fake.store[foreign.lower()] = {"id": foreign, "tags": {"team": "x"}}

    sweeper = make_ctx(tmp_path, fake, run_id="sweep000001")
    outcomes = run_sweep(sweeper, None, include_unexpired=False, dry_run=False)
    assert outcomes and all(o.ok for o in outcomes)
    assert old.names.capacity_rg_id.lower() not in fake.store
    assert old.names.role_definition_id("CRG-PreReg-Operator").lower() not in fake.store
    assert fresh.names.capacity_rg_id.lower() in fake.store
    assert foreign.lower() in fake.store


def test_sweep_by_run_id_and_unexpired_flag(tmp_path: Path) -> None:
    fake = FakeArm()
    run = make_ctx(tmp_path, fake, run_id="sbxkeep0001")
    run_bootstrap(run)
    sweeper = make_ctx(tmp_path, fake, run_id="sweep000002")
    subs = [SUB, CONSUMER]
    assert discover(sweeper.arm, subs, None, include_unexpired=False) == []
    assert len(discover(sweeper.arm, subs, None, include_unexpired=True)) == 1
    calls = len(fake.calls)
    dry = run_sweep(sweeper, "sbxkeep0001", include_unexpired=False, dry_run=True)
    assert dry and all(o.result == "would-delete" for o in dry)
    assert all(m == "GET" for m, _ in fake.calls[calls:])
    run_sweep(sweeper, "sbxkeep0001", include_unexpired=False, dry_run=False)
    assert run.names.capacity_rg_id.lower() not in fake.store


# -- tiers ---------------------------------------------------------------------------------------------------
def test_tier_commands() -> None:
    junit = Path("/r/tests/x.xml")
    offline = tier_command("offline", junit)
    assert "not integration and not azure_live" in offline and f"--junitxml={junit}" in offline
    assert "--integration" in tier_command("integration", junit)
    live = tier_command("azure_live", junit)
    assert "--azure-live" in live and "deploy/tests/gap17" in live
    with pytest.raises(ValueError, match="unknown tier"):
        tier_command("nope", junit)


def test_parse_junit(tmp_path: Path) -> None:
    path = tmp_path / "j.xml"
    path.write_text(junit_xml([("a", "t1", "passed"), ("a", "t2", "failed"), ("a", "t3", "skipped")]))
    assert [c.outcome for c in parse_junit(path)] == ["passed", "failed", "skipped"]
    assert parse_junit(tmp_path / "missing.xml") == []


def test_tiers_skip_when_prerequisites_missing(tmp_path: Path) -> None:
    runner = FakeRunner(junit=junit_xml([("x", "t", "passed")]))
    ctx = make_ctx(tmp_path, runner=runner)
    results = run_tests(ctx)
    by_tier = {r.tier: r for r in results}
    assert by_tier["integration"].skipped_reason == "kubernetes.enabled = false"
    assert by_tier["azure_live"].skipped_reason == "no sandbox CRG in this run"
    assert by_tier["offline"].counts["passed"] == 1
    assert all(r.ok for r in results)


def test_tiers_capture_oq_lines_and_failures(tmp_path: Path) -> None:
    runner = FakeRunner(
        pytest_rc=1,
        junit=junit_xml([("deploy.tests.gap17.test_oq01_etag", "test_live", "failed")]),
        stdout='OQ-01 result: etag=W/"1" if-match honoured\nnoise\n',
    )
    ctx = make_ctx(tmp_path, runner=runner)
    run_bootstrap(ctx)
    results = run_tests(ctx, ("azure_live",))
    assert not results[0].ok
    assert results[0].oq_lines == {"OQ-01": ['etag=W/"1" if-match honoured']}
    assert ctx.state.phases["test"] == "failed"
    pytest_env = next(c for c in runner.calls if "pytest" in c)
    assert "--azure-live" in pytest_env


# -- report --------------------------------------------------------------------------------------------------
def _tier(tier: str, cases: list[tuple[str, str]]) -> TierResult:
    return TierResult(tier, 0, [], "", "", [Case(f"deploy.tests.gap17.{m}", "t", o) for m, o in cases])


def test_oq_verdicts() -> None:
    results = [
        _tier("offline", [("test_oq06_geo", "passed"), ("test_oq01_etag", "passed")]),
        _tier("azure_live", [("test_oq01_etag", "passed"), ("test_oq02_uami_role", "failed")]),
        _tier("integration", [("test_oq03_abac", "skipped")]),
    ]
    verdicts = {v.oq: v.verdict for v in oq_verdicts(results, {"crg_get_etag": 'W/"1"'})}
    assert verdicts == {
        "OQ-01": "ANSWERED",
        "OQ-02": "FAILED",
        "OQ-03": "INCONCLUSIVE",
        "OQ-04": "INCONCLUSIVE",
        "OQ-06": "OFFLINE-ONLY",
    }


def test_report_files_and_checksums(tmp_path: Path) -> None:
    runner = FakeRunner(junit=junit_xml([("deploy.tests.gap17.test_oq01_etag", "test_live", "passed")]))
    ctx = make_ctx(tmp_path, runner=runner)
    run_bootstrap(ctx)
    results = run_tests(ctx)
    run_teardown(ctx)
    ctx.kubeconfig.write_text("client-key-data: nope")
    report = write_report(ctx, results)
    for name in ("report.md", "report.html", "results.json", "SHA256SUMS", "logs.jsonl"):
        assert (ctx.run_dir / name).is_file()
    text = report.read_text()
    assert "OQ-01" in text and "ANSWERED" in text and RUN in text
    sums = (ctx.run_dir / "SHA256SUMS").read_text().splitlines()
    listed = set()
    for line in sums:
        digest, rel = line.split("  ", 1)
        listed.add(rel)
        assert hashlib.sha256((ctx.run_dir / rel).read_bytes()).hexdigest() == digest, rel
    assert "kubeconfig" not in listed and "report.md" in listed and "logs.jsonl" in listed
    assert "client-key-data" not in (ctx.run_dir / "results.json").read_text()
    data = json.loads((ctx.run_dir / "results.json").read_text())
    assert data["teardown"] and data["run_id"] == RUN


# -- CLI -----------------------------------------------------------------------------------------------------
def _write_config(tmp_path: Path, **sandbox: str) -> Path:
    path = tmp_path / "sandbox.toml"
    runs = sandbox.get("runs_dir", str(tmp_path / "runs"))
    path.write_text(
        "[sandbox]\n"
        f'runs_dir = "{runs}"\n'
        "[azure]\n"
        f'provider_subscription_id = "{SUB}"\n'
        f'consumer_subscription_id = "{CONSUMER}"\n'
        'location = "eastus2"\n'
        "[kubernetes]\nenabled = false\n"
        "[retry]\nbase_seconds = 1\nmax_backoff_seconds = 2\nmax_attempts = 2\n",
        "utf-8",
    )
    return path


def _fake_context(monkeypatch: pytest.MonkeyPatch, fake: FakeArm, runner: FakeRunner) -> None:
    factory = functools.partial(
        Context, transport_factory=lambda: fake, runner=runner, sleep=lambda _s: None, monotonic=Clock()
    )
    monkeypatch.setattr(cli, "Context", factory)


def test_cli_dry_runs_make_no_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_credentials(*_a: Any, **_k: Any) -> None:
        raise AssertionError("dry-run must not build a credential")

    monkeypatch.setattr(arm_mod.AzureCoreTransport, "__init__", no_credentials)
    config = _write_config(tmp_path)
    assert cli.main(["all", "--config", str(config), "--dry-run"]) == EXIT_OK
    plan = json.loads(capsys.readouterr().out)
    assert plan["dry_run"] and plan["1_bootstrap"][0]["name"] == "preflight"
    assert plan["3_teardown_order"][0] == "aks_agentpool"
    assert cli.main(["bootstrap", "--config", str(config), "--dry-run", "--run-id", "sbxdry0001"]) == EXIT_OK
    assert not (tmp_path / "runs").exists()


def test_cli_config_error_exit_code(tmp_path: Path) -> None:
    assert cli.main(["bootstrap", "--config", str(tmp_path / "missing.toml")]) == EXIT_CONFIG
    bad = tmp_path / "bad.toml"
    bad.write_text("[azure\n")
    assert cli.main(["all", "--config", str(bad)]) == EXIT_CONFIG


def test_cli_all_tears_down_even_when_tests_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeArm()
    runner = FakeRunner(pytest_rc=1, junit=junit_xml([("deploy.tests.test_crds", "t", "failed")]))
    _fake_context(monkeypatch, fake, runner)
    config = _write_config(tmp_path)
    code = cli.main(["all", "--config", str(config), "--run-id", "sbxall0001", "--tiers", "offline"])
    assert code == EXIT_TESTS_FAILED
    run_dir = tmp_path / "runs" / "sbxall0001"
    state = RunState.load(run_dir)
    assert state.phases["teardown"] == "done" and not state.live_resources()
    assert (run_dir / "report.md").is_file() and (run_dir / "SHA256SUMS").is_file()
    assert not [k for k in fake.store if not k.endswith("/providers/microsoft.compute")]


def test_cli_all_keep_then_manual_teardown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeArm()
    runner = FakeRunner(junit=junit_xml([("deploy.tests.test_crds", "t", "passed")]))
    _fake_context(monkeypatch, fake, runner)
    config = _write_config(tmp_path)
    assert cli.main(["all", "--config", str(config), "--run-id", "sbxkeep0002", "--keep"]) == EXIT_OK
    run_dir = tmp_path / "runs" / "sbxkeep0002"
    assert RunState.load(run_dir).live_resources()
    assert cli.main(["test", "--run-dir", str(run_dir), "--tiers", "offline"]) == EXIT_OK
    assert cli.main(["teardown", "--run-dir", str(run_dir), "--dry-run"]) == EXIT_OK
    assert RunState.load(run_dir).live_resources()
    assert cli.main(["teardown", "--run-dir", str(run_dir)]) == EXIT_OK
    assert not RunState.load(run_dir).live_resources()
    assert cli.main(["report", "--run-dir", str(run_dir)]) == EXIT_OK


def test_cli_all_bootstrap_failure_still_cleans_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeArm()
    runner = FakeRunner()
    _fake_context(monkeypatch, fake, runner)
    config = _write_config(tmp_path)
    # Seed the failure on the deterministic reservation path for the explicit run id.
    cfg = parse_config(raw_config())
    reservation = Names(cfg, "sbxfail0001").reservation_id
    fake.inject[("PUT", reservation)] = [err(400, "InvalidParameter")]
    code = cli.main(["all", "--config", str(config), "--run-id", "sbxfail0001"])
    assert code == 3
    state = RunState.load(tmp_path / "runs" / "sbxfail0001")
    assert state.phases["teardown"] == "done"
    assert not any("pytest" in c for c in runner.calls)  # tests never ran
    assert not [k for k in fake.store if not k.endswith("/providers/microsoft.compute")]


def test_cli_rejects_reused_run_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_context(monkeypatch, FakeArm(), FakeRunner())
    config = _write_config(tmp_path)
    assert cli.main(["bootstrap", "--config", str(config), "--run-id", "sbxdup0001"]) == EXIT_OK
    assert cli.main(["bootstrap", "--config", str(config), "--run-id", "sbxdup0001"]) == EXIT_CONFIG
