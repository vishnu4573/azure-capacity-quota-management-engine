"""Reconcile steps for one CRGPreRegistration (design §7.0 W2-W6, §7.5 errors, §7.7 probe, INV-3).

Each ``run_*`` method advances ``phase`` by one step. It returns a requeue delay in seconds after a transient
failure, or ``None`` when no timed retry is needed. In kopf these map to ``kopf.TemporaryError(delay=...)`` and
``kopf.PermanentError``.
"""

from __future__ import annotations

import logging
import random
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Protocol

from . import admission, geo
from .arm import ArmError, CrgClient
from .backoff import RetryPolicy, UniformSource, full_jitter_delay
from .lease import CrgLeaseRegistry, LeaseUnavailableError
from .logs import LOGGER_NAME, log_event
from .phases import Event, Phase, next_phase
from .rbac import RoleAssignmentWriter, RoleDefinitionResolver, build_consumer_assignments
from .sharing import (
    ReadBackMismatchError,
    SharingLimitExceededError,
    SharingProfileWriter,
    consumer_set,
    normalise_sub,
)

FREEZE_ON_ACRME_STATES: Final[frozenset[str]] = frozenset({"INCIDENT_HOLD"})
#: T10 break-glass. The design reuses the reconcile-requested annotation (§4); see the suite README open point.
BREAK_GLASS_ANNOTATION: Final[str] = "capacity.acrme.io/reconcile-requested"
DATA_RESIDENCY_CONDITION: Final[str] = "DataResidencyApprovalRequired"
_TRANSIENT_STATUSES: Final[frozenset[int]] = frozenset({409, 429})


@dataclass(frozen=True, slots=True)
class Condition:
    type: str
    status: str
    reason: str
    message: str = ""


@dataclass
class Registration:
    """In-memory view of one CR: metadata + spec (desired) and the status fields the model writes."""

    obj: dict[str, Any]
    phase: Phase = Phase.PENDING
    resume_phase: Phase | None = None
    retries: int = 0
    etag_conflicts: int = 0
    observed_crg_revision: str | None = None
    conditions: dict[str, Condition] = field(default_factory=dict)
    correlation_id: str = field(default_factory=lambda: str(uuid.uuid4()))

    @property
    def spec(self) -> dict[str, Any]:
        spec = self.obj["spec"]
        assert isinstance(spec, dict)
        return spec

    @property
    def name(self) -> str:
        return str(self.obj["metadata"]["name"])

    @property
    def annotations(self) -> Mapping[str, str]:
        ann = self.obj["metadata"].get("annotations", {})
        return ann if isinstance(ann, Mapping) else {}

    def set_condition(self, condition: Condition) -> None:
        self.conditions[condition.type] = condition

    def status(self) -> dict[str, Any]:
        """CRD-shaped ``status`` (validated against the CRD schema by the tests)."""
        out: dict[str, Any] = {
            "phase": self.phase.value,
            "retries": self.retries,
            "correlationId": self.correlation_id,
            "conditions": [
                {"type": c.type, "status": c.status, "reason": c.reason, "message": c.message}
                for c in self.conditions.values()
            ],
        }
        if self.observed_crg_revision is not None:
            out["observedCrgRevision"] = self.observed_crg_revision
        return out


class AlertSink(Protocol):
    def emit(self, alert: str, severity: int, correlation_id: str, **fields: Any) -> None: ...


class AcrmeStateProvider(Protocol):
    def state(self, region: str) -> str: ...


class AssociationProbe(Protocol):
    """Synthetic AKS node-pool association with ``--crg-id`` (design §7.7). Raises ArmError on failure."""

    def associate(self, crg_id: str, cluster_id: str) -> None: ...


class WriteFrozenError(RuntimeError):
    """INV-3: ACRME is in a freeze state for the region and no break-glass annotation is present."""


@dataclass
class ReconcilerPorts:
    crg_client: CrgClient
    rbac_writer: RoleAssignmentWriter
    resolver: RoleDefinitionResolver
    leases: CrgLeaseRegistry
    alerts: AlertSink
    acrme: AcrmeStateProvider
    probe: AssociationProbe | None = None
    rng: UniformSource = field(default_factory=random.Random)


