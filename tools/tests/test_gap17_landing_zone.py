"""Offline tests for ``gap17_sandbox.landing_zone``: a scripted in-memory ARM, no network, no Azure SDK."""

from __future__ import annotations

import io
import json
import re
import sys
import tomllib
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gap17_sandbox import cli, landing_zone
from gap17_sandbox.arm import HttpResult
from gap17_sandbox.config import parse_config
from gap17_sandbox.errors import EXIT_OK, EXIT_TEARDOWN_INCOMPLETE, ConfigError, SafetyError
from gap17_sandbox.landing_zone import (
    LzContext,
    open_ledger,
    parse_landing_zone,
    run_apply,
    run_destroy,
)
from gap17_sandbox.logs import JsonLogger

ROOT = Path(__file__).resolve().parents[2]
NEW_SUB = "11111111-1111-1111-1111-111111111111"
NEW_SUB2 = "22222222-2222-2222-2222-222222222222"
ADOPT_P = "00000000-0000-0000-0000-0000000000aa"
ADOPT_C = "00000000-0000-0000-0000-0000000000bb"
PRINCIPAL = "33333333-3333-3333-3333-333333333333"
SCOPE = "/providers/Microsoft.Billing/billingAccounts/a1/billingProfiles/p1/invoiceSections/s1"


def _res(status: int, body: Any = None) -> HttpResult:
    data = json.dumps(body).encode() if body is not None else b""
    return HttpResult(status, {"x-ms-request-id": str(uuid.uuid4())}, data)


@dataclass
class LzArm:
    """Enough ARM for the landing zone: aliases, subscriptions, tags, providers, RBAC, SKUs, usages, cancel."""

    store: dict[str, dict[str, Any]] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)
    registered: set[tuple[str, str]] = field(default_factory=set)
    resource_groups: list[str] = field(default_factory=list)
    family_free: int = 10
    zones: tuple[str, ...] = ("1", "2", "3")
    alias_subs: list[str] = field(default_factory=lambda: [NEW_SUB, NEW_SUB2])

    def send(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> HttpResult:
        path = urlparse(url).path
        low = path.lower()
        self.calls.append((method, path))
        payload = json.loads(body) if body else {}
        if method == "PATCH":
            return _res(200, payload)
        if method == "POST":
            m = re.match(r"/subscriptions/([^/]+)/providers/([^/]+)/register$", path)
            if m:
                self.registered.add((m.group(1), m.group(2)))
            return _res(200, {})
        if method == "PUT":
            created = path not in self.store
            if "/aliases/" in low and created:
                payload.setdefault("properties", {}).update(
                    {"subscriptionId": self.alias_subs.pop(0), "provisioningState": "Succeeded"}
                )
            payload.setdefault("properties", {}).setdefault("provisioningState", "Succeeded")
            if low.endswith("/userassignedidentities/" + path.rsplit("/", 1)[-1].lower()):
                payload["properties"].update({"principalId": str(uuid.uuid4()), "clientId": str(uuid.uuid4())})
            payload["id"] = path
            self.store[path] = payload
            return _res(201 if created else 200, payload)
        if method == "DELETE":
            return _res(200 if self.store.pop(path, None) is not None else 404)
        # GET
        if path == "/subscriptions":
            return _res(200, {"value": []})
        if re.fullmatch(r"/subscriptions/[^/]+", path):
            return _res(200, {"subscriptionId": path.rsplit("/", 1)[-1], "state": "Enabled"})
        m = re.fullmatch(r"/subscriptions/([^/]+)/providers/([^/]+)", path)
        if m:
            state = "Registered" if (m.group(1), m.group(2)) in self.registered else "NotRegistered"
            return _res(200, {"namespace": m.group(2), "registrationState": state})
        if low.endswith("/providers/microsoft.compute/skus"):
            sku = {
                "resourceType": "virtualMachines",
                "name": "Standard_D2s_v5",
                "family": "standardDSv5Family",
                "capabilities": [{"name": "vCPUs", "value": "2"}],
                "locationInfo": [{"location": "eastus2", "zones": list(self.zones)}],
                "restrictions": [],
            }
            return _res(200, {"value": [sku]})
        if low.endswith("/usages"):
            return _res(
                200,
                {
                    "value": [
                        {"name": {"value": "standardDSv5Family"}, "limit": self.family_free, "currentValue": 0},
                        {"name": {"value": "cores"}, "limit": 100, "currentValue": 0},
                    ]
                },
            )
        if low.endswith("/resourcegroups"):
            return _res(200, {"value": [{"name": n} for n in self.resource_groups]})
        if path in self.store:
            return _res(200, self.store[path])
        return _res(404, {"error": {"code": "NotFound", "message": path}})


def raw_lz(tmp: Path, **sections: dict[str, Any]) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "landing_zone": {
            "name_suffix": "t01",
            "runs_dir": str(tmp / "runs"),
            "sandbox_config": str(tmp / "sandbox.toml"),
        },
        "billing": {"billing_scope": SCOPE, "workload": "DevTest"},
        "runner": {"principal_id": PRINCIPAL},
        "sandbox": {"location": "eastus2", "zone": "1", "sku": "Standard_D2s_v5", "capacity": 1},
        "retry": {"base_seconds": 0.01, "max_backoff_seconds": 0.02, "max_attempts": 3},
    }
    for name, table in sections.items():
        raw.setdefault(name, {}).update(table)
    return raw


