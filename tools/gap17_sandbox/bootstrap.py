"""Bootstrap: create every prerequisite the GAP-17 integration and azure_live tiers need.

Each step is an idempotent PUT (or an idempotent kind/kubectl command). A step first GETs its target: a
resource that exists *with this run's tag* is adopted, one that exists *without* it stops the run
(``SafetyError``). Every target is written to the state ledger **before** its create call, so teardown can
clean up after a crash at any point. ``--dry-run`` prints the same step list with no network or process calls.
"""

from __future__ import annotations

import importlib.util
import json
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from gap17_sandbox.arm import ArmError, HttpResult
from gap17_sandbox.context import Context
from gap17_sandbox.errors import OperationError, SafetyError
from gap17_sandbox.kube import KindCluster, preflight_docker, resolve_tool
from gap17_sandbox.resources import (
    API_AKS,
    API_AUTHZ,
    API_COMPUTE,
    API_MSI,
    API_RESOURCES,
    CONTRIBUTOR_GUID,
    CUSTOM_ROLES,
    agentpool_body,
    aks_body,
    constrain_roles_condition,
    crg_body,
    is_owned,
    marker,
    reservation_body,
    rg_body,
    role_assignment_body,
    role_definition_body,
    tags,
    uami_body,
)
from gap17_sandbox.state import ResourceRecord

RBAC_PROPAGATION_SECONDS: Final = 60
_RBAC_RETRY: Final = frozenset({"PrincipalNotFound", "RoleDefinitionDoesNotExist"})
_LIVE_SDK: Final = ("azure.identity", "azure.mgmt.compute", "azure.mgmt.authorization")


@dataclass(frozen=True)
class Step:
    name: str
    describe: Callable[[Context], dict[str, Any]]
    run: Callable[[Context], None]


# -- helpers -------------------------------------------------------------------------------------------------
def _tags(ctx: Context, **extra: str) -> dict[str, str]:
    return tags(ctx.state.run_id, ctx.state.expires_at, **extra)


def _ensure(ctx: Context, kind: str, path: str, api: str, body: dict[str, Any], sub: str) -> HttpResult:
    """GET-then-PUT with ownership check; records the target before creating it."""
    existing = ctx.arm.get(path, api)
    if existing is not None:
        if not is_owned(existing.json(), ctx.state.run_id):
            raise SafetyError(f"{path} exists but is not tagged for run {ctx.state.run_id}; refusing to adopt it")
        ctx.state.record(ResourceRecord(kind=kind, id=path, api_version=api, subscription_id=sub))
        ctx.log.info("resource.adopted", kind=kind, id=path)
        ctx.evidence(kind, path, existing, action="adopted")
        return existing
    ctx.state.record(ResourceRecord(kind=kind, id=path, api_version=api, subscription_id=sub))
    result = ctx.arm.put(path, api, body, timeout_s=ctx.cfg.azure.poll_timeout_seconds)
    ctx.log.info("resource.created", kind=kind, id=path, api_version=api)
    ctx.evidence(kind, path, result, action="created", request_body=body)
    return result


def _principal(ctx: Context, key: str) -> str:
    return ctx.state.outputs.get(key, f"<{key} from the identity step>")


# -- steps ---------------------------------------------------------------------------------------------------
def _preflight(ctx: Context) -> None:
    missing = [m for m in _LIVE_SDK if _missing(m)]
    if missing:
        ctx.log.warning("preflight.sdk_missing", modules=missing, effect="azure_live tests will be skipped")
    ctx.state.probes["live_sdk_missing"] = missing
    for sub in sorted({ctx.cfg.azure.provider_subscription_id, ctx.cfg.workload_subscription_id}):
        _register_compute(ctx, sub)


