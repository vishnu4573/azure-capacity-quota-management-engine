"""Names, ARM IDs, tags, pinned api-versions and request bodies for every sandbox resource.

API versions are grounded in Microsoft Learn REST references (binding rule 3):
Resource groups / providers 2021-04-01; Capacity Reservation Groups and Capacity Reservations 2024-03-01 (the
version whose CRG examples carry ``properties.sharingProfile``); user-assigned identities 2024-11-30; role
definitions / assignments 2022-04-01 (``condition`` + ``conditionVersion "2.0"``); AKS managedClusters /
agentPools 2024-09-01 (``properties.capacityReservationGroupID``).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Final

from gap17_sandbox.config import SandboxConfig

API_RESOURCES: Final = "2021-04-01"
API_COMPUTE: Final = "2024-03-01"
API_MSI: Final = "2024-11-30"
API_AUTHZ: Final = "2022-04-01"
API_AKS: Final = "2024-09-01"

CONTRIBUTOR_GUID: Final = "b24988ac-6180-42a0-ab88-20f7382dd24c"
# Fixed namespace so role-definition / role-assignment names are deterministic per run (idempotent PUTs).
_NAMESPACE: Final = uuid.UUID("6c0f3c1e-2a8f-4f0e-9a51-3d7c5b9e0a17")

TAG_SUITE: Final = "acrme-sandbox"
TAG_SUITE_VALUE: Final = "gap17"
TAG_RUN: Final = "acrme-sandbox-run"
TAG_EXPIRES: Final = "expires-at"


def deterministic_guid(run_id: str, purpose: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, f"{run_id}:{purpose}"))


def marker(run_id: str) -> str:
    """Written into role-assignment / role-definition descriptions (those resources cannot carry tags)."""
    return f"acrme-sandbox gap17 run={run_id}"


@dataclass(frozen=True)
class Names:
    cfg: SandboxConfig
    run_id: str

    @property
    def provider_sub(self) -> str:
        return self.cfg.azure.provider_subscription_id

    @property
    def workload_sub(self) -> str:
        return self.cfg.workload_subscription_id

    # resource groups
    @property
    def capacity_rg(self) -> str:
        return f"rg-capacity-{self.run_id}"

    @property
    def consumer_rg(self) -> str:
        return f"rg-consumer-{self.run_id}"

    def rg_id(self, sub: str, rg: str) -> str:
        return f"/subscriptions/{sub}/resourceGroups/{rg}"

    @property
    def capacity_rg_id(self) -> str:
        return self.rg_id(self.provider_sub, self.capacity_rg)

    @property
    def consumer_rg_id(self) -> str:
        return self.rg_id(self.workload_sub, self.consumer_rg)

    # capacity
    @property
    def crg_id(self) -> str:
        # `shared` is the preferred shared-pool token (`drfloor` stays valid); this sandbox uses `shared`.
        return f"{self.capacity_rg_id}/providers/Microsoft.Compute/capacityReservationGroups/crg-shared-{self.run_id}"

    @property
    def reservation_id(self) -> str:
        return f"{self.crg_id}/capacityReservations/cr-{self.run_id}"

    # identities
    @property
    def cluster_uami_id(self) -> str:
        return f"{self.capacity_rg_id}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-aks-{self.run_id}"

    @property
    def cpo_uami_id(self) -> str:
        return (
            f"{self.capacity_rg_id}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/"
            f"id-cpo-prereg-{self.run_id}"
        )

    # RBAC
    def role_definition_id(self, purpose: str) -> str:
        guid = deterministic_guid(self.run_id, f"roledef:{purpose}")
        return f"/subscriptions/{self.provider_sub}/providers/Microsoft.Authorization/roleDefinitions/{guid}"

    def role_name(self, purpose: str) -> str:
        return f"ACRME-SBX-{self.run_id}-{purpose}"

    def role_assignment_id(self, scope: str, purpose: str) -> str:
        guid = deterministic_guid(self.run_id, f"assign:{purpose}")
        return f"{scope}/providers/Microsoft.Authorization/roleAssignments/{guid}"

    def builtin_role_id(self, guid: str) -> str:
        return f"/subscriptions/{self.provider_sub}/providers/Microsoft.Authorization/roleDefinitions/{guid}"

    # AKS
    @property
    def aks_id(self) -> str:
        return f"{self.consumer_rg_id}/providers/Microsoft.ContainerService/managedClusters/aks-{self.run_id}"

    @property
    def agentpool_id(self) -> str:
        return f"{self.aks_id}/agentPools/crgpool"

    # kind
    @property
    def kind_cluster(self) -> str:
        return f"acrme-{self.run_id}"


def tags(run_id: str, expires_at: str, **extra: str) -> dict[str, str]:
    return {
        TAG_SUITE: TAG_SUITE_VALUE,
        TAG_RUN: run_id,
        TAG_EXPIRES: expires_at,
        "environment": "sandbox",
        "managed-by": "gap17-sandbox-suite",
        **extra,
    }


def is_owned(resource: dict[str, Any], run_id: str | None) -> bool:
    """True only when the resource carries the suite tag (and the run tag, when ``run_id`` is given)."""
    tag_map = resource.get("tags") or {}
    if not isinstance(tag_map, dict) or tag_map.get(TAG_SUITE) != TAG_SUITE_VALUE:
        return False
    return run_id is None or tag_map.get(TAG_RUN) == run_id


# -- request bodies ------------------------------------------------------------------------------------------
def rg_body(location: str, tag_map: dict[str, str]) -> dict[str, Any]:
    return {"location": location, "tags": tag_map}


def crg_body(location: str, zone: str | None, tag_map: dict[str, str], share_with: list[str] | None) -> dict[str, Any]:
    body: dict[str, Any] = {"location": location, "tags": tag_map}
    if zone:
        body["zones"] = [zone]
    if share_with is not None:
        body["properties"] = {
            "sharingProfile": {"subscriptionIds": [{"id": f"/subscriptions/{s}"} for s in share_with]}
        }
    return body


def reservation_body(
    location: str, zone: str | None, sku: str, capacity: int, tag_map: dict[str, str]
) -> dict[str, Any]:
    body: dict[str, Any] = {"location": location, "tags": tag_map, "sku": {"name": sku, "capacity": capacity}}
    if zone:
        body["zones"] = [zone]
    return body


def uami_body(location: str, tag_map: dict[str, str]) -> dict[str, Any]:
    return {"location": location, "tags": tag_map}


# Normative actions from design §6.3 (custom role definitions). Assignable scope is narrowed from the design's
# `rg-capacity-*` pattern to the one sandbox capacity RG (least privilege, rule 8).
CUSTOM_ROLES: Final[dict[str, list[str]]] = {
    "CRG-PreReg-Operator": [
        "Microsoft.Compute/capacityReservationGroups/read",
        "Microsoft.Compute/capacityReservationGroups/write",
        "Microsoft.Compute/capacityReservationGroups/capacityReservations/read",
        "Microsoft.Authorization/roleAssignments/read",
        "Microsoft.Authorization/roleAssignments/write",
        "Microsoft.Authorization/roleAssignments/delete",
        "Microsoft.Resources/subscriptions/resourceGroups/read",
    ],
    "CRG-AKS-Caller": [
        "Microsoft.Compute/capacityReservationGroups/read",
        "Microsoft.Compute/capacityReservationGroups/write",
        "Microsoft.Compute/capacityReservationGroups/deploy/action",
        "Microsoft.Compute/capacityReservationGroups/capacityReservations/read",
        "Microsoft.Compute/capacityReservationGroups/capacityReservations/deploy/action",
    ],
    "CRG-Consumer-Deploy": [
        "Microsoft.Compute/capacityReservationGroups/read",
        "Microsoft.Compute/capacityReservationGroups/deploy/action",
        "Microsoft.Compute/capacityReservationGroups/capacityReservations/read",
        "Microsoft.Compute/capacityReservationGroups/capacityReservations/deploy/action",
    ],
}


def role_definition_body(role_name: str, run_id: str, actions: list[str], scope: str) -> dict[str, Any]:
    return {
        "properties": {
            "roleName": role_name,
            "description": f"{marker(run_id)}; sandbox copy of the GAP-17 design §6.3 role",
            "type": "CustomRole",
            "permissions": [{"actions": actions, "notActions": [], "dataActions": [], "notDataActions": []}],
            "assignableScopes": [scope],
        }
    }


def constrain_roles_condition(role_definition_guids: list[str]) -> str:
    """Microsoft Learn 'constrain roles' delegation condition for roleAssignments write and delete."""
    allowed = ", ".join(role_definition_guids)
    attr = "Microsoft.Authorization/roleAssignments:RoleDefinitionId"
    return (
        "((!(ActionMatches{'Microsoft.Authorization/roleAssignments/write'})) OR "
        f"(@Request[{attr}] ForAnyOfAnyValues:GuidEquals {{{allowed}}})) AND "
        "((!(ActionMatches{'Microsoft.Authorization/roleAssignments/delete'})) OR "
        f"(@Resource[{attr}] ForAnyOfAnyValues:GuidEquals {{{allowed}}}))"
    )


def role_assignment_body(
    role_definition_id: str, principal_id: str, run_id: str, condition: str | None = None
) -> dict[str, Any]:
    props: dict[str, Any] = {
        "roleDefinitionId": role_definition_id,
        "principalId": principal_id,
        # New managed identities may not have replicated yet; principalType avoids the directory lookup.
        "principalType": "ServicePrincipal",
        "description": marker(run_id),
    }
    if condition is not None:
        props["condition"] = condition
        props["conditionVersion"] = "2.0"
    return {"properties": props}


def aks_body(location: str, dns_prefix: str, uami_id: str, tag_map: dict[str, str]) -> dict[str, Any]:
    return {
        "location": location,
        "tags": tag_map,
        "identity": {"type": "UserAssigned", "userAssignedIdentities": {uami_id: {}}},
        "properties": {
            "dnsPrefix": dns_prefix,
            "agentPoolProfiles": [
                {"name": "system", "mode": "System", "count": 1, "vmSize": "Standard_D2s_v5", "osType": "Linux"}
            ],
        },
    }


def agentpool_body(sku: str, count: int, zone: str | None, crg_id: str) -> dict[str, Any]:
    props: dict[str, Any] = {
        "count": count,
        "vmSize": sku,
        "mode": "User",
        "osType": "Linux",
        "capacityReservationGroupID": crg_id,
    }
    if zone:
        props["availabilityZones"] = [zone]
    return {"properties": props}