def make_ctx(raw: dict[str, Any], arm: LzArm) -> LzContext:
    cfg = parse_landing_zone(raw)
    state = open_ledger(cfg, raw, create=True)
    log = JsonLogger(cfg.ledger_id, stream=io.StringIO())
    return LzContext(cfg, state, log, transport_factory=lambda: arm, sleep=lambda _s: None)


# -- config --------------------------------------------------------------------------------------------------
def test_example_config_parses() -> None:
    raw = tomllib.loads((ROOT / "deploy/sandbox/landing-zone.example.toml").read_text("utf-8"))
    with pytest.raises(ConfigError, match="billing_scope is required"):
        parse_landing_zone(raw)  # example creates both subscriptions but ships without a billing scope
    raw["provider"]["existing_subscription_id"] = ADOPT_P
    raw["consumer"]["existing_subscription_id"] = ADOPT_C
    cfg = parse_landing_zone(raw)
    assert cfg.billing_scope is None and cfg.suffix == "vr01"


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ({"billing": {"billing_scope": "/subscriptions/x"}}, "billing_scope must be"),
        ({"landing_zone": {"name_suffix": "Bad_Suffix"}}, "name_suffix"),
        ({"provider": {"enabled": False}}, "cannot be disabled"),
        (
            {"provider": {"existing_subscription_id": ADOPT_P}, "consumer": {"existing_subscription_id": ADOPT_P}},
            "must be different",
        ),
        ({"ci": {"enabled": True}}, "ci.subject is required"),
        ({"billing": {"workload": "Prod"}}, "workload"),
        ({"sandbox": {"zone": "4"}}, "zone"),
    ],
)
def test_config_rejects(tmp_path: Path, patch: dict[str, dict[str, Any]], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_landing_zone(raw_lz(tmp_path, **patch))


def test_adopt_needs_no_billing_scope(tmp_path: Path) -> None:
    raw = raw_lz(
        tmp_path, provider={"existing_subscription_id": ADOPT_P}, consumer={"existing_subscription_id": ADOPT_C}
    )
    del raw["billing"]
    assert parse_landing_zone(raw).billing_scope is None


# -- apply ---------------------------------------------------------------------------------------------------
def test_apply_creates_aliases_and_is_idempotent(tmp_path: Path) -> None:
    arm = LzArm()
    raw = raw_lz(tmp_path)
    result = run_apply(make_ctx(raw, arm))
    assert result.subscriptions == {"provider": NEW_SUB, "consumer": NEW_SUB2}
    assert result.quota_warnings == []
    alias_puts = [p for m, p in arm.calls if m == "PUT" and "/aliases/" in p]
    assert len(alias_puts) == 2
    assert ("POST", f"/subscriptions/{NEW_SUB}/providers/Microsoft.Compute/register") in arm.calls
    sandbox = parse_config(tomllib.loads((tmp_path / "sandbox.toml").read_text("utf-8")))
    assert sandbox.azure.provider_subscription_id == NEW_SUB
    # Re-run: no new alias PUT, no provider re-register, sandbox.toml unchanged (no --force needed).
    arm.calls.clear()
    again = run_apply(make_ctx(raw, arm))
    assert again.subscriptions == result.subscriptions
    assert not [p for m, p in arm.calls if m == "PUT" and "/aliases/" in p]
    assert not [p for m, p in arm.calls if m == "POST" and p.endswith("/register")]


def test_adopt_makes_no_alias_call_and_destroy_keeps_subscriptions(tmp_path: Path) -> None:
    arm = LzArm()
    raw = raw_lz(
        tmp_path, provider={"existing_subscription_id": ADOPT_P}, consumer={"existing_subscription_id": ADOPT_C}
    )
    run_apply(make_ctx(raw, arm))
    assert not [p for _, p in arm.calls if "/aliases/" in p]
    outcomes = run_destroy(make_ctx(raw, arm), dry_run=False, cancel_subscriptions=True, confirmed=frozenset())
    subs = [o for o in outcomes if o.kind == "subscription"]
    assert {o.result for o in subs} == {"kept"}
    assert not [p for m, p in arm.calls if p.endswith("/cancel")]
    assert all(o.ok for o in outcomes)


def test_preexisting_alias_is_never_cancelled(tmp_path: Path) -> None:
    arm = LzArm()
    alias = "/providers/Microsoft.Subscription/aliases/acrme-sbx-provider-t01"
    arm.store[alias] = {"properties": {"subscriptionId": NEW_SUB, "provisioningState": "Succeeded"}}
    raw = raw_lz(tmp_path, consumer={"enabled": False})
    run_apply(make_ctx(raw, arm))
    outcomes = run_destroy(make_ctx(raw, arm), dry_run=False, cancel_subscriptions=True, confirmed=frozenset({NEW_SUB}))
    assert [o.result for o in outcomes if o.kind == "subscription"] == ["kept"]


def test_foreign_role_assignment_is_refused(tmp_path: Path) -> None:
    arm = LzArm()
    raw = raw_lz(
        tmp_path, provider={"existing_subscription_id": ADOPT_P}, consumer={"existing_subscription_id": ADOPT_C}
    )
    ctx = make_ctx(raw, arm)
    run_apply(ctx)
    ra = next(p for m, p in arm.calls if m == "PUT" and "/roleAssignments/" in p)
    arm.store[ra]["properties"]["description"] = "someone else"
    with pytest.raises(SafetyError):
        run_apply(make_ctx(raw, arm))


def test_quota_and_zone_warnings_do_not_block(tmp_path: Path) -> None:
    arm = LzArm(family_free=1, zones=("2", "3"))
    raw = raw_lz(tmp_path, consumer={"enabled": False})
    result = run_apply(make_ctx(raw, arm))
    joined = "\n".join(result.quota_warnings)
    assert "logical zone 1" in joined and "standardDSv5Family quota" in joined
    assert (tmp_path / "sandbox.toml").is_file()


def test_sandbox_toml_needs_force_and_keeps_backup(tmp_path: Path) -> None:
    arm = LzArm()
    raw = raw_lz(tmp_path, consumer={"enabled": False})
    (tmp_path / "sandbox.toml").write_text("# hand-written\n", "utf-8")
    with pytest.raises(ConfigError):
        run_apply(make_ctx(raw, arm))
    run_apply(make_ctx(raw, arm), force=True)
    backups = list(tmp_path.glob("sandbox.toml.bak-*"))
    assert len(backups) == 1 and backups[0].read_text("utf-8") == "# hand-written\n"


# -- destroy -------------------------------------------------------------------------------------------------
def test_destroy_cancel_requires_flag_confirmation_and_empty_subscription(tmp_path: Path) -> None:
    arm = LzArm()
    raw = raw_lz(tmp_path, consumer={"enabled": False})
    run_apply(make_ctx(raw, arm))

    dry = run_destroy(make_ctx(raw, arm), dry_run=True, cancel_subscriptions=True, confirmed=frozenset({NEW_SUB}))
    assert any(o.result == "would-cancel" for o in dry)
    writes_before = [c for c in arm.calls if c[0] in {"DELETE", "PATCH", "POST"}]

    unconfirmed = run_destroy(make_ctx(raw, arm), dry_run=True, cancel_subscriptions=True)
    assert any(o.result == "refused" for o in unconfirmed)
    assert [c for c in arm.calls if c[0] in {"DELETE", "PATCH", "POST"}] == writes_before  # dry runs never write

    arm.resource_groups = ["rg-left-over"]
    blocked = run_destroy(make_ctx(raw, arm), dry_run=False, cancel_subscriptions=True, confirmed=frozenset({NEW_SUB}))
    assert any(o.result == "refused" and "rg-left-over" in o.detail for o in blocked)
    assert not [p for _, p in arm.calls if p.endswith("/cancel")]

    arm.resource_groups = []
    done = run_destroy(make_ctx(raw, arm), dry_run=False, cancel_subscriptions=True, confirmed=frozenset({NEW_SUB}))
    assert any(o.result == "cancelled" for o in done)
    assert ("POST", f"/subscriptions/{NEW_SUB}/providers/Microsoft.Subscription/cancel") in arm.calls
    assert ("DELETE", "/providers/Microsoft.Subscription/aliases/acrme-sbx-provider-t01") in arm.calls


# -- CLI -----------------------------------------------------------------------------------------------------
def _write(tmp: Path, raw: dict[str, Any]) -> Path:
    def fmt(v: Any) -> str:
        if isinstance(v, dict):
            return "{ " + ", ".join(f"{k} = {fmt(x)}" for k, x in v.items()) + " }"
        return json.dumps(v)

    text = "\n".join(f"[{s}]\n" + "\n".join(f"{k} = {fmt(v)}" for k, v in t.items()) for s, t in raw.items())
    path = tmp / "lz.toml"
    path.write_text(text + "\n", "utf-8")
    return path


def test_cli_plan_and_dry_run_make_no_calls(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def boom() -> Any:
        raise AssertionError("no transport in plan mode")

    original = LzContext.transport_factory
    path = _write(tmp_path, raw_lz(tmp_path))
    try:
        LzContext.transport_factory = boom  # type: ignore[assignment,method-assign]
        assert cli.main(["landing-zone", "plan", "--config", str(path)]) == EXIT_OK
        assert cli.main(["landing-zone", "apply", "--dry-run", "--config", str(path)]) == EXIT_OK
    finally:
        LzContext.transport_factory = original  # type: ignore[method-assign]
    out = capsys.readouterr().out
    assert "acrme-sbx-provider-t01" in out and not (tmp_path / "sandbox.toml").exists()


def test_cli_destroy_exit_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    arm = LzArm()
    raw = raw_lz(tmp_path, consumer={"enabled": False})
    run_apply(make_ctx(raw, arm))
    path = _write(tmp_path, raw)
    monkeypatch.setattr(landing_zone, "AzureCoreTransport", lambda _ua: arm)
    argv = ["landing-zone", "destroy", "--config", str(path), "--cancel-subscriptions"]
    assert cli.main(argv) == EXIT_TEARDOWN_INCOMPLETE  # cancel requested but not confirmed -> refused
    assert cli.main([*argv, "--confirm-subscription", NEW_SUB]) == EXIT_OK


def test_status_without_ledger_is_config_error(tmp_path: Path) -> None:
    cfg = parse_landing_zone(raw_lz(tmp_path))
    with pytest.raises(ConfigError):
        open_ledger(cfg, {}, create=False)