def _missing(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is None
    except ModuleNotFoundError:
        return True


def _register_compute(ctx: Context, sub: str) -> None:
    """Microsoft.Compute must be registered in every subscription (CRG sharing prerequisite). Never unregistered."""
    path = f"/subscriptions/{sub}/providers/Microsoft.Compute"
    current = ctx.arm.get(path, API_RESOURCES)
    state = (current.json().get("registrationState") if current else None) or "NotRegistered"
    if state == "Registered":
        ctx.evidence("provider", path, current, action="already-registered")
        return
    ctx.arm.post(f"{path}/register", API_RESOURCES)
    for _ in range(30):
        ctx.sleep(10)
        current = ctx.arm.get(path, API_RESOURCES)
        if current is not None and current.json().get("registrationState") == "Registered":
            ctx.evidence("provider", path, current, action="registered")
            return
    raise OperationError(f"Microsoft.Compute did not reach Registered in {sub}")


def _capacity_rg(ctx: Context) -> None:
    n = ctx.names
    _ensure(
        ctx,
        "resource_group",
        n.capacity_rg_id,
        API_RESOURCES,
        rg_body(ctx.cfg.azure.location, _tags(ctx)),
        n.provider_sub,
    )


def _crg(ctx: Context) -> None:
    n, az = ctx.names, ctx.cfg.azure
    body = crg_body(az.location, az.zone, _tags(ctx, **{"crg-type": "shared"}), None)
    _ensure(ctx, "capacity_reservation_group", n.crg_id, API_COMPUTE, body, n.provider_sub)
    # OQ-01 evidence: the raw response headers of a plain GET (does ARM return an ETag?).
    raw = ctx.arm.get(n.crg_id, API_COMPUTE)
    etag = raw.header("ETag") if raw else None
    ctx.state.probes["crg_get_etag"] = etag
    ctx.state.save()
    ctx.evidence("oq01-crg-get", n.crg_id, raw, etag=etag)


def _reservation(ctx: Context) -> None:
    n, az = ctx.names, ctx.cfg.azure
    body = reservation_body(az.location, az.zone, az.sku, az.capacity, _tags(ctx))
    _ensure(ctx, "capacity_reservation", n.reservation_id, API_COMPUTE, body, n.provider_sub)


def _share(ctx: Context) -> None:
    n, az = ctx.names, ctx.cfg.azure
    if az.consumer_subscription_id is None:
        return
    ctx.state.record(
        ResourceRecord(kind="sharing", id=n.crg_id, api_version=API_COMPUTE, subscription_id=n.provider_sub)
    )
    body = crg_body(az.location, az.zone, _tags(ctx, **{"crg-type": "shared"}), [az.consumer_subscription_id])
    result = ctx.arm.put(n.crg_id, API_COMPUTE, body, timeout_s=az.poll_timeout_seconds)
    ctx.evidence("sharing", n.crg_id, result, action="shared", consumers=[az.consumer_subscription_id])


def _uami(key: str, attr: str) -> Callable[[Context], None]:
    def run(ctx: Context) -> None:
        path = getattr(ctx.names, attr)
        result = _ensure(
            ctx,
            "user_assigned_identity",
            path,
            API_MSI,
            uami_body(ctx.cfg.azure.location, _tags(ctx)),
            ctx.names.provider_sub,
        )
        principal = result.json().get("properties", {}).get("principalId")
        if not isinstance(principal, str) or not principal:
            raise OperationError(f"{path} returned no principalId")
        ctx.state.outputs[key] = principal
        ctx.state.save()

    return run


def _role_definitions(ctx: Context) -> None:
    n = ctx.names
    for purpose, actions in CUSTOM_ROLES.items():
        path = n.role_definition_id(purpose)
        existing = ctx.arm.get(path, API_AUTHZ)
        if existing is not None and existing.json().get("properties", {}).get("roleName") != n.role_name(purpose):
            raise SafetyError(f"{path} exists with another roleName; refusing to overwrite it")
        ctx.state.record(
            ResourceRecord(
                kind="role_definition",
                id=path,
                api_version=API_AUTHZ,
                subscription_id=n.provider_sub,
                extra={"roleName": n.role_name(purpose)},
            )
        )
        body = role_definition_body(n.role_name(purpose), ctx.state.run_id, actions, n.capacity_rg_id)
        result = ctx.arm.put(path, API_AUTHZ, body, timeout_s=300)
        ctx.evidence("role_definition", path, result, action="ensured")


def _assign(ctx: Context, scope: str, purpose: str, role_id: str, principal: str, condition: str | None) -> HttpResult:
    path = ctx.names.role_assignment_id(scope, purpose)
    existing = ctx.arm.get(path, API_AUTHZ)
    if existing is not None and marker(ctx.state.run_id) not in str(
        existing.json().get("properties", {}).get("description", "")
    ):
        raise SafetyError(f"{path} exists without the run marker; refusing to adopt it")
    ctx.state.record(
        ResourceRecord(
            kind="role_assignment",
            id=path,
            api_version=API_AUTHZ,
            subscription_id=ctx.names.provider_sub,
            extra={"purpose": purpose},
        )
    )
    body = role_assignment_body(role_id, principal, ctx.state.run_id, condition)
    result = ctx.arm.put(
        path, API_AUTHZ, body, timeout_s=300, retry_codes=_RBAC_RETRY, ok_codes=frozenset({"RoleAssignmentExists"})
    )
    ctx.evidence("role_assignment", path, result, purpose=purpose, conditioned=condition is not None)
    return result


def _assign_cluster_uami(ctx: Context) -> None:
    """OQ-02 / PR-e: Contributor (Microsoft-documented minimum) for the cluster UAMI on the capacity RG."""
    n = ctx.names
    _assign(
        ctx,
        n.capacity_rg_id,
        "cluster-uami-contributor",
        n.builtin_role_id(CONTRIBUTOR_GUID),
        _principal(ctx, "cluster_uami_principal_id"),
        None,
    )


def _assign_cpo_abac(ctx: Context) -> None:
    """OQ-03 probe: CRG-PreReg-Operator for the CPO identity, constrained by an ABAC 'constrain roles' condition.

    A rejection is a finding, not a failure: the error code is recorded as evidence (it confirms or corrects the
    assumed ``AuthorizationConditionNotSupported``) and the assignment is retried without the condition, which
    is the design's documented fallback path.
    """
    n = ctx.names
    allowed = [CONTRIBUTOR_GUID] + [
        n.role_definition_id(p).rsplit("/", 1)[-1] for p in ("CRG-AKS-Caller", "CRG-Consumer-Deploy")
    ]
    condition = constrain_roles_condition(allowed) if ctx.cfg.azure.probe_abac else None
    role_id = n.role_definition_id("CRG-PreReg-Operator")
    principal = _principal(ctx, "cpo_principal_id")
    probe: dict[str, Any] = {"attempted": condition is not None, "condition": condition}
    try:
        _assign(ctx, n.capacity_rg_id, "cpo-prereg-operator", role_id, principal, condition)
        probe["accepted"] = condition is not None
    except ArmError as exc:
        if condition is None or exc.status not in (400, 403):
            raise
        probe.update(accepted=False, status=exc.status, code=exc.code, request_id=exc.request_id, message=str(exc))
        ctx.log.warning(
            "oq03.condition_rejected", code=exc.code, status=exc.status, fallback="unconditioned assignment"
        )
        _assign(ctx, n.capacity_rg_id, "cpo-prereg-operator", role_id, principal, None)
    ctx.state.probes["oq03_abac"] = probe
    ctx.state.save()
    (ctx.run_dir / "evidence" / "azure" / "oq03-abac-probe.json").write_text(
        json.dumps(probe, indent=2) + "\n", "utf-8"
    )


def _aks(ctx: Context) -> None:
    """Optional (cost!): AKS cluster in the consumer subscription + a node pool associated with the shared CRG."""
    n, az = ctx.names, ctx.cfg.azure
    ctx.log.info("rbac.propagation_wait", seconds=RBAC_PROPAGATION_SECONDS)
    ctx.sleep(RBAC_PROPAGATION_SECONDS)
    _ensure(ctx, "resource_group", n.consumer_rg_id, API_RESOURCES, rg_body(az.location, _tags(ctx)), n.workload_sub)
    body = aks_body(az.location, f"aks-{ctx.state.run_id}", n.cluster_uami_id, _tags(ctx))
    _ensure(ctx, "aks_cluster", n.aks_id, API_AKS, body, n.workload_sub)
    ctx.state.record(
        ResourceRecord(kind="aks_agentpool", id=n.agentpool_id, api_version=API_AKS, subscription_id=n.workload_sub)
    )
    probe: dict[str, Any] = {"crg_id": n.crg_id, "uami_role": "Contributor"}
    try:
        result = ctx.arm.put(
            n.agentpool_id,
            API_AKS,
            agentpool_body(az.sku, az.capacity, az.zone, n.crg_id),
            timeout_s=az.poll_timeout_seconds,
        )
        probe.update(associated=True, provisioning=result.json().get("properties", {}).get("provisioningState"))
        ctx.evidence("aks_agentpool", n.agentpool_id, result, action="created")
    except ArmError as exc:  # an association failure is an OQ-02 finding, reported, not a bootstrap crash
        probe.update(associated=False, status=exc.status, code=exc.code, request_id=exc.request_id, message=str(exc))
        ctx.log.warning("oq02.association_failed", code=exc.code, status=exc.status)
    ctx.state.probes["oq02_aks_association"] = probe
    ctx.state.save()


def _kind(ctx: Context) -> None:
    k = ctx.cfg.kubernetes
    preflight_docker(ctx.proc)
    kind_bin = resolve_tool("kind", ctx.tools_dir, install=k.install_tools, log=ctx.log)
    kubectl_bin = resolve_tool("kubectl", ctx.tools_dir, install=k.install_tools, log=ctx.log)
    ctx.state.outputs["kubectl_dir"] = str(kubectl_bin.parent)
    cluster = KindCluster(
        ctx.names.kind_cluster,
        k.node_image,
        ctx.kubeconfig,
        kind_bin,
        kubectl_bin,
        ctx.proc,
        ctx.log,
        ctx.run_dir / "evidence" / "kubernetes",
    )
    ctx.state.record(
        ResourceRecord(
            kind="kind_cluster", id=cluster.name, extra={"kind": str(kind_bin), "kubeconfig": str(ctx.kubeconfig)}
        )
    )
    created = cluster.create()
    cluster.install_manifests(ctx.repo)
    ctx.state.probes["kubernetes"] = {"created": created, "evidence_exit_codes": cluster.collect_evidence(ctx.repo)}
    ctx.state.save()


def live_env(ctx: Context) -> dict[str, str]:
    """``ACRME_LIVE_*`` variables consumed by deploy/tests/gap17 (identifiers only, never credentials)."""
    out = ctx.state.outputs
    env = {"ACRME_LIVE_SUBSCRIPTION_ID": ctx.cfg.azure.provider_subscription_id, "ACRME_LIVE_CRG_ID": ctx.names.crg_id}
    if "cluster_uami_principal_id" in out:
        env["ACRME_LIVE_CLUSTER_UAMI_PRINCIPAL_ID"] = out["cluster_uami_principal_id"]
    if "cpo_principal_id" in out:
        env["ACRME_LIVE_CPO_PRINCIPAL_ID"] = out["cpo_principal_id"]
    if ctx.cfg.azure.allow_writes:
        env["ACRME_LIVE_ALLOW_WRITES"] = "1"
    if ctx.cfg.kubernetes.enabled:
        env["KUBECONFIG"] = str(ctx.kubeconfig)
    return env


def _write_env(ctx: Context) -> None:
    env = live_env(ctx)
    (ctx.run_dir / "env.json").write_text(json.dumps(env, indent=2, sort_keys=True) + "\n", "utf-8")
    lines = ["# Source me: identifiers for the GAP-17 live tiers (no credentials)."]
    lines += [f"export {k}={shlex.quote(v)}" for k, v in sorted(env.items())]
    (ctx.run_dir / "env.sh").write_text("\n".join(lines) + "\n", "utf-8")


# -- plan ----------------------------------------------------------------------------------------------------
def _d(
    action: str, target: Callable[[Context], str], api: str = "", body: Callable[[Context], Any] | None = None
) -> Callable[[Context], dict[str, Any]]:
    def describe(ctx: Context) -> dict[str, Any]:
        info: dict[str, Any] = {"action": action, "target": target(ctx)}
        if api:
            info["api_version"] = api
        if body is not None:
            info["body"] = body(ctx)
        return info

    return describe


def build_plan(ctx: Context) -> list[Step]:
    az = ctx.cfg.azure
    steps = [
        Step(
            "preflight",
            _d(
                "GET/POST register Microsoft.Compute (if needed); check live-test SDK",
                lambda c: "subscriptions",
                API_RESOURCES,
            ),
            _preflight,
        ),
        Step(
            "capacity-resource-group",
            _d("PUT", lambda c: c.names.capacity_rg_id, API_RESOURCES, lambda c: rg_body(az.location, _tags(c))),
            _capacity_rg,
        ),
        Step(
            "capacity-reservation-group",
            _d(
                "PUT",
                lambda c: c.names.crg_id,
                API_COMPUTE,
                lambda c: crg_body(az.location, az.zone, _tags(c, **{"crg-type": "shared"}), None),
            ),
            _crg,
        ),
        Step(
            "capacity-reservation",
            _d(
                "PUT",
                lambda c: c.names.reservation_id,
                API_COMPUTE,
                lambda c: reservation_body(az.location, az.zone, az.sku, az.capacity, _tags(c)),
            ),
            _reservation,
        ),
    ]
    if az.consumer_subscription_id:
        steps.append(
            Step(
                "share-crg",
                _d(
                    "PUT sharingProfile",
                    lambda c: c.names.crg_id,
                    API_COMPUTE,
                    lambda c: crg_body(
                        az.location, az.zone, _tags(c, **{"crg-type": "shared"}), [str(az.consumer_subscription_id)]
                    ),
                ),
                _share,
            )
        )
    steps += [
        Step(
            "cluster-uami",
            _d("PUT", lambda c: c.names.cluster_uami_id, API_MSI),
            _uami("cluster_uami_principal_id", "cluster_uami_id"),
        ),
        Step("cpo-uami", _d("PUT", lambda c: c.names.cpo_uami_id, API_MSI), _uami("cpo_principal_id", "cpo_uami_id")),
        Step(
            "custom-roles",
            _d(
                "PUT x3 (CRG-PreReg-Operator, CRG-AKS-Caller, CRG-Consumer-Deploy)",
                lambda c: c.names.capacity_rg_id,
                API_AUTHZ,
            ),
            _role_definitions,
        ),
        Step(
            "oq02-cluster-uami-contributor",
            _d(
                "PUT role assignment",
                lambda c: c.names.role_assignment_id(c.names.capacity_rg_id, "cluster-uami-contributor"),
                API_AUTHZ,
                lambda c: role_assignment_body(
                    c.names.builtin_role_id(CONTRIBUTOR_GUID),
                    _principal(c, "cluster_uami_principal_id"),
                    c.state.run_id,
                ),
            ),
            _assign_cluster_uami,
        ),
        Step(
            "oq03-cpo-abac-probe",
            _d(
                "PUT role assignment with ABAC condition (fallback: without)",
                lambda c: c.names.role_assignment_id(c.names.capacity_rg_id, "cpo-prereg-operator"),
                API_AUTHZ,
            ),
            _assign_cpo_abac,
        ),
    ]
    if az.create_aks:
        steps.append(
            Step(
                "aks-crg-association",
                _d(
                    "PUT resource group, managedCluster, agentPool(capacityReservationGroupID)",
                    lambda c: c.names.agentpool_id,
                    API_AKS,
                ),
                _aks,
            )
        )
    if ctx.cfg.kubernetes.enabled:
        steps.append(
            Step(
                "kind-cluster",
                _d(
                    "kind create cluster; kubectl apply --server-side CRDs + RBAC; dry-run samples",
                    lambda c: c.names.kind_cluster,
                ),
                _kind,
            )
        )
    steps.append(Step("write-env", _d("write env.sh / env.json", lambda c: str(c.run_dir / "env.sh")), _write_env))
    return steps


def describe_plan(ctx: Context) -> list[dict[str, Any]]:
    return [{"step": i, "name": s.name, **s.describe(ctx)} for i, s in enumerate(build_plan(ctx), start=1)]


def run_bootstrap(ctx: Context) -> None:
    ctx.state.set_phase("bootstrap", "running")
    for step in build_plan(ctx):
        log = ctx.log.child()
        log.info("bootstrap.step.start", step=step.name)
        try:
            step.run(ctx)
        except Exception as exc:
            log.error("bootstrap.step.failed", step=step.name, error=str(exc))
            ctx.state.set_phase("bootstrap", f"failed at {step.name}: {exc}")
            raise
        ctx.state.set_phase(f"bootstrap:{step.name}", "done")
        log.info("bootstrap.step.done", step=step.name)
    ctx.state.set_phase("bootstrap", "done")
