"""OQ-02: minimum role for the cluster UAMI - built-in Contributor (default) vs custom CRG-AKS-Associate.

Design §6.3 / R-02 / §13: the default stays Contributor on the capacity RG (Microsoft-documented). A narrower
custom role is allowed but must be proven by the §7.7 synthetic association probe. If the probe fails with
403 ``LinkedAuthorizationFailed`` the registration goes to BLOCKED with reason ``InsufficientUamiRole``; the
controller never escalates to Contributor on its own (that is a human, security-reviewed change).
"""

from __future__ import annotations

import pytest

from .helpers import CLUSTER_ID, CLUSTER_UAMI, CRG_ID, Harness, make_cr, make_spec
from .model.arm import ArmError
from .model.phases import Phase
from .model.rbac import CONTRIBUTOR_ROLE_GUID, capacity_rg_scope
from .model.reconciler import Registration


def _uami_spec(role_definition: str) -> dict[str, object]:
    return make_spec(
        consumerRoles=[
            {
                "role": "ClusterUami",
                "clusterId": CLUSTER_ID,
                "principalId": CLUSTER_UAMI,
                "roleDefinition": role_definition,
            },
            {"role": "DeploymentIdentity", "principalId": "33333333-3333-3333-3333-333333333333"},
        ]
    )


def _uami_puts(h: Harness) -> list[dict[str, object]]:
    return [
        dict(c.body["properties"]) for c in h.rbac_client.calls if c.body["properties"]["principalId"] == CLUSTER_UAMI
    ]


def test_default_contributor_is_granted_on_capacity_rg_and_probe_passes(harness: Harness) -> None:
    reg = Registration(make_cr(_uami_spec("Contributor")))

    assert harness.reconciler.run_pending(reg) is None

    assert reg.phase is Phase.RBAC_GRANTED
    (uami,) = _uami_puts(harness)
    assert str(uami["roleDefinitionId"]).endswith(f"/roleDefinitions/{CONTRIBUTOR_ROLE_GUID}")
    assert harness.rbac_client.calls[0].scope == capacity_rg_scope(CRG_ID)  # RG scope, not the CRG
    assert all(role != "Contributor" for _, role in harness.resolver.lookups)  # built-in: no custom lookup

    reg.phase = Phase.VERIFYING
    assert harness.reconciler.verify_association(reg) is None
    assert reg.phase is Phase.VERIFYING
    assert harness.probe.calls == [(CRG_ID, CLUSTER_ID)]


def test_custom_crg_aks_associate_is_resolved_and_accepted_when_probe_passes(harness: Harness) -> None:
    reg = Registration(make_cr(_uami_spec("CRG-AKS-Associate")))

    harness.reconciler.run_pending(reg)

    (uami,) = _uami_puts(harness)
    assert (capacity_rg_scope(CRG_ID), "CRG-AKS-Associate") in harness.resolver.lookups
    assert str(uami["roleDefinitionId"]).endswith(harness.resolver.guid_for("CRG-AKS-Associate"))
    assert CONTRIBUTOR_ROLE_GUID not in str(uami["roleDefinitionId"])

    reg.phase = Phase.VERIFYING
    harness.reconciler.verify_association(reg)
    assert reg.phase is Phase.VERIFYING
    assert "Ready" not in reg.conditions
    assert harness.alerts.alerts == []


def test_linked_authorization_failed_blocks_with_insufficient_uami_role_and_never_escalates(harness: Harness) -> None:
    reg = Registration(make_cr(_uami_spec("CRG-AKS-Associate")))
    harness.reconciler.run_pending(reg)
    writes_before = list(harness.rbac_client.calls)
    reg.phase = Phase.VERIFYING
    harness.probe.error = ArmError(
        403, "LinkedAuthorizationFailed", "missing .../capacityReservationGroups/deploy/action"
    )

    assert harness.reconciler.verify_association(reg) is None

    assert reg.phase is Phase.BLOCKED
    ready = reg.conditions["Ready"]
    assert (ready.status, ready.reason) == ("False", "InsufficientUamiRole")
    assert [(a.name, a.severity) for a in harness.alerts.alerts] == [("PREREG_UAMI_ROLE_INSUFFICIENT", 2)]
    # No automatic Contributor retry: no new role assignment of any kind, and the probe ran exactly once.
    assert harness.rbac_client.calls == writes_before
    assert len(harness.probe.calls) == 1
    assert reg.retries == 0


@pytest.mark.azure_live
def test_live_uami_role_on_capacity_rg(live_env: dict[str, str]) -> None:
    """Read-only: report which role the DR-standby cluster UAMI holds on the capacity RG (OQ-02 evidence).

    Needs ACRME_LIVE_CLUSTER_UAMI_PRINCIPAL_ID. Rule 2 scope: engineers and agents run live checks through the
    Azure MCP server; this skeleton is for a sandbox CI job using Workload Identity / DefaultAzureCredential.
    The association probe itself (az aks nodepool add --crg-id) creates resources and is deliberately left to the
    R1 runbook, not to this test.
    """
    principal = live_env.get("ACRME_LIVE_CLUSTER_UAMI_PRINCIPAL_ID")
    if not principal:
        pytest.skip("ACRME_LIVE_CLUSTER_UAMI_PRINCIPAL_ID not set")
    identity = pytest.importorskip("azure.identity")
    authorization = pytest.importorskip("azure.mgmt.authorization")
    scope = capacity_rg_scope(live_env["ACRME_LIVE_CRG_ID"])
    client = authorization.AuthorizationManagementClient(
        identity.DefaultAzureCredential(), live_env["ACRME_LIVE_SUBSCRIPTION_ID"]
    )
    roles = [
        ra.role_definition_id.rsplit("/", 1)[-1]
        for ra in client.role_assignments.list_for_scope(scope, filter=f"principalId eq '{principal}'")
    ]
    print(f"OQ-02 result: UAMI role definitions on {scope}: {roles}")
    assert roles, "the cluster UAMI has no role assignment on the capacity RG"
