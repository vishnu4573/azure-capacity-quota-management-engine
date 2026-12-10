"""Object-local admission checks of the ``crgpreregistration.capacity.acrme.io`` webhook (design §8.1).

Only checks decidable from the object are modelled. VR-01..VR-03 and VR-05 need Azure/catalogue lookups and are
out of scope for the offline model. ``STRUCT-*`` IDs are structural checks, not design VR numbers.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

NAMESPACE: Final[str] = "acrme-system"
_REQUIRED: Final[tuple[str, ...]] = (
    "prodSubscriptionId",
    "sharedPoolCrgId",
    "domainGroup",
    "homeRegion",
    "failoverRegion",
)


@dataclass(frozen=True, slots=True)
class AdmissionResult:
    allowed: bool
    rule: str | None = None
    message: str = ""


def _deny(rule: str, message: str) -> AdmissionResult:
    return AdmissionResult(False, rule, f"{rule}: {message}")


def validate(obj: Mapping[str, Any]) -> AdmissionResult:
    """Validate a ``CRGPreRegistration`` on CREATE/UPDATE; the denial message starts with the rule ID."""
    meta = obj.get("metadata", {})
    if meta.get("namespace") != NAMESPACE:
        return _deny("STRUCT-NAMESPACE", f"CRGPreRegistration must be created in {NAMESPACE}")
    spec = obj.get("spec")
    if not isinstance(spec, Mapping):
        return _deny("STRUCT-SPEC", "spec is required")
    missing = [f for f in _REQUIRED if not spec.get(f)]
    if missing:
        return _deny("STRUCT-REQUIRED", f"missing spec fields: {', '.join(missing)}")
    if spec["failoverRegion"] == spec["homeRegion"]:
        return _deny("VR-04", "failoverRegion must differ from homeRegion")
    for i, entry in enumerate(spec.get("consumerRoles", [])):
        principal = entry.get("principalId")
        if not isinstance(principal, str) or not principal.strip():
            return _deny("STRUCT-PRINCIPAL", f"consumerRoles[{i}] ({entry.get('role')}) needs a non-empty principalId")
        if entry.get("role") == "ClusterUami" and not entry.get("clusterId"):
            return _deny("STRUCT-CLUSTER", f"consumerRoles[{i}] ClusterUami entries must name the clusterId")
    return AdmissionResult(True)
