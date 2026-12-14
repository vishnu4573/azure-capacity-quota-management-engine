"""Fleet-level checks across CRGPreRegistration CRs (OQ-04)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from .reconciler import Condition

SHARED_IDENTITY_WARNING = "SharedIdentityWarning"


def shared_identity_conditions(crs: Sequence[Mapping[str, Any]]) -> dict[str, Condition]:
    """Flag CRs whose DeploymentIdentity principal is also used by another domain.

    A shared identity is a valid configuration (OQ-04 is still open), so this yields a warning condition only; it
    never changes ``status.phase``.
    """
    domains_by_principal: dict[str, set[str]] = defaultdict(set)
    for cr in crs:
        for entry in cr["spec"].get("consumerRoles", []):
            if entry.get("role") == "DeploymentIdentity":
                domains_by_principal[str(entry["principalId"]).lower()].add(str(cr["spec"]["domainGroup"]))
    out: dict[str, Condition] = {}
    for cr in crs:
        for entry in cr["spec"].get("consumerRoles", []):
            if entry.get("role") != "DeploymentIdentity":
                continue
            domains = domains_by_principal[str(entry["principalId"]).lower()]
            if len(domains) > 1:
                out[str(cr["metadata"]["name"])] = Condition(
                    SHARED_IDENTITY_WARNING,
                    "True",
                    "SharedAcrossDomains",
                    f"DeploymentIdentity {entry['principalId']} is shared by domains {', '.join(sorted(domains))}",
                )
    return out
