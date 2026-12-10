"""Role-assignment requests (W3-W5, design §6.3, §7.2) and ABAC-constrained delegation (OQ-03).

ABAC conditions go in the request body as ``properties.condition`` + ``conditionVersion: "2.0"`` (Microsoft Learn,
*Add or edit Azure role assignment conditions using the REST API*). The error code ARM returns when a tenant
cannot accept a constrained delegation is NOT confirmed in Microsoft documentation; ``ABAC_UNSUPPORTED_CODES``
holds the working assumption and must be confirmed by the OQ-03 live probe. ``InvalidCondition`` (a malformed
condition) is deliberately not treated as "unsupported", so a bad condition fails loudly instead of being dropped.
"""

from __future__ import annotations

import logging
import uuid
import warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final, Protocol

from .arm import ArmError, ArmResponse
from .geo import resource_group_of
from .logs import LOGGER_NAME, log_event

#: Built-in Contributor role definition GUID (Microsoft Learn, Azure built-in roles).
CONTRIBUTOR_ROLE_GUID: Final[str] = "b24988ac-6180-42a0-ab88-20f7382dd24c"
DEFAULT_ROLE_BY_KIND: Final[dict[str, str]] = {
    "ClusterUami": "Contributor",
    "DeploymentIdentity": "CRG-Consumer-Deploy",
    "AksCaller": "CRG-AKS-Caller",
}
ABAC_UNSUPPORTED_CODES: Final[frozenset[str]] = frozenset({"AuthorizationConditionNotSupported"})
ABAC_CONDITION_VERSION: Final[str] = "2.0"
PIM_FALLBACK_MESSAGE: Final[str] = (
    "ABAC-constrained role-assignment delegation is not available in this tenant; assign id-cpo-prereg through a "
    "PIM-eligible assignment with automated activation instead (design §6.3, OQ-03)."
)
_GUID_NAMESPACE: Final[uuid.UUID] = uuid.uuid5(uuid.NAMESPACE_URL, "https://capacity.acrme.io/gap17/role-assignments")


class ConfigurationWarning(UserWarning):
    """A tenant capability the design prefers is missing; the controller continues on a documented fallback."""


class RoleDefinitionResolver(Protocol):
    """Looks up a custom role definition ID by name at a scope."""

    def resolve(self, scope: str, role_name: str) -> str: ...


class RoleAssignmentClient(Protocol):
    def put(self, scope: str, name: str, body: Mapping[str, Any]) -> ArmResponse: ...


@dataclass(frozen=True, slots=True)
class RoleAssignmentRequest:
    scope: str
    role_name: str
    role_definition_id: str
    principal_id: str
    description: str
    principal_type: str = "ServicePrincipal"
    condition: str | None = None
    condition_version: str | None = None

    @property
    def name(self) -> str:
        """Deterministic GUID = UUIDv5(scope:role:principal), so re-runs hit 409 RoleAssignmentExists (§7.1)."""
        return str(uuid.uuid5(_GUID_NAMESPACE, f"{self.scope.lower()}:{self.role_name}:{self.principal_id.lower()}"))

    def body(self) -> dict[str, Any]:
        props: dict[str, Any] = {
            "roleDefinitionId": self.role_definition_id,
            "principalId": self.principal_id,
            "principalType": self.principal_type,
            "description": self.description,
        }
        if self.condition is not None:
            props["condition"] = self.condition
            props["conditionVersion"] = self.condition_version or ABAC_CONDITION_VERSION
        return {"properties": props}

    def without_condition(self) -> RoleAssignmentRequest:
        return replace(self, condition=None, condition_version=None)


def subscription_of(arm_id: str) -> str:
    parts = arm_id.strip("/").split("/")
    if len(parts) < 2 or parts[0].lower() != "subscriptions":
        raise ValueError(f"not a subscription-scoped ARM ID: {arm_id}")
    return parts[1]


def capacity_rg_scope(crg_id: str) -> str:
    return f"/subscriptions/{subscription_of(crg_id)}/resourceGroups/{resource_group_of(crg_id)}"


def contributor_definition_id(scope: str) -> str:
    sub = subscription_of(scope)
    return f"/subscriptions/{sub}/providers/Microsoft.Authorization/roleDefinitions/{CONTRIBUTOR_ROLE_GUID}"


