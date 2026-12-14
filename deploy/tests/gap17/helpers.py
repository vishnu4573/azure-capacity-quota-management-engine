"""Shared constants, CR builders and the reconciler test harness (imported by tests; fixtures live in conftest)."""

from __future__ import annotations

import copy
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .fakes import (
    FakeCrgClient,
    FakeProbe,
    FakeResolver,
    FakeRoleAssignmentClient,
    RecordingAlerts,
    RecordingRng,
    StaticAcrme,
)
from .model.backoff import RetryPolicy
from .model.lease import CrgLeaseRegistry
from .model.logs import LOGGER_NAME
from .model.phases import Phase
from .model.rbac import RoleAssignmentWriter
from .model.reconciler import Reconciler, ReconcilerPorts, Registration

REPO = Path(__file__).resolve().parents[3]
CRD_PATH = REPO / "deploy" / "crds" / "crgpreregistrations.capacity.acrme.io.yaml"
# Placeholder GUIDs only (same style as deploy/samples); no real tenant or subscription IDs.
PLAT_CAP_SUB = "11111111-1111-1111-1111-111111111111"
PROD_SUB = "00000000-0000-0000-0000-0000000000aa"
CLUSTER_UAMI = "22222222-2222-2222-2222-222222222222"
DEPLOY_ID = "33333333-3333-3333-3333-333333333333"
AKS_CALLER = "44444444-4444-4444-4444-444444444444"
CRG_ID = (
    f"/subscriptions/{PLAT_CAP_SUB}/resourceGroups/rg-capacity-us-centralus/providers/"
    "Microsoft.Compute/capacityReservationGroups/crg-us-cus-shared-wms"
)
CLUSTER_ID = (
    f"/subscriptions/{PROD_SUB}/resourceGroups/rg-aks-wms-dr/providers/"
    "Microsoft.ContainerService/managedClusters/aks-wms-dr-0"
)

Obj = dict[str, Any]


def crg_id_for(failover_region: str, rg: str, name: str = "crg-test-shared-wms") -> str:
    """A CRG ARM ID in ``rg`` (the failover region is only used by callers for readability)."""
    del failover_region
    return (
        f"/subscriptions/{PLAT_CAP_SUB}/resourceGroups/{rg}/providers/"
        f"Microsoft.Compute/capacityReservationGroups/{name}"
    )


def make_spec(**overrides: Any) -> Obj:
    """Minimal valid ``CRGPreRegistration.spec`` (mirrors deploy/samples/crgpreregistration-shared.yaml)."""
    spec: Obj = {
        "prodSubscriptionId": PROD_SUB,
        "prodSubscriptionAlias": "sub-plat-compute-wms-prod-eus2-01",
        "sharedPoolCrgId": CRG_ID,
        "crgOrdinal": 1,
        "domainGroup": "wms",
        "homeRegion": "eastus2",
        "failoverRegion": "centralus",
        "zoneMapping": {"mode": "Auto"},
        "consumerRoles": [
            {
                "role": "ClusterUami",
                "clusterId": CLUSTER_ID,
                "principalId": CLUSTER_UAMI,
                "roleDefinition": "Contributor",
            },
            {"role": "DeploymentIdentity", "principalId": DEPLOY_ID},
            {"role": "AksCaller", "principalId": AKS_CALLER},
        ],
        "desiredState": "Registered",
    }
    spec.update(copy.deepcopy(overrides))
    return spec


def make_cr(spec: Obj | None = None, *, name: str = "prereg-wms-prod-eus2-01--crg-us-cus-shared-wms") -> Obj:
    return {
        "apiVersion": "capacity.acrme.io/v1alpha1",
        "kind": "CRGPreRegistration",
        "metadata": {"name": name, "namespace": "acrme-system"},
        "spec": copy.deepcopy(spec) if spec is not None else make_spec(),
    }


def phase_of(reg: Registration) -> Phase:
    """Read the phase without letting mypy keep an earlier narrowing across reconciler calls."""
    return reg.phase


def log_events(records: list[logging.LogRecord], event: str | None = None) -> list[tuple[int, Obj]]:
    """Decode the JSON log lines emitted by ``model.logs.log_event`` as (level, payload) pairs."""
    out: list[tuple[int, Obj]] = []
    for rec in records:
        if rec.name != LOGGER_NAME:
            continue
        payload = json.loads(rec.getMessage())
        assert isinstance(payload, dict)
        if event is None or payload.get("event") == event:
            out.append((rec.levelno, payload))
    return out


def strip_k8s_extensions(node: Any) -> Any:
    """Drop ``x-kubernetes-*`` keys so the CRD schema can be used with jsonschema."""
    if isinstance(node, dict):
        return {k: strip_k8s_extensions(v) for k, v in node.items() if not k.startswith("x-kubernetes-")}
    if isinstance(node, list):
        return [strip_k8s_extensions(v) for v in node]
    return node


@dataclass
class Harness:
    """A reconciler wired to fakes, with handles on every fake for assertions."""

    reconciler: Reconciler
    crg: FakeCrgClient
    rbac_client: FakeRoleAssignmentClient
    resolver: FakeResolver
    alerts: RecordingAlerts
    acrme: StaticAcrme
    probe: FakeProbe
    rng: RecordingRng
    leases: CrgLeaseRegistry


def build_harness(
    *,
    emit_etag: bool = True,
    existing_consumers: tuple[str, ...] = ("cccccccc-0000-0000-0000-000000000001",),
    policy: RetryPolicy | None = None,
    abac_enabled: bool | None = None,
    put_delay: float = 0.0,
    rng_fraction: float = 1.0,
) -> Harness:
    crg = FakeCrgClient(existing_consumers, emit_etag=emit_etag, put_delay=put_delay)
    rbac_client = FakeRoleAssignmentClient()
    resolver = FakeResolver()
    alerts = RecordingAlerts()
    acrme = StaticAcrme()
    probe = FakeProbe()
    rng = RecordingRng(fraction=rng_fraction)
    leases = CrgLeaseRegistry()
    ports = ReconcilerPorts(
        crg_client=crg,
        rbac_writer=RoleAssignmentWriter(rbac_client, abac_enabled=abac_enabled),
        resolver=resolver,
        leases=leases,
        alerts=alerts,
        acrme=acrme,
        probe=probe,
        rng=rng,
    )
    return Harness(Reconciler(ports, policy=policy), crg, rbac_client, resolver, alerts, acrme, probe, rng, leases)
