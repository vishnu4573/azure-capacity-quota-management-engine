"""Teardown (from the run ledger) and sweep (tag discovery). Reverse dependency order, every delete verified.

Safety rules:
* Only resources recorded in the ledger (teardown) or carrying ``acrme-sandbox=gap17`` (sweep) are touched.
* Before each delete the resource is re-read: taggable resources must carry this run's tag, role assignments
  and role definitions (which cannot be tagged) must carry the run marker / name prefix. Otherwise: refused.
* A failure never stops the remaining deletes; any resource left behind makes the command exit 5.
* Resource-provider registrations are never undone (they are subscription-wide and free).
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from gap17_sandbox.arm import ArmClient, ArmError
from gap17_sandbox.context import Context
from gap17_sandbox.errors import SandboxError
from gap17_sandbox.kube import KindCluster, resolve_tool
from gap17_sandbox.resources import (
    API_AKS,
    API_AUTHZ,
    API_COMPUTE,
    API_RESOURCES,
    TAG_EXPIRES,
    TAG_RUN,
    TAG_SUITE,
    TAG_SUITE_VALUE,
    crg_body,
    is_owned,
    marker,
)
from gap17_sandbox.state import ResourceRecord

ORDER: Final[dict[str, int]] = {
    "aks_agentpool": 10,
    "aks_cluster": 20,
    "sharing": 30,
    "capacity_reservation": 40,
    "capacity_reservation_group": 50,
    "role_assignment": 60,
    "role_definition": 70,
    "user_assigned_identity": 80,
    "resource_group": 90,
    "kind_cluster": 100,
}
TAGGED: Final = frozenset(
    {"aks_cluster", "capacity_reservation", "capacity_reservation_group", "user_assigned_identity", "resource_group"}
)
_MARKER_PREFIX: Final = "acrme-sandbox gap17 run="


@dataclass(frozen=True)
class Outcome:
    kind: str
    id: str
    result: str  # deleted | already-gone | unshared | would-delete | failed | refused
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.result in {"deleted", "already-gone", "unshared", "would-delete"}


def teardown_order(records: list[ResourceRecord]) -> list[ResourceRecord]:
    """Live, run-created records in reverse dependency order (newest first inside one kind)."""
    indexed = [(i, r) for i, r in enumerate(records) if r.created and not r.deleted]
    indexed.sort(key=lambda pair: (ORDER.get(pair[1].kind, 0), -pair[0]))
    return [r for _, r in indexed]


def _timeout(ctx: Context) -> float:
    return float(ctx.cfg.azure.poll_timeout_seconds)


def _delete_tagged(ctx: Context, rec: ResourceRecord, run_id: str | None) -> Outcome:
    current = ctx.arm.get(rec.id, rec.api_version)
    if current is None:
        return Outcome(rec.kind, rec.id, "already-gone")
    if not is_owned(current.json(), run_id):
        return Outcome(rec.kind, rec.id, "refused", "missing acrme-sandbox / run tag")
    gone = ctx.arm.delete(rec.id, rec.api_version, timeout_s=_timeout(ctx))
    return Outcome(rec.kind, rec.id, "deleted" if gone else "failed", "" if gone else "still present after delete")


def _delete_agentpool(ctx: Context, rec: ResourceRecord, run_id: str) -> Outcome:
    cluster_id = rec.id.split("/agentPools/", 1)[0]
    cluster = ctx.arm.get(cluster_id, API_AKS)
    if cluster is None or ctx.arm.get(rec.id, API_AKS) is None:
        return Outcome(rec.kind, rec.id, "already-gone")
    if not is_owned(cluster.json(), run_id):
        return Outcome(rec.kind, rec.id, "refused", "parent cluster not tagged for this run")
    gone = ctx.arm.delete(rec.id, API_AKS, timeout_s=_timeout(ctx))
    return Outcome(rec.kind, rec.id, "deleted" if gone else "failed")


def unshare(ctx: Context, crg_id: str, run_id: str | None) -> Outcome:
    current = ctx.arm.get(crg_id, API_COMPUTE)
    if current is None:
        return Outcome("sharing", crg_id, "already-gone")
    data = current.json()
    if not is_owned(data, run_id):
        return Outcome("sharing", crg_id, "refused", "CRG not tagged for this run")
    zones = data.get("zones") or []
    body = crg_body(str(data.get("location")), zones[0] if zones else None, dict(data.get("tags") or {}), [])
    after = ctx.arm.put(crg_id, API_COMPUTE, body, timeout_s=_timeout(ctx))
    remaining = after.json().get("properties", {}).get("sharingProfile", {}).get("subscriptionIds", [])
    return Outcome("sharing", crg_id, "unshared" if not remaining else "failed", f"remaining={remaining}")


def _delete_marked(ctx: Context, rec: ResourceRecord, run_id: str | None) -> Outcome:
    current = ctx.arm.get(rec.id, API_AUTHZ)
    if current is None:
        return Outcome(rec.kind, rec.id, "already-gone")
    props = current.json().get("properties", {})
    description = str(props.get("description", ""))
    owned = description.startswith(_MARKER_PREFIX) if run_id is None else marker(run_id) in description
    if rec.kind == "role_definition" and run_id is not None:
        owned = owned and str(props.get("roleName", "")).startswith(f"ACRME-SBX-{run_id}-")
    if not owned:
        return Outcome(rec.kind, rec.id, "refused", "missing sandbox marker")
    gone = ctx.arm.delete(rec.id, API_AUTHZ, timeout_s=_timeout(ctx))
    return Outcome(rec.kind, rec.id, "deleted" if gone else "failed")


def _delete_kind(ctx: Context, rec: ResourceRecord) -> Outcome:
    recorded = Path(rec.extra.get("kind", ""))
    kind_bin = recorded if recorded.name == "kind" and recorded.is_file() else None
    if kind_bin is None:
        kind_bin = resolve_tool("kind", ctx.tools_dir, install=False, log=ctx.log)
    cluster = KindCluster(
        rec.id,
        ctx.cfg.kubernetes.node_image,
        ctx.kubeconfig,
        kind_bin,
        Path("kubectl"),  # not used for delete
        ctx.proc,
        ctx.log,
        ctx.run_dir / "evidence" / "kubernetes",
    )
    if not cluster.exists():
        ctx.kubeconfig.unlink(missing_ok=True)
        return Outcome(rec.kind, rec.id, "already-gone")
    gone = cluster.delete()
    if gone:
        ctx.kubeconfig.unlink(missing_ok=True)  # holds the kind admin client key; never kept after the cluster
    return Outcome(rec.kind, rec.id, "deleted" if gone else "failed")


def delete_record(ctx: Context, rec: ResourceRecord, run_id: str) -> Outcome:
    if rec.kind == "kind_cluster":
        return _delete_kind(ctx, rec)
    if rec.kind == "sharing":
        return unshare(ctx, rec.id, run_id)
    if rec.kind == "aks_agentpool":
        return _delete_agentpool(ctx, rec, run_id)
    if rec.kind in ("role_assignment", "role_definition"):
        return _delete_marked(ctx, rec, run_id)
    if rec.kind in TAGGED:
        return _delete_tagged(ctx, rec, run_id)
    return Outcome(rec.kind, rec.id, "refused", "unknown resource kind")


def run_teardown(ctx: Context, *, dry_run: bool = False) -> list[Outcome]:
    run_id = ctx.state.run_id
    outcomes: list[Outcome] = []
    ctx.state.set_phase("teardown", "dry-run" if dry_run else "running")
    for rec in teardown_order(ctx.state.resources):
        if dry_run:
            outcomes.append(Outcome(rec.kind, rec.id, "would-delete"))
            continue
        log = ctx.log.child()
        try:
            outcome = delete_record(ctx, rec, run_id)
        except (SandboxError, ArmError, OSError) as exc:
            outcome = Outcome(rec.kind, rec.id, "failed", str(exc)[:500])
        log.info("teardown.item", kind=rec.kind, id=rec.id, result=outcome.result, detail=outcome.detail)
        if outcome.result in {"deleted", "already-gone", "unshared"}:
            ctx.state.mark_deleted(rec)
        outcomes.append(outcome)
    if not dry_run:
        ok = all(o.ok for o in outcomes)
        ctx.state.set_phase("teardown", "done" if ok else "incomplete")
        ctx.state.probes["teardown"] = [asdict(o) for o in outcomes]
        ctx.state.save()
        (ctx.run_dir / "teardown.json").write_text(json.dumps([asdict(o) for o in outcomes], indent=2) + "\n", "utf-8")
    return outcomes


# -- sweep ---------------------------------------------------------------------------------------------------
def _expired(resource: dict[str, Any], now: datetime) -> bool:
    raw = (resource.get("tags") or {}).get(TAG_EXPIRES)
    try:
        return datetime.fromisoformat(str(raw)) <= now
    except ValueError:
        return False


def discover(
    arm: ArmClient, subscription_ids: list[str], run_id: str | None, include_unexpired: bool
) -> list[dict[str, Any]]:
    """Resource groups tagged by the suite (and the run, when given). Unexpired ones need ``include_unexpired``."""
    now = datetime.now(UTC)
    found: list[dict[str, Any]] = []
    query = {"$filter": f"tagName eq '{TAG_SUITE}' and tagValue eq '{TAG_SUITE_VALUE}'"}
    for sub in subscription_ids:
        for rg in arm.list(f"/subscriptions/{sub}/resourcegroups", API_RESOURCES, query):
            if not is_owned(rg, run_id):
                continue
            if run_id is None and not include_unexpired and not _expired(rg, now):
                continue
            found.append(rg)
    return found


def sweep_resource_group(ctx: Context, rg: dict[str, Any], *, dry_run: bool) -> list[Outcome]:
    rg_id = str(rg["id"])
    rg_run = str((rg.get("tags") or {}).get(TAG_RUN, ""))
    if not re.fullmatch(r"[a-z][a-z0-9]{5,23}", rg_run):
        return [Outcome("resource_group", rg_id, "refused", "run tag missing or malformed")]
    plan: list[ResourceRecord] = []
    for aks in ctx.arm.list(f"{rg_id}/providers/Microsoft.ContainerService/managedClusters", API_AKS):
        plan.append(ResourceRecord("aks_cluster", str(aks["id"]), API_AKS))
    for crg in ctx.arm.list(f"{rg_id}/providers/Microsoft.Compute/capacityReservationGroups", API_COMPUTE):
        crg_id = str(crg["id"])
        plan.append(ResourceRecord("sharing", crg_id, API_COMPUTE))
        for cr in ctx.arm.list(f"{crg_id}/capacityReservations", API_COMPUTE):
            plan.append(ResourceRecord("capacity_reservation", str(cr["id"]), API_COMPUTE))
        plan.append(ResourceRecord("capacity_reservation_group", crg_id, API_COMPUTE))
    assignments = ctx.arm.list(
        f"{rg_id}/providers/Microsoft.Authorization/roleAssignments", API_AUTHZ, {"$filter": "atScope()"}
    )
    for ra in assignments:
        if marker(rg_run) in str(ra.get("properties", {}).get("description", "")):
            plan.append(ResourceRecord("role_assignment", str(ra["id"]), API_AUTHZ))
    definitions = ctx.arm.list(
        f"{rg_id}/providers/Microsoft.Authorization/roleDefinitions", API_AUTHZ, {"$filter": "type eq 'CustomRole'"}
    )
    for rd in definitions:
        if marker(rg_run) in str(rd.get("properties", {}).get("description", "")):
            plan.append(ResourceRecord("role_definition", str(rd["id"]), API_AUTHZ))
    plan.append(ResourceRecord("resource_group", rg_id, API_RESOURCES))
    plan.sort(key=lambda r: ORDER.get(r.kind, 0))
    outcomes: list[Outcome] = []
    for rec in plan:
        if dry_run:
            outcomes.append(Outcome(rec.kind, rec.id, "would-delete"))
            continue
        try:
            outcomes.append(delete_record(ctx, rec, rg_run))
        except (SandboxError, ArmError) as exc:
            outcomes.append(Outcome(rec.kind, rec.id, "failed", str(exc)[:500]))
    return outcomes


def sweep_kind(ctx: Context, run_id: str | None, *, dry_run: bool) -> list[Outcome]:
    if not ctx.cfg.kubernetes.enabled:
        return []
    try:
        kind_bin = resolve_tool("kind", ctx.tools_dir, install=False, log=ctx.log)
    except SandboxError:
        return []
    proc = ctx.proc.run([str(kind_bin), "get", "clusters"], timeout=60)
    pattern = re.compile(
        rf"^acrme-{re.escape(run_id)}$" if run_id else rf"^acrme-{ctx.cfg.run_prefix}\d{{10}}[0-9a-f]{{4}}$"
    )
    outcomes: list[Outcome] = []
    for name in proc.stdout.split():
        if not pattern.match(name):
            continue
        rec = ResourceRecord("kind_cluster", name, extra={"kind": str(kind_bin)})
        outcomes.append(Outcome(rec.kind, name, "would-delete") if dry_run else _delete_kind(ctx, rec))
    return outcomes


def run_sweep(ctx: Context, run_id: str | None, *, include_unexpired: bool, dry_run: bool) -> list[Outcome]:
    if run_id is None and include_unexpired and not dry_run:
        ctx.log.warning("sweep.all_runs", note="deleting every suite-tagged resource group, including unexpired runs")
    subs = sorted({ctx.cfg.azure.provider_subscription_id, ctx.cfg.workload_subscription_id})
    outcomes: list[Outcome] = []
    for rg in discover(ctx.arm, subs, run_id, include_unexpired):
        outcomes.extend(sweep_resource_group(ctx, rg, dry_run=dry_run))
    outcomes.extend(sweep_kind(ctx, run_id, dry_run=dry_run))
    for o in outcomes:
        ctx.log.info("sweep.item", kind=o.kind, id=o.id, result=o.result, detail=o.detail)
    return outcomes