def constrain_roles_condition(role_definition_guids: Sequence[str]) -> str:
    """'Constrain roles' delegation condition for roleAssignments write and delete (Microsoft Learn examples)."""
    allowed = ", ".join(role_definition_guids)
    attr = "Microsoft.Authorization/roleAssignments:RoleDefinitionId"
    return (
        "((!(ActionMatches{'Microsoft.Authorization/roleAssignments/write'})) OR "
        f"(@Request[{attr}] ForAnyOfAnyValues:GuidEquals {{{allowed}}}))"
        " AND ((!(ActionMatches{'Microsoft.Authorization/roleAssignments/delete'})) OR "
        f"(@Resource[{attr}] ForAnyOfAnyValues:GuidEquals {{{allowed}}}))"
    )


def build_consumer_assignments(
    spec: Mapping[str, Any], resolver: RoleDefinitionResolver, *, correlation_id: str
) -> list[RoleAssignmentRequest]:
    """PR-c / PR-d / PR-e requests from ``spec.consumerRoles``; identical (scope, role, principal) collapse to one."""
    crg_id = str(spec["sharedPoolCrgId"])
    crg_name = crg_id.rstrip("/").rsplit("/", 1)[-1]
    rg_scope = capacity_rg_scope(crg_id)
    out: dict[str, RoleAssignmentRequest] = {}
    for entry in spec.get("consumerRoles", []):
        kind = str(entry["role"])
        role_name = str(entry.get("roleDefinition") or DEFAULT_ROLE_BY_KIND[kind])
        scope = rg_scope if kind == "ClusterUami" else crg_id
        definition = (
            contributor_definition_id(scope) if role_name == "Contributor" else resolver.resolve(scope, role_name)
        )
        request = RoleAssignmentRequest(
            scope=scope,
            role_name=role_name,
            role_definition_id=definition,
            principal_id=str(entry["principalId"]),
            description=f"GAP-17 prereg: {kind} for {crg_name} (corr={correlation_id})",
        )
        out.setdefault(request.name, request)
    return list(out.values())


@dataclass(frozen=True, slots=True)
class AbacProbeResult:
    abac_delegation: bool
    detail: str


class RoleAssignmentWriter:
    """Writes role assignments, detecting once whether ABAC conditions are accepted (OQ-03)."""

    def __init__(
        self, client: RoleAssignmentClient, *, abac_enabled: bool | None = None, logger: logging.Logger | None = None
    ) -> None:
        self._client = client
        self._abac_enabled = abac_enabled
        self._log = logger or logging.getLogger(LOGGER_NAME)
        self._pim_warned = False

    @property
    def abac_enabled(self) -> bool | None:
        """None = not probed yet."""
        return self._abac_enabled

    def write(self, request: RoleAssignmentRequest, *, correlation_id: str) -> ArmResponse:
        if self._abac_enabled is False:
            self.warn_pim_fallback(correlation_id)
            request = request.without_condition()
        try:
            resp = self._client.put(request.scope, request.name, request.body())
        except ArmError as err:
            if request.condition is not None and err.status == 400 and err.code in ABAC_UNSUPPORTED_CODES:
                self._abac_enabled = False
                log_event(
                    self._log, logging.ERROR, "ABAC_NOT_SUPPORTED", correlation_id, code=err.code, scope=request.scope
                )
                self.warn_pim_fallback(correlation_id)
                fallback = request.without_condition()
                return self._client.put(fallback.scope, fallback.name, fallback.body())
            raise
        if request.condition is not None:
            self._abac_enabled = True
        return resp

    def probe(self, request: RoleAssignmentRequest, *, correlation_id: str) -> AbacProbeResult:
        """Write ``request`` (which must carry a condition) and report whether the tenant accepted it."""
        if request.condition is None:
            raise ValueError("the ABAC probe request must carry a condition")
        self.write(request, correlation_id=correlation_id)
        enabled = bool(self._abac_enabled)
        detail = "condition accepted" if enabled else "condition rejected; PIM fallback required"
        log_event(self._log, logging.INFO, "ABAC_PROBE_RESULT", correlation_id, abac_delegation=enabled)
        return AbacProbeResult(enabled, detail)

    def warn_pim_fallback(self, correlation_id: str) -> None:
        """Log at WARNING and raise a ConfigurationWarning once per writer."""
        if self._pim_warned:
            return
        self._pim_warned = True
        log_event(self._log, logging.WARNING, "PIM_FALLBACK_REQUIRED", correlation_id, message=PIM_FALLBACK_MESSAGE)
        warnings.warn(PIM_FALLBACK_MESSAGE, ConfigurationWarning, stacklevel=3)
