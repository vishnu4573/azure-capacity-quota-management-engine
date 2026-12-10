"""OQ-03: is ABAC-constrained role-assignment delegation enabled in the tenant? (design §6.3, §13)

id-cpo-prereg should hold role-assignment rights constrained by an ABAC condition ("constrain roles"). When the
tenant rejects the condition, the writer records ``abac_enabled=False``, writes the assignment without the
condition, logs a WARNING carrying the PIM fallback instruction and raises a ``ConfigurationWarning``.

The rejection error code (``AuthorizationConditionNotSupported``) is a working assumption that the live probe
must confirm; ``InvalidCondition`` (a malformed condition) is deliberately NOT treated as "unsupported".
"""

from __future__ import annotations

import logging

import pytest

from .fakes import FakeRoleAssignmentClient
from .helpers import CRG_ID, log_events
from .model.arm import ArmError
from .model.rbac import (
    ABAC_CONDITION_VERSION,
    PIM_FALLBACK_MESSAGE,
    ConfigurationWarning,
    RoleAssignmentRequest,
    RoleAssignmentWriter,
    capacity_rg_scope,
    constrain_roles_condition,
)

CPO_PRINCIPAL = "55555555-5555-5555-5555-555555555555"
ALLOWED_ROLE_GUIDS = ("b24988ac-6180-42a0-ab88-20f7382dd24c", "66666666-6666-6666-6666-666666666666")


def _delegation_request() -> RoleAssignmentRequest:
    return RoleAssignmentRequest(
        scope=capacity_rg_scope(CRG_ID),
        role_name="Role Based Access Control Administrator",
        role_definition_id="/providers/Microsoft.Authorization/roleDefinitions/77777777-7777-7777-7777-777777777777",
        principal_id=CPO_PRINCIPAL,
        description="GAP-17 PR-b delegation for id-cpo-prereg",
        condition=constrain_roles_condition(ALLOWED_ROLE_GUIDS),
    )


def test_condition_accepted_sets_abac_enabled_and_sends_condition_version_2(recwarn: pytest.WarningsRecorder) -> None:
    client = FakeRoleAssignmentClient()
    writer = RoleAssignmentWriter(client)

    result = writer.probe(_delegation_request(), correlation_id="corr-oq03-a")

    assert result.abac_delegation is True
    assert writer.abac_enabled is True
    (call,) = client.calls
    props = call.body["properties"]
    assert props["conditionVersion"] == ABAC_CONDITION_VERSION == "2.0"
    assert all(guid in props["condition"] for guid in ALLOWED_ROLE_GUIDS)
    assert not [w for w in recwarn if issubclass(w.category, ConfigurationWarning)]


def test_condition_not_supported_falls_back_without_condition_and_warns_pim(caplog: pytest.LogCaptureFixture) -> None:
    client = FakeRoleAssignmentClient()
    client.errors.append(ArmError(400, "AuthorizationConditionNotSupported", "conditions are not supported"))
    writer = RoleAssignmentWriter(client)
    caplog.set_level(logging.INFO, logger="acrme.gap17")

    with pytest.warns(ConfigurationWarning, match="PIM"):
        result = writer.probe(_delegation_request(), correlation_id="corr-oq03-b")

    assert writer.abac_enabled is False
    assert result.abac_delegation is False
    first, fallback = client.calls
    assert "condition" in first.body["properties"]
    assert "condition" not in fallback.body["properties"]
    assert "conditionVersion" not in fallback.body["properties"]
    assert fallback.name == first.name  # same deterministic assignment GUID: idempotent re-run
    warn = log_events(caplog.records, "PIM_FALLBACK_REQUIRED")
    assert [(lvl, p["message"], p["correlation_id"]) for lvl, p in warn] == [
        (logging.WARNING, PIM_FALLBACK_MESSAGE, "corr-oq03-b")
    ]

    # Later writes skip the condition up front and do not repeat the warning.
    writer.write(_delegation_request(), correlation_id="corr-oq03-b2")
    assert "condition" not in client.calls[-1].body["properties"]
    assert len(client.calls) == 3
    assert len(log_events(caplog.records, "PIM_FALLBACK_REQUIRED")) == 1


def test_invalid_condition_is_not_treated_as_unsupported(recwarn: pytest.WarningsRecorder) -> None:
    client = FakeRoleAssignmentClient()
    client.errors.append(ArmError(400, "InvalidCondition", "condition expression is malformed"))
    writer = RoleAssignmentWriter(client)

    with pytest.raises(ArmError, match="InvalidCondition"):
        writer.write(_delegation_request(), correlation_id="corr-oq03-c")

    assert writer.abac_enabled is None  # still unknown: a bad condition must fail loudly, not be dropped
    assert len(client.calls) == 1
    assert not [w for w in recwarn if issubclass(w.category, ConfigurationWarning)]


@pytest.mark.azure_live
def test_live_abac_condition_on_cpo_delegation(live_env: dict[str, str]) -> None:
    """Read-only: does id-cpo-prereg's delegation on the capacity RG carry an ABAC condition? (OQ-03 evidence)

    Needs ACRME_LIVE_CPO_PRINCIPAL_ID. Writing a conditioned assignment to probe tenant support is an IAM-team
    action (design §13) and is not automated here.
    """
    principal = live_env.get("ACRME_LIVE_CPO_PRINCIPAL_ID")
    if not principal:
        pytest.skip("ACRME_LIVE_CPO_PRINCIPAL_ID not set")
    identity = pytest.importorskip("azure.identity")
    authorization = pytest.importorskip("azure.mgmt.authorization")
    client = authorization.AuthorizationManagementClient(
        identity.DefaultAzureCredential(), live_env["ACRME_LIVE_SUBSCRIPTION_ID"]
    )
    scope = capacity_rg_scope(live_env["ACRME_LIVE_CRG_ID"])
    conditions = [
        (ra.condition, ra.condition_version)
        for ra in client.role_assignments.list_for_scope(scope, filter=f"principalId eq '{principal}'")
    ]
    print(f"OQ-03 result: conditions on id-cpo-prereg assignments at {scope}: {conditions}")
    assert conditions, "id-cpo-prereg has no role assignment at the capacity RG"
