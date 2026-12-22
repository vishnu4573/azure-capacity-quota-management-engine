"""Sandbox landing zone: the subscriptions and tenant-level prerequisites the sandbox suite runs in.

Run once, before ``sandbox-suite.sh``. For each role (``provider`` = platform-capacity / CRG owner,
``consumer`` = Prod-like workload subscription, optional) it either **adopts** an existing subscription or
**creates** one through the Subscription Alias API, then tags it, optionally places it in a management group,
registers the resource providers the suite needs, grants the runner principal its roles, optionally creates a
CI identity with an OIDC federated credential, checks SKU availability and vCPU quota (warn only), and writes
``deploy/sandbox/sandbox.toml``. ``destroy`` reverses it; it cancels only subscriptions this tool created, and
only with ``--cancel-subscriptions`` plus a typed ``--confirm-subscription <id>`` per subscription.

Binding rule 1 (technical reason for REST instead of a CRD): nothing here can be a Kubernetes resource. No
cluster exists yet, and subscription creation, billing scopes and management-group placement are tenant-level
ARM operations that Azure Service Operator does not model (it needs a subscription to live in).
Binding rule 2 scope: this runs under the operator's own credential (``DefaultAzureCredential``); it is an
operator tool, not a runtime component and not something the agent runs against live Azure.

API versions (binding rule 3, Microsoft Learn REST references):
Microsoft.Subscription aliases / cancel 2021-10-01; Microsoft.Management managementGroups/subscriptions
2023-04-01; providers, resource groups, subscriptions and tags-at-scope (PATCH Merge/Delete) 2021-04-01;
role assignments 2022-04-01; user-assigned identities and federatedIdentityCredentials 2024-11-30;
Microsoft.Compute usages 2024-03-01; Microsoft.Compute skus 2021-07-01.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from gap17_sandbox import __version__
from gap17_sandbox.arm import ArmClient, ArmError, AzureCoreTransport, HttpResult, Transport
from gap17_sandbox.config import _REGION_RE, _SKU_RE, DEFAULT_SKU, GUID_RE, MAX_CAPACITY, RetrySettings
from gap17_sandbox.errors import EXIT_OK, EXIT_TEARDOWN_INCOMPLETE, ConfigError, OperationError, SafetyError
from gap17_sandbox.logs import JsonLogger
from gap17_sandbox.resources import (
    API_AUTHZ,
    API_COMPUTE,
    API_MSI,
    API_RESOURCES,
    CONTRIBUTOR_GUID,
    TAG_SUITE,
    TAG_SUITE_VALUE,
    deterministic_guid,
    marker,
)
from gap17_sandbox.state import ResourceRecord, RunState

API_SUBSCRIPTION: Final = "2021-10-01"
API_MGMT_GROUPS: Final = "2023-04-01"
API_SKUS: Final = "2021-07-01"

OWNER_GUID: Final = "8e3af657-a8ff-443c-a75c-2fe8c4bcb635"
USER_ACCESS_ADMIN_GUID: Final = "18d7d88d-d35e-4fb5-a5c3-7773c20a72d9"
ROLE_MODELS: Final = {"owner": (OWNER_GUID,), "contributor_uaa": (CONTRIBUTOR_GUID, USER_ACCESS_ADMIN_GUID)}

TAG_LANDING_ZONE: Final = "acrme-landing-zone"
TAG_ROLE: Final = "acrme-subscription-role"
BASE_PROVIDERS: Final = ("Microsoft.Compute", "Microsoft.ManagedIdentity")
AKS_PROVIDERS: Final = ("Microsoft.ContainerService", "Microsoft.Network")
# New subscriptions and new principals take minutes to replicate; these codes are retried (bounded, jittered).
NEW_SUB_RETRY: Final = frozenset({"SubscriptionNotFound", "AuthorizationFailed", "InvalidAuthenticationToken"})
PRINCIPAL_RETRY: Final = frozenset({"PrincipalNotFound"})

_SUFFIX_RE: Final = re.compile(r"^[a-z][a-z0-9]{1,11}$")
_NAMESPACE_RE: Final = re.compile(r"^[A-Za-z]+\.[A-Za-z.]+$")
_MG_RE: Final = re.compile(r"^[A-Za-z0-9\-_().]{1,90}$")
_BILLING_RE: Final = re.compile(
    r"^/providers/Microsoft\.Billing/billingAccounts/[^/]+/"
    r"(billingProfiles/[^/]+/invoiceSections/[^/]+|enrollmentAccounts/[^/]+|customers/[^/]+)$",
    re.IGNORECASE,
)
_RG_RE: Final = re.compile(r"^[A-Za-z0-9\-_.()]{1,90}$")
_IDENTITY_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-_]{2,127}$")
ROLES: Final = ("provider", "consumer")


# -- configuration -------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class SubscriptionSpec:
    role: str
    enabled: bool
    existing_subscription_id: str | None
    display_name: str


@dataclass(frozen=True)
class CiSettings:
    enabled: bool = False
    resource_group: str = "rg-acrme-sbx-ci"
    identity_name: str = "id-acrme-sbx-ci"
    issuer: str = "https://token.actions.githubusercontent.com"
    subject: str = ""
    audience: str = "api://AzureADTokenExchange"


@dataclass(frozen=True)
class LandingZoneConfig:
    suffix: str
    runs_dir: Path
    sandbox_config: Path
    provider: SubscriptionSpec
    consumer: SubscriptionSpec
    billing_scope: str | None = None
    workload: str = "Production"
    management_group_id: str | None = None
    subscription_owner_id: str | None = None
    tags: dict[str, str] = field(default_factory=dict)
    extra_providers: tuple[str, ...] = ()
    runner_principal_id: str | None = None
    runner_principal_type: str = "User"
    runner_role_model: str = "owner"
    ci: CiSettings = field(default_factory=CiSettings)
    location: str = "eastus2"
    zone: str | None = None
    sku: str = DEFAULT_SKU
    capacity: int = 1
    create_aks: bool = False
    poll_timeout_seconds: int = 1800
    retry: RetrySettings = field(default_factory=RetrySettings)

    @property
    def ledger_id(self) -> str:
        return f"landing-zone-{self.suffix}"

    @property
    def run_dir(self) -> Path:
        return self.runs_dir / self.ledger_id

    def specs(self) -> list[SubscriptionSpec]:
        return [s for s in (self.provider, self.consumer) if s.enabled]

    def alias_name(self, role: str) -> str:
        return f"acrme-sbx-{role}-{self.suffix}"

    def providers(self) -> tuple[str, ...]:
        names = list(BASE_PROVIDERS) + (list(AKS_PROVIDERS) if self.create_aks else []) + list(self.extra_providers)
        return tuple(dict.fromkeys(names))  # ordered, de-duplicated


def _table(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] must be a table")
    return value


def _str(table: dict[str, Any], key: str, default: str | None = None) -> str | None:
    value = table.get(key, default)
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{key} must be a string")
    return value.strip()


def _flag(table: dict[str, Any], key: str, default: bool) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{key} must be true or false")
    return value


def _integer(table: dict[str, Any], key: str, default: int, low: int, high: int) -> int:
    value = table.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ConfigError(f"{key} must be an integer between {low} and {high}")
    return value


def _guid(table: dict[str, Any], key: str, where: str) -> str | None:
    value = _str(table, key)
    if value is not None and not GUID_RE.match(value):
        raise ConfigError(f"{where}.{key} must be a GUID or empty")
    return value.lower() if value else None


def _spec(raw: dict[str, Any], role: str, default_enabled: bool) -> SubscriptionSpec:
    table = _table(raw, role)
    return SubscriptionSpec(
        role=role,
        enabled=_flag(table, "enabled", default_enabled),
        existing_subscription_id=_guid(table, "existing_subscription_id", role),
        display_name=_str(table, "display_name") or f"acrme-sandbox-{role}",
    )


def parse_landing_zone(raw: dict[str, Any], *, base_dir: Path | None = None) -> LandingZoneConfig:
    """Validate a parsed ``landing-zone.toml``. Every problem raises ``ConfigError`` (exit code 2)."""
    lz = _table(raw, "landing_zone")
    billing = _table(raw, "billing")
    gov = _table(raw, "governance")
    runner = _table(raw, "runner")
    ci_raw = _table(raw, "ci")
    sbx = _table(raw, "sandbox")
    retry_raw = _table(raw, "retry")

    suffix = _str(lz, "name_suffix")
    if suffix is None or not _SUFFIX_RE.match(suffix):
        raise ConfigError("landing_zone.name_suffix must be 2-12 lowercase letters/digits, starting with a letter")

    def _path(key: str, default: str) -> Path:
        path = Path(_str(lz, key) or default)
        return base_dir / path if not path.is_absolute() and base_dir is not None else path

    provider = _spec(raw, "provider", True)
    if not provider.enabled:
        raise ConfigError("[provider] cannot be disabled: the sandbox suite needs a provider subscription")
    consumer = _spec(raw, "consumer", True)
    if (
        consumer.enabled
        and provider.existing_subscription_id
        and provider.existing_subscription_id == consumer.existing_subscription_id
    ):
        raise ConfigError("provider and consumer must be different subscriptions (CRG sharing needs two)")

    scope = _str(billing, "billing_scope")
    if scope is not None and not _BILLING_RE.match(scope):
        raise ConfigError(
            "billing.billing_scope must be an MCA invoice section, EA enrollment account or MPA customer scope "
            "(/providers/Microsoft.Billing/billingAccounts/...)"
        )
    creates = [s.role for s in (provider, consumer) if s.enabled and s.existing_subscription_id is None]
    if creates and scope is None:
        raise ConfigError(
            f"billing.billing_scope is required to create the {', '.join(creates)} subscription(s); "
            "or set existing_subscription_id to adopt subscriptions you already have"
        )
    workload = _str(billing, "workload") or "Production"
    if workload not in {"Production", "DevTest"}:
        raise ConfigError("billing.workload must be 'Production' or 'DevTest'")

    mg = _str(gov, "management_group_id")
    if mg is not None and not _MG_RE.match(mg):
        raise ConfigError("governance.management_group_id must be a management group ID (name), not a path")
    tags_raw = gov.get("tags", {})
    if not isinstance(tags_raw, dict) or not all(isinstance(v, str) for v in tags_raw.values()):
        raise ConfigError("governance.tags must be a table of string values")
    tags = {str(k): v for k, v in tags_raw.items() if v != ""}
    if len(tags) > 40:
        raise ConfigError("governance.tags: at most 40 tags (Azure allows 50 including the tool's own)")

    extra = _table(raw, "providers").get("extra", [])
    if not isinstance(extra, list) or not all(isinstance(n, str) and _NAMESPACE_RE.match(n) for n in extra):
        raise ConfigError("providers.extra must be a list of namespaces such as 'Microsoft.Quota'")

    principal_type = _str(runner, "principal_type") or "User"
    if principal_type not in {"User", "ServicePrincipal", "Group"}:
        raise ConfigError("runner.principal_type must be User, ServicePrincipal or Group")
    role_model = _str(runner, "role_model") or "owner"
    if role_model not in ROLE_MODELS:
        raise ConfigError(f"runner.role_model must be one of {', '.join(ROLE_MODELS)}")

    ci = CiSettings(
        enabled=_flag(ci_raw, "enabled", False),
        resource_group=_str(ci_raw, "resource_group") or CiSettings.resource_group,
        identity_name=_str(ci_raw, "identity_name") or CiSettings.identity_name,
        issuer=_str(ci_raw, "issuer") or CiSettings.issuer,
        subject=_str(ci_raw, "subject") or "",
        audience=_str(ci_raw, "audience") or CiSettings.audience,
    )
    if ci.enabled:
        if not ci.subject:
            raise ConfigError("ci.subject is required when ci.enabled (e.g. repo:<owner>/<repo>:environment:sandbox)")
        if not ci.issuer.startswith("https://"):
            raise ConfigError("ci.issuer must be an https:// OIDC issuer URL")
        if not _RG_RE.match(ci.resource_group) or not _IDENTITY_RE.match(ci.identity_name):
            raise ConfigError("ci.resource_group / ci.identity_name contain characters Azure does not allow")

    location = _str(sbx, "location") or "eastus2"
    if not _REGION_RE.match(location):
        raise ConfigError("sandbox.location must be an Azure region name such as 'eastus2'")
    zone = _str(sbx, "zone")
    if zone is not None and zone not in {"1", "2", "3"}:
        raise ConfigError("sandbox.zone must be '1', '2', '3' or empty")
    sku = _str(sbx, "sku") or DEFAULT_SKU
    if not _SKU_RE.match(sku):
        raise ConfigError("sandbox.sku must be a VM size such as 'Standard_D2s_v5'")

    retry = RetrySettings(
        base_seconds=float(retry_raw.get("base_seconds", 2.0)),
        max_backoff_seconds=float(retry_raw.get("max_backoff_seconds", 60.0)),
        max_attempts=_integer(retry_raw, "max_attempts", 6, 1, 12),
    )
    if not 0 < retry.base_seconds <= retry.max_backoff_seconds <= 600:
        raise ConfigError("retry: need 0 < base_seconds <= max_backoff_seconds <= 600")

    return LandingZoneConfig(
        suffix=suffix,
        runs_dir=_path("runs_dir", ".sandbox-runs"),
        sandbox_config=_path("sandbox_config", "deploy/sandbox/sandbox.toml"),
        provider=provider,
        consumer=consumer,
        billing_scope=scope,
        workload=workload,
        management_group_id=mg,
        subscription_owner_id=_guid(gov, "subscription_owner_id", "governance"),
        tags=tags,
        extra_providers=tuple(extra),
        runner_principal_id=_guid(runner, "principal_id", "runner"),
        runner_principal_type=principal_type,
        runner_role_model=role_model,
        ci=ci,
        location=location,
        zone=zone,
        sku=sku,
        capacity=_integer(sbx, "capacity", 1, 1, MAX_CAPACITY),
        create_aks=_flag(sbx, "create_aks", False),
        poll_timeout_seconds=_integer(lz, "poll_timeout_seconds", 1800, 60, 7200),
        retry=retry,
    )


def read_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    try:
        return tomllib.loads(path.read_text("utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc


# -- context -------------------------------------------------------------------------------------------------
@dataclass
class LzContext:
    cfg: LandingZoneConfig
    state: RunState
    log: JsonLogger
    transport_factory: Callable[[], Transport] | None = None
    sleep: Callable[[float], None] | None = None
    monotonic: Callable[[], float] | None = None
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    _arm: ArmClient | None = field(default=None, init=False, repr=False)

    @property
    def arm(self) -> ArmClient:
        """Built on first use, so plan / --dry-run never creates a credential or touches the network."""
        if self._arm is None:
            factory = self.transport_factory or (lambda: AzureCoreTransport(f"acrme-gap17-landing-zone/{__version__}"))
            kwargs: dict[str, Any] = {}
            if self.sleep is not None:
                kwargs["sleep"] = self.sleep
            if self.monotonic is not None:
                kwargs["monotonic"] = self.monotonic
            self._arm = ArmClient(factory(), self.cfg.retry, self.log, **kwargs)
        return self._arm

    @property
    def marker(self) -> str:
        return marker(self.cfg.ledger_id)

    def tag_map(self, role: str) -> dict[str, str]:
        return {
            **self.cfg.tags,
            TAG_SUITE: TAG_SUITE_VALUE,
            TAG_LANDING_ZONE: self.cfg.suffix,
            TAG_ROLE: role,
        }

    def evidence(self, kind: str, resource_id: str, result: HttpResult | None, **extra: Any) -> None:
        directory = self.cfg.run_dir / "evidence"
        directory.mkdir(parents=True, exist_ok=True)
        seq = len(list(directory.glob("*.json"))) + 1
        leaf = resource_id.rstrip("/").rsplit("/", 1)[-1] or kind
        payload: dict[str, Any] = {"kind": kind, "resource_id": resource_id, **extra}
        if result is not None:
            payload["status"] = result.status
            payload["x-ms-request-id"] = result.header("x-ms-request-id")
            payload["body"] = result.json()
        from gap17_sandbox.logs import redact

        path = directory / f"{seq:02d}-{kind}-{leaf}.json"
        path.write_text(json.dumps(redact(payload), indent=2, sort_keys=True) + "\n", "utf-8")


def open_ledger(cfg: LandingZoneConfig, raw: dict[str, Any], *, create: bool) -> RunState:
    """The landing-zone ledger is reused across ``apply`` re-runs (resume) and read by ``destroy``."""
    run_dir = cfg.run_dir
    if (run_dir / "state.json").is_file():
        state = RunState.load(run_dir)
        state.config = raw
        state.save()
        return state
    if not create:
        raise ConfigError(f"no landing-zone ledger at {run_dir}/state.json (nothing was applied with this suffix)")
    run_dir.mkdir(parents=True, exist_ok=True)
    return RunState.new(cfg.ledger_id, 1, raw, run_dir)


# -- plan ----------------------------------------------------------------------------------------------------
def describe_plan(cfg: LandingZoneConfig) -> list[str]:
    steps: list[str] = ["preflight: GET /subscriptions (credential + tenant check)"]
    for spec in cfg.specs():
        if spec.existing_subscription_id:
            steps.append(f"{spec.role}: adopt existing subscription {spec.existing_subscription_id} (never cancelled)")
            if cfg.management_group_id:
                steps.append(f"{spec.role}: place in management group {cfg.management_group_id}")
        else:
            steps.append(
                f"{spec.role}: create subscription '{spec.display_name}' via alias {cfg.alias_name(spec.role)} "
                f"(workload={cfg.workload}, billing scope from config"
                + (f", management group {cfg.management_group_id}" if cfg.management_group_id else "")
                + ")"
            )
        steps.append(f"{spec.role}: merge tags {sorted(set(cfg.tags) | {TAG_SUITE, TAG_LANDING_ZONE, TAG_ROLE})}")
        steps.append(f"{spec.role}: register providers {', '.join(cfg.providers())}")
        if cfg.runner_principal_id:
            roles = "Owner" if cfg.runner_role_model == "owner" else "Contributor + User Access Administrator"
            steps.append(f"{spec.role}: assign {roles} to runner {cfg.runner_principal_id}")
    if cfg.ci.enabled:
        steps.append(
            f"provider: CI identity {cfg.ci.resource_group}/{cfg.ci.identity_name} + federated credential "
            f"(issuer={cfg.ci.issuer}, subject={cfg.ci.subject}) + role assignments on every subscription"
        )
    steps.append(f"quota: {cfg.sku} x{cfg.capacity} in {cfg.location}" + (f" zone {cfg.zone}" if cfg.zone else ""))
    steps.append(f"write {cfg.sandbox_config} (backup + --force required to replace a different file)")
    return steps


# -- apply ---------------------------------------------------------------------------------------------------
@dataclass
class ApplyResult:
    subscriptions: dict[str, str] = field(default_factory=dict)
    quota_warnings: list[str] = field(default_factory=list)
    sandbox_config: str = ""
    ci: dict[str, str] = field(default_factory=dict)


def run_apply(ctx: LzContext, *, force: bool = False) -> ApplyResult:
    cfg, log = ctx.cfg, ctx.log
    result = ApplyResult()
    log.info("landing_zone.apply.start", suffix=cfg.suffix, roles=[s.role for s in cfg.specs()])
    _preflight(ctx)
    for spec in cfg.specs():
        sub_id, created = _ensure_subscription(ctx, spec)
        result.subscriptions[spec.role] = sub_id
        retry_codes = NEW_SUB_RETRY if created else frozenset()
        _tag_subscription(ctx, spec.role, sub_id, retry_codes)
        if spec.existing_subscription_id and cfg.management_group_id:
            _place_in_management_group(ctx, sub_id, retry_codes)
        for namespace in cfg.providers():
            _register_provider(ctx, sub_id, namespace, retry_codes)
        if cfg.runner_principal_id:
            for role_guid in ROLE_MODELS[cfg.runner_role_model]:
                _assign_role(ctx, sub_id, role_guid, cfg.runner_principal_id, cfg.runner_principal_type, retry_codes)
        ctx.state.set_phase(f"subscription.{spec.role}", "ready")
    if cfg.ci.enabled:
        result.ci = _ensure_ci_identity(ctx, result.subscriptions)
    result.quota_warnings = check_quota(ctx, result.subscriptions)
    result.sandbox_config = str(write_sandbox_config(cfg, result.subscriptions, force=force, now=ctx.now()))
    ctx.state.outputs.update({f"{k}_subscription_id": v for k, v in result.subscriptions.items()})
    ctx.state.outputs["sandbox_config"] = result.sandbox_config
    ctx.state.probes["quota_warnings"] = result.quota_warnings
    ctx.state.set_phase("apply", "complete")
    log.info("landing_zone.apply.complete", subscriptions=result.subscriptions, warnings=len(result.quota_warnings))
    return result


def _preflight(ctx: LzContext) -> None:
    subs = ctx.arm.list("/subscriptions", API_RESOURCES)
    ctx.log.info("landing_zone.preflight", visible_subscriptions=len(subs))


def _subscription_state(ctx: LzContext, sub_id: str, retry_codes: frozenset[str]) -> str:
    result = ctx.arm.request("GET", ctx.arm.url(f"/subscriptions/{sub_id}", API_RESOURCES), retry_codes=retry_codes)
    if result.status == 404:
        raise OperationError(f"subscription {sub_id} not found or not visible to this identity")
    if result.status >= 300:
        raise ArmError(f"GET /subscriptions/{sub_id}", result, result.error_message())
    return str(result.json().get("state", ""))


def _ensure_subscription(ctx: LzContext, spec: SubscriptionSpec) -> tuple[str, bool]:
    """Return ``(subscription_id, created_by_this_tool)``. Idempotent: an existing alias is read, not re-created."""
    cfg, state = ctx.cfg, ctx.state
    if spec.existing_subscription_id:
        sub_id = spec.existing_subscription_id
        sub_state = _subscription_state(ctx, sub_id, frozenset())
        if sub_state.lower() != "enabled":
            raise OperationError(f"{spec.role} subscription {sub_id} is '{sub_state}', expected 'Enabled'")
        state.record(
            ResourceRecord(
                kind="subscription",
                id=f"/subscriptions/{sub_id}",
                created=False,
                subscription_id=sub_id,
                extra={"role": spec.role, "mode": "adopted"},
            )
        )
        ctx.log.info("landing_zone.subscription.adopted", role=spec.role, subscription_id=sub_id)
        return sub_id, False

    alias_path = f"/providers/Microsoft.Subscription/aliases/{cfg.alias_name(spec.role)}"
    ledger = state.find("subscription_alias", alias_path)
    existing = ctx.arm.get(alias_path, API_SUBSCRIPTION)
    if existing is None:
        # Ledger first, then the call: a crash between them still leaves a record destroy can act on.
        ledger = state.record(
            ResourceRecord(
                kind="subscription_alias",
                id=alias_path,
                api_version=API_SUBSCRIPTION,
                created=True,
                extra={"role": spec.role},
            )
        )
        body = alias_body(cfg, spec, ctx.tag_map(spec.role))
        ctx.log.info("landing_zone.subscription.creating", role=spec.role, alias=alias_path, workload=cfg.workload)
        response = ctx.arm.put(alias_path, API_SUBSCRIPTION, body, timeout_s=cfg.poll_timeout_seconds)
    else:
        if ledger is None:
            # Alias exists but this ledger never created it: treat as adopted so destroy never cancels it.
            ledger = state.record(
                ResourceRecord(
                    kind="subscription_alias",
                    id=alias_path,
                    api_version=API_SUBSCRIPTION,
                    created=False,
                    extra={"role": spec.role, "note": "pre-existing alias"},
                )
            )
            ctx.log.warning("landing_zone.subscription.alias_preexisting", role=spec.role, alias=alias_path)
        response = existing
        props = existing.json().get("properties", {})
        if str(props.get("provisioningState", "")).lower() != "succeeded":
            response = ctx.arm._await_provisioned(alias_path, API_SUBSCRIPTION, cfg.poll_timeout_seconds) or existing
    props = response.json().get("properties", {})
    sub_id = str(props.get("subscriptionId", "")).lower() if isinstance(props, dict) else ""
    if not GUID_RE.match(sub_id):
        raise OperationError(f"alias {alias_path} returned no subscriptionId (provisioningState={props!r})")
    ctx.evidence("subscription_alias", alias_path, response, role=spec.role)
    ledger.extra["subscription_id"] = sub_id
    state.record(
        ResourceRecord(
            kind="subscription",
            id=f"/subscriptions/{sub_id}",
            created=ledger.created,
            subscription_id=sub_id,
            extra={"role": spec.role, "mode": "alias", "alias": alias_path},
        )
    )
    _subscription_state(ctx, sub_id, NEW_SUB_RETRY)  # waits (bounded) until the new subscription is visible
    ctx.log.info("landing_zone.subscription.ready", role=spec.role, subscription_id=sub_id, created=ledger.created)
    return sub_id, ledger.created


def alias_body(cfg: LandingZoneConfig, spec: SubscriptionSpec, tags: dict[str, str]) -> dict[str, Any]:
    additional: dict[str, Any] = {"tags": tags}
    if cfg.management_group_id:
        additional["managementGroupId"] = f"/providers/Microsoft.Management/managementGroups/{cfg.management_group_id}"
    if cfg.subscription_owner_id:
        additional["subscriptionOwnerId"] = cfg.subscription_owner_id
    return {
        "properties": {
            "displayName": spec.display_name,
            "workload": cfg.workload,
            "billingScope": cfg.billing_scope,
            "additionalProperties": additional,
        }
    }


def _tag_subscription(ctx: LzContext, role: str, sub_id: str, retry_codes: frozenset[str]) -> None:
    path = f"/subscriptions/{sub_id}/providers/Microsoft.Resources/tags/default"
    body = {"operation": "Merge", "properties": {"tags": ctx.tag_map(role)}}
    result = ctx.arm.request("PATCH", ctx.arm.url(path, API_RESOURCES), body=body, retry_codes=retry_codes)
    if result.status >= 300:
        raise ArmError(f"PATCH {path}", result, result.error_message())
    ctx.state.record(
        ResourceRecord(
            kind="subscription_tags",
            id=path,
            api_version=API_RESOURCES,
            subscription_id=sub_id,
            extra={"keys": ",".join(sorted(ctx.tag_map(role)))},
        )
    )
    ctx.log.info("landing_zone.subscription.tagged", subscription_id=sub_id, role=role)


def _place_in_management_group(ctx: LzContext, sub_id: str, retry_codes: frozenset[str]) -> None:
    mg = ctx.cfg.management_group_id
    path = f"/providers/Microsoft.Management/managementGroups/{mg}/subscriptions/{sub_id}"
    result = ctx.arm.request("PUT", ctx.arm.url(path, API_MGMT_GROUPS), body={}, retry_codes=retry_codes)
    if result.status >= 300:
        raise ArmError(f"PUT {path}", result, result.error_message())
    ctx.state.record(
        ResourceRecord(
            kind="management_group_placement",
            id=path,
            api_version=API_MGMT_GROUPS,
            created=True,
            subscription_id=sub_id,
            extra={"note": "not reverted by destroy"},
        )
    )
    ctx.evidence("management_group_placement", path, result)
    ctx.log.info("landing_zone.subscription.placed", subscription_id=sub_id, management_group=mg)


def _register_provider(ctx: LzContext, sub_id: str, namespace: str, retry_codes: frozenset[str]) -> None:
    path = f"/subscriptions/{sub_id}/providers/{namespace}"
    url = ctx.arm.url(path, API_RESOURCES)

    def _state() -> str:
        result = ctx.arm.request("GET", url, retry_codes=retry_codes)
        if result.status >= 300:
            raise ArmError(f"GET {path}", result, result.error_message())
        return str(result.json().get("registrationState", ""))

    if _state().lower() == "registered":
        ctx.log.info("landing_zone.provider.registered", subscription_id=sub_id, namespace=namespace, changed=False)
        return
    reg = ctx.arm.request("POST", ctx.arm.url(f"{path}/register", API_RESOURCES), retry_codes=retry_codes)
    if reg.status >= 300:
        raise ArmError(f"POST {path}/register", reg, reg.error_message())
    monotonic = ctx.arm.monotonic
    deadline = monotonic() + ctx.cfg.poll_timeout_seconds
    while (current := _state()).lower() != "registered":
        if monotonic() >= deadline:
            raise OperationError(f"{namespace} still '{current}' in {sub_id} after {ctx.cfg.poll_timeout_seconds}s")
        ctx.arm.sleep(min(15.0, ctx.cfg.retry.max_backoff_seconds))
    ctx.state.record(
        ResourceRecord(
            kind="provider_registration",
            id=path,
            api_version=API_RESOURCES,
            subscription_id=sub_id,
            extra={"note": "left registered by destroy (free, shared by other workloads)"},
        )
    )
    ctx.log.info("landing_zone.provider.registered", subscription_id=sub_id, namespace=namespace, changed=True)


def _assign_role(
    ctx: LzContext,
    sub_id: str,
    role_guid: str,
    principal_id: str,
    principal_type: str,
    retry_codes: frozenset[str],
) -> None:
    scope = f"/subscriptions/{sub_id}"
    name = deterministic_guid(ctx.cfg.ledger_id, f"{sub_id}:{role_guid}:{principal_id}")
    path = f"{scope}/providers/Microsoft.Authorization/roleAssignments/{name}"
    existing = ctx.arm.get(path, API_AUTHZ)
    if existing is not None and ctx.marker not in str(existing.json().get("properties", {}).get("description", "")):
        raise SafetyError(f"{path} exists without the landing-zone marker; refusing to adopt it")
    record = ctx.state.record(
        ResourceRecord(
            kind="role_assignment",
            id=path,
            api_version=API_AUTHZ,
            subscription_id=sub_id,
            extra={"role": role_guid, "principal": principal_id},
        )
    )
    body = {
        "properties": {
            "roleDefinitionId": f"{scope}/providers/Microsoft.Authorization/roleDefinitions/{role_guid}",
            "principalId": principal_id,
            "principalType": principal_type,
            "description": ctx.marker,
        }
    }
    result = ctx.arm.put(
        path,
        API_AUTHZ,
        body,
        timeout_s=300,
        retry_codes=retry_codes | PRINCIPAL_RETRY,
        ok_codes=frozenset({"RoleAssignmentExists"}),
    )
    if result.status >= 300:  # RoleAssignmentExists: same principal/role/scope under another name, not ours
        record.created = False
        record.extra["note"] = "pre-existing equivalent assignment; not deleted by destroy"
        ctx.state.save()
    ctx.evidence("role_assignment", path, result, role=role_guid, principal=principal_id)
    ctx.log.info("landing_zone.rbac.assigned", subscription_id=sub_id, role=role_guid, created=record.created)


def _ensure_ci_identity(ctx: LzContext, subs: dict[str, str]) -> dict[str, str]:
    cfg, ci = ctx.cfg, ctx.cfg.ci
    provider = subs["provider"]
    rg_path = f"/subscriptions/{provider}/resourceGroups/{ci.resource_group}"
    existing = ctx.arm.get(rg_path, API_RESOURCES)
    if existing is not None and existing.json().get("tags", {}).get(TAG_LANDING_ZONE) != cfg.suffix:
        raise SafetyError(f"{rg_path} exists without tag {TAG_LANDING_ZONE}={cfg.suffix}; refusing to adopt it")
    tags = ctx.tag_map("ci")
    ctx.state.record(
        ResourceRecord(kind="resource_group", id=rg_path, api_version=API_RESOURCES, subscription_id=provider)
    )
    ctx.arm.put(rg_path, API_RESOURCES, {"location": cfg.location, "tags": tags}, timeout_s=300)
    uami_path = f"{rg_path}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/{ci.identity_name}"
    ctx.state.record(
        ResourceRecord(kind="user_assigned_identity", id=uami_path, api_version=API_MSI, subscription_id=provider)
    )
    uami = ctx.arm.put(uami_path, API_MSI, {"location": cfg.location, "tags": tags}, timeout_s=300)
    props = uami.json().get("properties", {})
    principal_id, client_id = str(props.get("principalId", "")), str(props.get("clientId", ""))
    tenant_id = str(props.get("tenantId", ""))
    fic_path = f"{uami_path}/federatedIdentityCredentials/{ci.identity_name}-oidc"
    ctx.state.record(
        ResourceRecord(kind="federated_credential", id=fic_path, api_version=API_MSI, subscription_id=provider)
    )
    fic_body = {"properties": {"issuer": ci.issuer, "subject": ci.subject, "audiences": [ci.audience]}}
    ctx.arm.put(fic_path, API_MSI, fic_body, timeout_s=300)
    ctx.evidence("user_assigned_identity", uami_path, uami)
    for sub_id in subs.values():
        for role_guid in ROLE_MODELS[cfg.runner_role_model]:
            _assign_role(ctx, sub_id, role_guid, principal_id, "ServicePrincipal", frozenset())
    outputs = {"AZURE_CLIENT_ID": client_id, "AZURE_TENANT_ID": tenant_id, "AZURE_SUBSCRIPTION_ID": provider}
    ctx.state.outputs.update({f"ci_{k.lower()}": v for k, v in outputs.items()})
    ctx.state.save()
    ctx.log.info("landing_zone.ci.ready", identity=uami_path, subject=ci.subject)
    return outputs


# -- quota / SKU check (warn only: capacity is a sandbox concern, never a reason to fail the landing zone) ------
def check_quota(ctx: LzContext, subs: dict[str, str]) -> list[str]:
    cfg = ctx.cfg
    targets = {"provider": subs["provider"]}
    if cfg.create_aks and "consumer" in subs:
        targets["consumer"] = subs["consumer"]  # the AKS node pool runs (and consumes quota) there
    warnings: list[str] = []
    for role, sub_id in targets.items():
        warnings.extend(_check_one(ctx, role, sub_id))
    for message in warnings:
        ctx.log.warning("landing_zone.quota.warning", detail=message)
    return warnings


def _check_one(ctx: LzContext, role: str, sub_id: str) -> list[str]:
    cfg = ctx.cfg
    out: list[str] = []
    try:
        skus = ctx.arm.list(
            f"/subscriptions/{sub_id}/providers/Microsoft.Compute/skus",
            API_SKUS,
            {"$filter": f"location eq '{cfg.location}'"},
        )
    except ArmError as exc:
        return [f"{role}: could not list SKUs ({exc}); check quota by hand"]
    sku = next((s for s in skus if s.get("resourceType") == "virtualMachines" and str(s.get("name")) == cfg.sku), None)
    if sku is None:
        return [f"{role}: {cfg.sku} is not offered in {cfg.location} for subscription {sub_id}"]
    for restriction in sku.get("restrictions", []) or []:
        info = restriction.get("restrictionInfo", {}) or {}
        zones = info.get("zones") or []
        if restriction.get("type") == "Location" or (cfg.zone and cfg.zone in zones):
            out.append(f"{role}: {cfg.sku} restricted in {cfg.location} ({restriction.get('reasonCode')})")
    if cfg.zone:
        offered = {z for li in sku.get("locationInfo", []) or [] for z in (li.get("zones") or [])}
        if cfg.zone not in offered:
            out.append(
                f"{role}: {cfg.sku} not offered in logical zone {cfg.zone} of {sub_id} (zones: {sorted(offered)})"
            )
    caps = {str(c.get("name")): str(c.get("value")) for c in sku.get("capabilities", []) or []}
    vcpus = int(caps.get("vCPUs", "0") or 0)
    family = str(sku.get("family", ""))
    need = vcpus * cfg.capacity
    try:
        usages = ctx.arm.list(
            f"/subscriptions/{sub_id}/providers/Microsoft.Compute/locations/{cfg.location}/usages", API_COMPUTE
        )
    except ArmError as exc:
        return [*out, f"{role}: could not read usages ({exc}); check quota by hand"]
    for usage in usages:
        name = str((usage.get("name") or {}).get("value", ""))
        if name not in {family, "cores"}:
            continue
        free = int(usage.get("limit", 0)) - int(usage.get("currentValue", 0))
        if free < need:
            out.append(f"{role}: {name} quota in {cfg.location}: {free} vCPUs free, {need} needed")
    ctx.state.probes[f"quota_{role}"] = {"sku": cfg.sku, "family": family, "vcpus_needed": need, "warnings": out}
    ctx.state.save()
    return out


# -- sandbox.toml writer -------------------------------------------------------------------------------------
def render_sandbox_config(cfg: LandingZoneConfig, subs: dict[str, str]) -> str:
    consumer = subs.get("consumer", "")
    lines = [
        "# GAP-17 sandbox suite configuration, written by `landing-zone apply` "
        f"(landing zone '{cfg.suffix}'). Identifiers only.",
        "",
        "[sandbox]",
        'run_prefix = "sbx"',
        "ttl_hours = 8",
        f'runs_dir = "{_rel(cfg.runs_dir)}"',
        "",
        "[azure]",
        f'provider_subscription_id = "{subs["provider"]}"',
        f'consumer_subscription_id = "{consumer}"',
        f'location = "{cfg.location}"',
        f'zone = "{cfg.zone or ""}"',
        f'sku = "{cfg.sku}"',
        f"capacity = {cfg.capacity}",
        "allow_writes = true",
        "probe_abac = true",
        f"create_aks = {'true' if cfg.create_aks else 'false'}",
        f"poll_timeout_seconds = {cfg.poll_timeout_seconds}",
        "",
        "[kubernetes]",
        "enabled = true",
        "install_tools = false",
        "",
        "[retry]",
        f"base_seconds = {cfg.retry.base_seconds:g}",
        f"max_backoff_seconds = {cfg.retry.max_backoff_seconds:g}",
        f"max_attempts = {cfg.retry.max_attempts}",
        "",
    ]
    return "\n".join(lines)


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def write_sandbox_config(cfg: LandingZoneConfig, subs: dict[str, str], *, force: bool, now: datetime) -> Path:
    """Write ``sandbox.toml``. Same content: no-op. Different content: needs ``force``; the old file is backed up."""
    from gap17_sandbox.config import parse_config

    text = render_sandbox_config(cfg, subs)
    parse_config(tomllib.loads(text))  # never write a file the suite would reject
    target = cfg.sandbox_config
    if target.is_file():
        if target.read_text("utf-8") == text:
            return target
        if not force:
            raise ConfigError(f"{target} exists with different content; re-run with --force (a backup is kept)")
        backup = target.with_name(f"{target.name}.bak-{now.strftime('%Y%m%dT%H%M%SZ')}")
        counter = 1
        while backup.exists():
            backup = target.with_name(f"{target.name}.bak-{now.strftime('%Y%m%dT%H%M%SZ')}-{counter}")
            counter += 1
        backup.write_bytes(target.read_bytes())
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp-{os.getpid()}")
    tmp.write_text(text, "utf-8")
    os.replace(tmp, target)
    return target


# -- destroy -------------------------------------------------------------------------------------------------
@dataclass
class LzOutcome:
    kind: str
    id: str
    result: str  # deleted | already-gone | untagged | cancelled | kept | would-* | refused | failed
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.result not in {"refused", "failed"}


def run_destroy(
    ctx: LzContext,
    *,
    dry_run: bool,
    cancel_subscriptions: bool = False,
    confirmed: frozenset[str] = frozenset(),
) -> list[LzOutcome]:
    state, cfg = ctx.state, ctx.cfg
    outcomes: list[LzOutcome] = []
    live = state.live_resources()
    # 1. RBAC and CI resources, newest first.
    for rec in reversed([r for r in live if r.kind in _DELETABLE]):
        outcomes.append(_delete_record(ctx, rec, dry_run))
    # 2. Remove the tool's tags from every subscription (adopted subscriptions go back to how they were).
    for rec in [r for r in live if r.kind == "subscription_tags"]:
        outcomes.append(_untag(ctx, rec, dry_run))
    # 3. Subscriptions this tool created: cancel only on explicit, typed confirmation.
    for rec in [r for r in live if r.kind == "subscription"]:
        sub_id = rec.subscription_id
        if not rec.created:
            outcomes.append(LzOutcome("subscription", sub_id, "kept", "adopted; never cancelled by this tool"))
            continue
        if not cancel_subscriptions:
            outcomes.append(LzOutcome("subscription", sub_id, "kept", "pass --cancel-subscriptions to cancel"))
            continue
        if sub_id not in confirmed:
            outcomes.append(LzOutcome("subscription", sub_id, "refused", f"add --confirm-subscription {sub_id}"))
            continue
        outcomes.append(_cancel(ctx, rec, dry_run))
    # 4. Aliases of cancelled subscriptions (deleting an alias alone never cancels anything).
    cancelled = {o.id for o in outcomes if o.kind == "subscription" and o.result in {"cancelled", "would-cancel"}}
    for rec in [r for r in live if r.kind == "subscription_alias"]:
        if rec.extra.get("subscription_id") not in cancelled:
            continue
        outcomes.append(_delete_record(ctx, rec, dry_run))
    for o in outcomes:
        ctx.log.info("landing_zone.destroy.outcome", **dataclasses.asdict(o))
    if not dry_run:
        state.set_phase("destroy", "complete" if all(o.ok for o in outcomes) else "incomplete")
    left = [r.kind for r in state.live_resources() if r.kind in {"provider_registration", "management_group_placement"}]
    if left:
        ctx.log.info(
            "landing_zone.destroy.left_in_place", kinds=sorted(set(left)), sandbox_config=str(cfg.sandbox_config)
        )
    return outcomes


_DELETABLE: Final = ("role_assignment", "federated_credential", "user_assigned_identity", "resource_group")


def _delete_record(ctx: LzContext, rec: ResourceRecord, dry_run: bool) -> LzOutcome:
    if not rec.created:
        return LzOutcome(rec.kind, rec.id, "kept", rec.extra.get("note", "not created by this tool"))
    api = rec.api_version or API_RESOURCES
    try:
        current = ctx.arm.get(rec.id, api) if not dry_run or rec.kind != "subscription_alias" else None
    except ArmError as exc:
        return LzOutcome(rec.kind, rec.id, "failed", str(exc))
    if current is None and not dry_run:
        ctx.state.mark_deleted(rec)
        return LzOutcome(rec.kind, rec.id, "already-gone")
    if current is not None and not _owned(ctx, rec, current):
        return LzOutcome(rec.kind, rec.id, "refused", "ownership marker/tag missing")
    if dry_run:
        return LzOutcome(rec.kind, rec.id, "would-delete")
    try:
        gone = ctx.arm.delete(rec.id, api, timeout_s=ctx.cfg.poll_timeout_seconds)
    except ArmError as exc:
        return LzOutcome(rec.kind, rec.id, "failed", str(exc))
    if not gone:
        return LzOutcome(rec.kind, rec.id, "failed", "still present after timeout")
    ctx.state.mark_deleted(rec)
    return LzOutcome(rec.kind, rec.id, "deleted")


def _owned(ctx: LzContext, rec: ResourceRecord, current: HttpResult) -> bool:
    body = current.json()
    if rec.kind == "role_assignment":
        return ctx.marker in str(body.get("properties", {}).get("description", ""))
    if rec.kind == "federated_credential":
        return True  # child of the tagged identity, which is checked separately
    if rec.kind == "subscription_alias":
        return True  # deterministic alias name, created=True only when this ledger created it
    return (body.get("tags") or {}).get(TAG_LANDING_ZONE) == ctx.cfg.suffix


def _untag(ctx: LzContext, rec: ResourceRecord, dry_run: bool) -> LzOutcome:
    keys = [k for k in rec.extra.get("keys", "").split(",") if k and k not in ctx.cfg.tags]
    if dry_run:
        return LzOutcome(rec.kind, rec.id, "would-untag", ",".join(keys))
    body = {"operation": "Delete", "properties": {"tags": {k: "" for k in keys}}}
    # Delete by name: an empty value removes the tag whatever its value (Tags - Update At Scope, 'delete').
    try:
        result = ctx.arm.request("PATCH", ctx.arm.url(rec.id, API_RESOURCES), body=body)
    except ArmError as exc:
        return LzOutcome(rec.kind, rec.id, "failed", str(exc))
    if result.status >= 300 and result.status != 404:
        return LzOutcome(rec.kind, rec.id, "failed", f"HTTP {result.status} {result.error_code()}")
    ctx.state.mark_deleted(rec)
    return LzOutcome(rec.kind, rec.id, "untagged", ",".join(keys))


def _cancel(ctx: LzContext, rec: ResourceRecord, dry_run: bool) -> LzOutcome:
    sub_id = rec.subscription_id
    try:
        groups = ctx.arm.list(f"/subscriptions/{sub_id}/resourcegroups", API_RESOURCES)
    except ArmError as exc:
        return LzOutcome("subscription", sub_id, "failed", f"resource check: {exc}")
    if groups:
        names = sorted(str(g.get("name")) for g in groups)
        return LzOutcome(
            "subscription",
            sub_id,
            "refused",
            f"still has resource groups {names}; run sandbox teardown/sweep and delete them first",
        )
    if dry_run:
        return LzOutcome("subscription", sub_id, "would-cancel")
    path = f"/subscriptions/{sub_id}/providers/Microsoft.Subscription/cancel"
    try:
        result = ctx.arm.post(path, API_SUBSCRIPTION)
    except ArmError as exc:
        return LzOutcome("subscription", sub_id, "failed", str(exc))
    ctx.evidence("subscription_cancel", path, result)
    ctx.state.mark_deleted(rec)
    return LzOutcome("subscription", sub_id, "cancelled", "billing stops; Azure deletes it automatically later")


# -- CLI -----------------------------------------------------------------------------------------------------
def _load(args: argparse.Namespace) -> tuple[dict[str, Any], LandingZoneConfig]:
    raw = read_toml(args.config)
    return raw, parse_landing_zone(raw, base_dir=Path.cwd())


def _emit(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def cmd_plan(args: argparse.Namespace) -> int:
    _, cfg = _load(args)
    _emit({"dry_run": True, "landing_zone": cfg.suffix, "plan": describe_plan(cfg)})
    return EXIT_OK


def cmd_apply(args: argparse.Namespace) -> int:
    if args.dry_run:
        return cmd_plan(args)
    raw, cfg = _load(args)
    state = open_ledger(cfg, raw, create=True)
    log = JsonLogger(cfg.ledger_id, file=cfg.run_dir / "logs.jsonl")
    result = run_apply(LzContext(cfg, state, log), force=args.force)
    _emit(dataclasses.asdict(result))
    print(f"next: deploy/sandbox/sandbox-suite.sh --dry-run   (config: {result.sandbox_config})")
    return EXIT_OK


def cmd_status(args: argparse.Namespace) -> int:
    raw, cfg = _load(args)
    state = open_ledger(cfg, raw, create=False)
    _emit(
        {
            "landing_zone": cfg.suffix,
            "phases": state.phases,
            "outputs": state.outputs,
            "resources": [dataclasses.asdict(r) for r in state.resources],
        }
    )
    return EXIT_OK


def cmd_destroy(args: argparse.Namespace) -> int:
    raw, cfg = _load(args)
    state = open_ledger(cfg, raw, create=False)
    log = JsonLogger(cfg.ledger_id, file=None if args.dry_run else cfg.run_dir / "logs.jsonl")
    confirmed = frozenset(s.lower() for s in args.confirm_subscription or [])
    outcomes = run_destroy(
        LzContext(cfg, state, log),
        dry_run=args.dry_run,
        cancel_subscriptions=args.cancel_subscriptions,
        confirmed=confirmed,
    )
    _emit([dataclasses.asdict(o) for o in outcomes])
    return EXIT_OK if all(o.ok for o in outcomes) else EXIT_TEARDOWN_INCOMPLETE


def register(sub: Any) -> None:
    """Add ``landing-zone {plan,apply,status,destroy}`` to the suite's argparse sub-parsers."""
    lz = sub.add_parser("landing-zone", help="create/adopt the sandbox subscriptions and prerequisites (run first)")
    lz_sub = lz.add_subparsers(dest="lz_command", required=True)

    p = lz_sub.add_parser("plan", help="print what apply would do; no Azure calls")
    p.add_argument("--config", type=Path, required=True)
    p.set_defaults(func=cmd_plan)

    p = lz_sub.add_parser("apply", help="create/adopt subscriptions, register providers, RBAC, write sandbox.toml")
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--dry-run", action="store_true", help="same as plan")
    p.add_argument("--force", action="store_true", help="replace a different sandbox.toml (backup kept)")
    p.set_defaults(func=cmd_apply)

    p = lz_sub.add_parser("status", help="print the landing-zone ledger; no Azure calls")
    p.add_argument("--config", type=Path, required=True)
    p.set_defaults(func=cmd_status)

    p = lz_sub.add_parser("destroy", help="remove what apply created; cancels subscriptions only when confirmed")
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--dry-run", action="store_true", help="read-only: list what would be removed")
    p.add_argument("--cancel-subscriptions", action="store_true", help="also cancel subscriptions this tool created")
    p.add_argument(
        "--confirm-subscription",
        action="append",
        metavar="SUBSCRIPTION_ID",
        help="repeat once per subscription to cancel (typed confirmation)",
    )
    p.set_defaults(func=cmd_destroy)
