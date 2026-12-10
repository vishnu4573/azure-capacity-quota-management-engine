"""OQ-04: shared vs per-domain DeploymentIdentity for PR-c (design §6.3, §13).

Both answers must work: per-domain identities give one assignment each; one identity listed twice collapses to a
single assignment (deterministic GUID). An empty principalId is rejected at admission (CRD ``minLength: 1`` and
the webhook). A principal shared across domain groups is legal but surfaces a ``SharedIdentityWarning`` condition.
"""

from __future__ import annotations

import shutil
import subprocess

import jsonschema
import pytest
import yaml

from .helpers import CLUSTER_ID, CLUSTER_UAMI, Harness, Obj, crg_id_for, make_cr, make_spec
from .model import admission
from .model.fleet import SHARED_IDENTITY_WARNING, shared_identity_conditions
from .model.phases import Phase
from .model.rbac import build_consumer_assignments
from .model.reconciler import Registration

WMS_DEPLOY = "33333333-3333-3333-3333-3333333333a1"
EXECML_DEPLOY = "33333333-3333-3333-3333-3333333333b2"


def _deploy_requests(spec: Obj, h: Harness) -> list[str]:
    reqs = build_consumer_assignments(spec, h.resolver, correlation_id="corr-oq04")
    return [r.principal_id for r in reqs if r.role_name == "CRG-Consumer-Deploy"]


def _domain_cr(domain: str, principal: str) -> Obj:
    crg = crg_id_for("centralus", "rg-capacity-us-centralus", f"crg-us-cus-shared-{domain}")
    spec = make_spec(
        domainGroup=domain,
        sharedPoolCrgId=crg,
        consumerRoles=[
            {"role": "ClusterUami", "clusterId": CLUSTER_ID, "principalId": CLUSTER_UAMI},
            {"role": "DeploymentIdentity", "principalId": principal},
        ],
    )
    return make_cr(spec, name=f"prereg-{domain}-prod-eus2-01--crg-us-cus-shared-{domain}")


def test_two_deployment_identities_yield_two_assignments(harness: Harness) -> None:
    spec = make_spec(
        consumerRoles=[
            {"role": "DeploymentIdentity", "principalId": WMS_DEPLOY},
            {"role": "DeploymentIdentity", "principalId": EXECML_DEPLOY},
        ]
    )
    assert sorted(_deploy_requests(spec, harness)) == sorted([WMS_DEPLOY, EXECML_DEPLOY])


def test_one_shared_identity_listed_twice_yields_one_assignment(harness: Harness) -> None:
    spec = make_spec(
        consumerRoles=[
            {"role": "DeploymentIdentity", "principalId": WMS_DEPLOY},
            {"role": "DeploymentIdentity", "principalId": WMS_DEPLOY.upper()},  # GUID case must not matter
        ]
    )
    assert _deploy_requests(spec, harness) == [WMS_DEPLOY]

    reg = Registration(make_cr(spec))
    harness.reconciler.run_pending(reg)
    assert len(harness.rbac_client.calls) == 1


@pytest.mark.parametrize("principal", ["", "   "])
def test_empty_principal_id_is_rejected_at_admission(principal: str, crd_version_schema: Obj, harness: Harness) -> None:
    cr = make_cr(make_spec(consumerRoles=[{"role": "DeploymentIdentity", "principalId": principal}]))

    verdict = admission.validate(cr)
    assert not verdict.allowed
    assert verdict.rule == "STRUCT-PRINCIPAL"
    if principal == "":  # the CRD schema (minLength: 1) already rejects the empty string
        with pytest.raises(jsonschema.ValidationError, match=r"should be non-empty|too short"):
            jsonschema.validate(cr, crd_version_schema)

    reg = Registration(cr)
    harness.reconciler.run_pending(reg)
    assert reg.phase is Phase.BLOCKED
    assert harness.rbac_client.calls == []  # nothing written for an invalid CR


def test_same_principal_across_wms_and_execml_is_a_warning_not_an_error(harness: Harness) -> None:
    wms, execml = _domain_cr("wms", WMS_DEPLOY), _domain_cr("execml", WMS_DEPLOY)
    other = _domain_cr("genai", EXECML_DEPLOY)

    conditions = shared_identity_conditions([wms, execml, other])

    assert set(conditions) == {wms["metadata"]["name"], execml["metadata"]["name"]}
    cond = conditions[wms["metadata"]["name"]]
    assert (cond.type, cond.status, cond.reason) == (SHARED_IDENTITY_WARNING, "True", "SharedAcrossDomains")
    assert "execml" in cond.message and "wms" in cond.message

    regs = [Registration(cr) for cr in (wms, execml)]
    for reg in regs:
        reg.set_condition(conditions[reg.name])
        harness.reconciler.run_pending(reg)
        assert reg.phase is Phase.RBAC_GRANTED  # the warning never blocks
        assert "Ready" not in reg.conditions
        assert reg.conditions[SHARED_IDENTITY_WARNING].status == "True"


@pytest.mark.integration
def test_server_side_dry_run_rejects_empty_principal_id(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Live API server with the CRD installed: kubectl --dry-run=server must reject an empty principalId."""
    kubectl = shutil.which("kubectl")
    if kubectl is None:
        pytest.skip("kubectl not on PATH")
    manifest = tmp_path_factory.mktemp("oq04") / "cr.yaml"
    manifest.write_text(
        yaml.safe_dump(make_cr(make_spec(consumerRoles=[{"role": "DeploymentIdentity", "principalId": ""}]))),
        "utf-8",
    )
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [kubectl, "apply", "--dry-run=server", "-f", str(manifest)], capture_output=True, text=True, check=False
    )
    assert proc.returncode != 0
    assert "principalId" in proc.stderr