class Reconciler:
    def __init__(
        self,
        ports: ReconcilerPorts,
        *,
        policy: RetryPolicy | None = None,
        holder: str = "crgpreregistration-controller",
        hard_consumer_limit: int = 100,
        logger: logging.Logger | None = None,
    ) -> None:
        self.ports = ports
        self.policy = policy or RetryPolicy()
        self.holder = holder
        self._log = logger or logging.getLogger(LOGGER_NAME)
        self.sharing = SharingProfileWriter(
            ports.crg_client, ports.leases, holder, hard_consumer_limit=hard_consumer_limit, logger=self._log
        )

    # -- state handling -------------------------------------------------------------------------------------
    def transition(self, reg: Registration, event: Event) -> Phase:
        before = reg.phase
        if event is Event.TRANSIENT_ERROR:
            reg.resume_phase = before
        reg.phase = next_phase(before, event, resume_phase=reg.resume_phase)
        log_event(
            self._log,
            logging.INFO,
            "STATE_TRANSITION",
            reg.correlation_id,
            name=reg.name,
            from_phase=before.value,
            to_phase=reg.phase.value,
            trigger=event.value,
        )
        return reg.phase

    def resume(self, reg: Registration) -> Phase:
        """Backoff timer fired: re-enter the step that failed."""
        return self.transition(reg, Event.RETRY_DUE)

    def assert_writable(self, reg: Registration) -> None:
        region = str(reg.spec["failoverRegion"])
        state = self.ports.acrme.state(region)
        if state in FREEZE_ON_ACRME_STATES and BREAK_GLASS_ANNOTATION not in reg.annotations:
            log_event(self._log, logging.WARNING, "WRITE_FROZEN", reg.correlation_id, region=region, acrme_state=state)
            raise WriteFrozenError(f"INV-3: writes frozen for {region} while ACRME is {state}")

    def _succeeded(self, reg: Registration) -> None:
        reg.retries = 0
        reg.etag_conflicts = 0
        reg.resume_phase = None

    # -- W2-W5 ----------------------------------------------------------------------------------------------
    def run_pending(self, reg: Registration) -> float | None:
        self.assert_writable(reg)
        verdict = admission.validate(reg.obj)
        if not verdict.allowed:
            return self._block(reg, verdict.rule or "VALIDATION", verdict.message)
        spec = reg.spec
        home, failover = str(spec["homeRegion"]), str(spec["failoverRegion"])
        try:
            expected_rg = geo.capacity_rg_name(failover)
            cross_geo = geo.is_cross_geo(home, failover)
        except geo.UnknownRegionError as err:
            return self._block(reg, "VR-02", f"region not in the CRG catalogue: {err}")
        actual_rg = geo.resource_group_of(str(spec["sharedPoolCrgId"]))
        if actual_rg.lower() != expected_rg:
            return self._block(reg, "VR-02", f"CRG resource group {actual_rg} is not {expected_rg} (failover region)")
        if cross_geo:
            self._flag_cross_geo(reg, home, failover)
        try:
            for request in build_consumer_assignments(spec, self.ports.resolver, correlation_id=reg.correlation_id):
                self.ports.rbac_writer.write(request, correlation_id=reg.correlation_id)
        except ArmError as err:
            return self.handle_error(reg, err)
        self._succeeded(reg)
        reg.set_condition(Condition("RbacGranted", "True", "AssignmentsPresent"))
        self.transition(reg, Event.VALIDATION_PASSED)
        return None

    def _flag_cross_geo(self, reg: Registration, home: str, failover: str) -> None:
        home_b, fail_b = geo.residency_boundary(home), geo.residency_boundary(failover)
        log_event(
            self._log,
            logging.INFO,
            "CrossGeoRegistration",
            reg.correlation_id,
            name=reg.name,
            home_region=home,
            failover_region=failover,
            home_boundary=home_b,
            failover_boundary=fail_b,
        )
        reg.set_condition(
            Condition(
                DATA_RESIDENCY_CONDITION,
                "True",
                "CrossGeoFailoverCrg",
                f"Failover CRG in {failover} ({fail_b}) is outside the home boundary {home_b}; a per-domain "
                "data-residency approval must be on record. This condition does not block registration.",
            )
        )

    def _block(self, reg: Registration, rule: str, message: str) -> float | None:
        """Hard failure: BLOCKED, no timed retry (re-evaluated on the next reconcile)."""
        reg.set_condition(Condition("Ready", "False", rule, message))
        self.transition(reg, Event.VALIDATION_HARD_FAIL)
        log_event(self._log, logging.WARNING, "PREREG_BLOCKED", reg.correlation_id, name=reg.name, rule=rule)
        return None

    # -- W6 -------------------------------------------------------------------------------------------------
    def run_share(self, reg: Registration) -> float | None:
        self.assert_writable(reg)
        crg_id = str(reg.spec["sharedPoolCrgId"])
        try:
            with self.ports.leases.hold(crg_id, self.holder):
                result = self.sharing.add_consumer(
                    crg_id, str(reg.spec["prodSubscriptionId"]), correlation_id=reg.correlation_id
                )
        except LeaseUnavailableError:
            log_event(self._log, logging.INFO, "LEASE_BUSY", reg.correlation_id, crg_id=crg_id)
            return self.policy.base_backoff_seconds  # not a failure: another pass holds the CRG
        except SharingLimitExceededError as err:
            return self._block(reg, "VR-07", str(err))
        except (ArmError, ReadBackMismatchError) as err:
            return self.handle_error(reg, err)
        self._succeeded(reg)
        reg.observed_crg_revision = result.revision
        reg.set_condition(Condition("SharingProfileActive", "True", "InSharingProfile"))
        self.transition(reg, Event.SHARE_OK)
        return None

    # -- §7.5 -----------------------------------------------------------------------------------------------
    def handle_error(self, reg: Registration, err: Exception) -> float | None:
        if isinstance(err, ArmError) and err.status == 412:
            reg.etag_conflicts += 1
            if reg.etag_conflicts <= self.policy.max_etag_conflicts:
                self.transition(reg, Event.TRANSIENT_ERROR)
                log_event(self._log, logging.INFO, "ETAG_CONFLICT", reg.correlation_id, conflicts=reg.etag_conflicts)
                return full_jitter_delay(0, self.policy, self.ports.rng)
        elif isinstance(err, ArmError) and err.status == 403 and err.code == "AuthorizationFailed":
            reg.set_condition(Condition("Ready", "False", "IdentityMisconfigured", str(err)))
            self.transition(reg, Event.IDENTITY_MISCONFIGURED)
            self.ports.alerts.emit("PREREG_IDENTITY_MISCONFIG", 2, reg.correlation_id, name=reg.name)
            return None
        elif not _is_transient(err):
            raise err
        self.transition(reg, Event.TRANSIENT_ERROR)
        if reg.retries >= self.policy.max_retries:
            return self._fail(reg, err)
        retry_after = err.retry_after if isinstance(err, ArmError) else None
        delay = full_jitter_delay(reg.retries, self.policy, self.ports.rng, retry_after=retry_after)
        reg.retries += 1
        log_event(self._log, logging.WARNING, "RETRY_SCHEDULED", reg.correlation_id, attempt=reg.retries, delay=delay)
        return delay

    def _fail(self, reg: Registration, err: Exception) -> float | None:
        """Retries exhausted: FAILED + Sev-2; no timed retry (kopf.PermanentError)."""
        status = err.status if isinstance(err, ArmError) else None
        code = err.code if isinstance(err, ArmError) else type(err).__name__
        operation = err.operation if isinstance(err, ArmError) else ""
        message = f"code={code} status={status} operation={operation} correlationId={reg.correlation_id}"
        reg.set_condition(Condition("Ready", "False", "RetriesExhausted", message))
        self.transition(reg, Event.RETRIES_EXHAUSTED)
        self.ports.alerts.emit("PREREG_FAILED", 2, reg.correlation_id, name=reg.name, code=code, status=status)
        log_event(self._log, logging.ERROR, "PREREG_FAILED", reg.correlation_id, name=reg.name, code=code)
        return None

    # -- §7.7 synthetic probe (OQ-02) -------------------------------------------------------------------------
    def verify_association(self, reg: Registration) -> float | None:
        """Probe AKS association for each ClusterUami. Never escalates the UAMI role automatically."""
        if self.ports.probe is None:
            return None
        crg_id = str(reg.spec["sharedPoolCrgId"])
        for entry in reg.spec.get("consumerRoles", []):
            if entry.get("role") != "ClusterUami":
                continue
            role = str(entry.get("roleDefinition") or "Contributor")
            try:
                self.ports.probe.associate(crg_id, str(entry["clusterId"]))
            except ArmError as err:
                if err.status == 403 and err.code == "LinkedAuthorizationFailed":
                    reason = "InsufficientUamiRole" if role == "CRG-AKS-Associate" else "AssociationAuthorizationFailed"
                    log_event(
                        self._log,
                        logging.ERROR,
                        "LinkedAuthorizationFailed",
                        reg.correlation_id,
                        name=reg.name,
                        cluster_id=entry["clusterId"],
                        uami_role=role,
                    )
                    reg.set_condition(Condition("Ready", "False", reason, str(err)))
                    self.transition(reg, Event.UAMI_ROLE_INSUFFICIENT)
                    self.ports.alerts.emit("PREREG_UAMI_ROLE_INSUFFICIENT", 2, reg.correlation_id, uami_role=role)
                    return None
                return self.handle_error(reg, err)
        return None

    def verify_only(self, reg: Registration) -> bool:
        """Read-only PR-a check, allowed during INV-3 freezes."""
        resp = self.ports.crg_client.get(str(reg.spec["sharedPoolCrgId"]))
        return normalise_sub(str(reg.spec["prodSubscriptionId"])) in consumer_set(resp)


def _is_transient(err: Exception) -> bool:
    if isinstance(err, ReadBackMismatchError):
        return True
    if not isinstance(err, ArmError):
        return False
    if err.status == 409 and err.code == "RoleAssignmentExists":
        return False
    return (
        err.status in _TRANSIENT_STATUSES
        or err.status >= 500
        or (err.status == 400 and err.code == "PrincipalNotFound")
    )
