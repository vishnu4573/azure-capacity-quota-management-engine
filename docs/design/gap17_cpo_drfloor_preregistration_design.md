---
title: "GAP-17 Engineering Design — CPO Pre-Registration of Prod Subscriptions on DR-floor CRGs"
subtitle: "ACRME / Capacity Management — Azure CRG Phase 2"
date: "December 2026"
---

| Field | Value |
|-------|-------|
| Document | GAP-17 Engineering Design — CPO DR-floor Pre-Registration Automation |
| Version | Draft v0.4 |
| Status | For Platform Engineering + Cloud Ops review |
| Parent document | Azure CRG Phase 2 Target-State Architecture v0.3 — §8.1, §8.4, §8.5, §8.6, §9.1, §11, GAP-17 (also touches GAP-01, GAP-13, GAP-16, GAP-19) |
| Owner | Central Platform Engineering (CRG owner) — CPO team |
| Consumers | Cloud Ops, QCE team, Security/IAM, DR program, domain platform leads |
| Date | 10 December 2026 |
| Change log | v0.4 (10 Dec 2026): Binding Project Rules alignment. Controller implementation language changed from Go/controller-runtime to **Python (kopf 1.45.x) + Azure SDK for Python with Workload Identity** (Rule 4; §1.1, §6.1, §7.0, §7.1); Rust `kube-rs` named as fallback. CRD-first rationale and REST-API justification stated (Rule 1; §6.2). Runtime-vs-agent Azure access scope stated (Rule 2; §6.3). All Azure/Kubernetes API versions grounded against Microsoft Learn (Rule 3; §7.1a), closing OQ-05 (List Locations `2022-12-01`). Normative manifests now live in the repo under `deploy/` (CRDs with CEL rules, RBAC, kopf peering, samples). Test-suite sync (`deploy/tests/gap17/`): `consumerRoles[].principalId` gets `minLength: 1` (OQ-04) and two informational, non-blocking condition types are added, `DataResidencyApprovalRequired` (OQ-06) and `SharedIdentityWarning` (OQ-04) (§6.1). v0.3 (10 Dec 2026): K8s CRDs designated primary interaction mode; REST APIs secondary; CRD schema added (§6.1); controller reconcile loop replaces workflow steps (§7); admission webhook validation (§8.1); operator config CRD (§10). Also: triggers expressed as CR operations (§4), `status.phase` on the CR (§5), REST API documented as thin wrapper (§6.2), identities renumbered §6.3, audit adds K8s audit log (§9), `kubectl` examples (Appendix A). v0.2 (10 Dec 2026): added `shared` as a second approved `{crg-type}` token alongside `drfloor` (§3.1); VR-02, §7.8, §7.9, §6.2, GR-3, §10 and §14 updated to accept either token. v0.1 (9 Dec 2026): initial draft |

---

## 1. Purpose and Scope

### 1.1 Purpose

This document specifies how the Cluster Provisioning Operator (CPO) automatically **pre-registers** every domain's Prod Compute subscription as a consumer of the `drfloor` Capacity Reservation Group (CRG) in that subscription's failover region, **before** any DR event. It closes GAP-17 of the Phase 2 architecture (v0.3), which is a blocking Phase 2 prerequisite.

**Interaction surfaces (v0.3).** The CPO pre-registration service exposes two interaction surfaces. The **primary** surface is the Kubernetes API: operators and automation create `CRGPreRegistration` custom resources (CRs) in the `acrme-system` namespace; the CPO controller reconciles them. The **secondary** surface is a REST API (§6.2) that creates or deletes the underlying CRs on behalf of callers that cannot reach the Kubernetes API server directly.

| Surface | Mode | Callers | Source of truth |
|---------|------|---------|-----------------|
| Kubernetes API — `CRGPreRegistration` (`capacity.acrme.io/v1alpha1`) | **Primary** | Subscription vending pipeline, CPO trigger controller, GitOps (Flux/Argo), operators via `kubectl` | Yes — the CR `spec` is desired state, `status` is observed state |
| REST API — `/api/v1/prereg` | **Secondary** | CI/CD without cluster access, portal, admin / break-glass tooling | No — thin wrapper that creates / reads / deletes CRs |

The reconciling component is the `crgpreregistration-controller`, which runs in the `cpo` deployment on the CPO management cluster. It is written in **Python using the kopf operator framework (1.45.x)** and calls Azure through the Azure SDK for Python authenticated with AKS Workload Identity (v0.4, Rule 4: Python first; Go/controller-runtime is superseded). Rust with `kube-rs` is the documented fallback if a measured performance or memory limit is ever hit; at the expected fleet size (hundreds of CRs, reconcile interval in minutes, I/O-bound on ARM) Python is not the bottleneck. The normative manifests are in the repository under `deploy/` (`deploy/crds/`, `deploy/rbac/`, `deploy/kopf/`, `deploy/samples/`).

It covers:

1. **Triggers** — which lifecycle events cause registration, re-registration or deregistration.
2. **Registration API calls** — the exact Azure control-plane operations, their order, idempotency and concurrency rules.
3. **Rollback and deregistration** — partial-failure compensation and safe removal.
4. **Audit logging** — event schema, sinks, retention, alerts and KPIs.
5. **Reconciliation** — continuous drift detection between desired and actual state.

### 1.2 Out of scope

- Sizing of `drfloor` reservations (QCE capacity contract, architecture §6.3 / §7.2).
- The DR declaration workflow itself (ACRME engine states `STEADY_STATE → DR_DECLARATION_PENDING → DR_EVENT_ACTIVE → FAILBACK_PENDING`, `INCIDENT_HOLD`). This document defines only the hand-off contract: at `DR_EVENT_ACTIVE`, the CPO may rely on registrations in state `ACTIVE_STANDBY`.
- Expansion approvals (architecture §10.4) and chargeback (§10).
- CVAL drill isolation policy (GAP-19) — referenced only where it gates DR-time association.

### 1.3 Problem statement

With CRG Sharing (Preview), a consumer subscription can only deploy into a CRG owned by another subscription if, **before** the deployment: (a) its subscription ID is in the CRG's `sharingProfile`, (b) the right RBAC exists in both subscriptions, and (c) for AKS, the cluster identity and the API caller have the permissions AKS requires. None of these can be safely created at DR time:

- RBAC propagation for AKS managed identities can take **up to 60 minutes** (Microsoft Learn, AKS + CRG). That is longer than the DR swap window.
- `sharingProfile` updates are a **whole-list replace**. Running them in bulk during an incident, alongside other CPO writes, risks clobbering other consumers.
- An incident is the worst time to discover a missing permission, an exhausted 100-consumer list or missing consumer quota.

If pre-registration is missing, the result is **degraded, best-effort DR**: DR node pools fall back to on-demand capacity with no reservation SLA. Per the architecture's principles, a missing reservation is a **best-effort risk, never a deployment block**. The CPO must still create the DR node pool without the CRG and raise a high-severity alert. It must not fail the deployment.

### 1.4 Correction to architecture v0.3 §8.1 (finding from this design)

Architecture §8.1 currently says the AKS identity needs only "`Reader` on the CRG resource (implicit association rights…)". **Per Microsoft Learn, that is not sufficient for AKS:**

| Principal | Required permission (shared / cross-subscription CRG) | Source |
|-----------|-------------------------------------------------------|--------|
| AKS cluster **user-assigned** managed identity (UAMI) | `Contributor` on the **resource group containing the CRG**. A system-assigned identity is **not supported**. | MS Learn — AKS *Use capacity reservation groups* |
| **Caller** of the AKS API (the CPO service principal / workload identity) | `Microsoft.Compute/capacityReservationGroups/write` on the CRG. The granular `…/deploy/action` is **not sufficient for AKS**. A missing permission fails with `LinkedAuthorizationFailed`. | MS Learn — AKS *Use capacity reservation groups* |
| Consumer subscription grant to the provider-side ODCR owner | `Microsoft.Compute/capacityReservationGroups/share/action`, granted **in the consumer subscription** | MS Learn — *Share a capacity reservation group* |

**Recommendation:** amend §8.1 to match this table. This design implements it with least-privilege custom roles (§6.3).

---

## 2. Azure Platform Constraints (authoritative)

Sources:

- [S1] Microsoft Learn — *Share a Capacity Reservation Group (Preview)*: `https://learn.microsoft.com/en-us/azure/virtual-machines/capacity-reservation-group-share`
- [S2] Microsoft Learn — *Use capacity reservation groups with AKS*: `https://learn.microsoft.com/en-us/azure/aks/use-capacity-reservation-groups`
- [S3] Azure Resource Manager — *Subscriptions – List Locations* (`availabilityZoneMappings`). Confirm the API version during implementation.

| # | Constraint | Design impact | Src |
|---|-----------|---------------|-----|
| C1 | CRG Sharing is **Preview** | Feature-flagged. Preview-to-GA API changes are tracked under GAP-01 | S1 |
| C2 | Max **100 consumer subscriptions** per CRG. Explicit list only: no wildcard, management-group or tenant scope | Consumer-count validation (VR-07). Overflow `-02` CRG at the configurable threshold (default 90) | S1 |
| C3 | Sharing is **per CRG**: every reservation in the group is exposed to every consumer | Domain-scoped CRGs (one per domain) stop cross-domain exposure. Never share a domain CRG with another domain's subscription (VR-03) | S1 |
| C4 | Sharing setup has 3 steps: share/action grant in the consumer sub → add the consumer to `sharingProfile` in the provider sub → deploy permissions for the consumer VM owner | Workflow steps W3–W5 | S1 |
| C5 | `sharingProfile.subscriptionIds` PUT **replaces the whole list**. Removal means a PUT without the ID. An empty list unshares everything | Read-modify-write under a per-CRG lock plus `If-Match` ETag (§7.4). An empty-list PUT is forbidden by guardrail | S1 |
| C6 | Unsharing while VMs are associated: the VMs keep the reservation until deallocate/reallocate, then fail to associate | Never deregister a subscription with active associations (RB-01) | S1 |
| C7 | The consumer subscription needs **its own compute quota** to deploy into a shared CRG | Quota headroom check through QCE (VR-09). If headroom is short, a QCE quota request is raised | S1 |
| C8 | Logical→physical zone mapping **differs per subscription**. Consumers see the provider's logical zones | Record the zone mapping per consumer (W6). The CPO remaps zones when it builds DR node pools | S1, S3 |
| C9 | List-by-subscription can return wrong results when the consumer has no local CRG in that region (Preview issue) | Verify through Azure Resource Graph (ARG), never through consumer list APIs (W7) | S1 |
| C10 | VMSS reprovisioning with a shared CRG is **not supported during a zone outage** (Preview) | Documented DR risk (R-03). Zone-outage scenarios fall back to best-effort | S1 |
| C11 | AKS needs a UAMI with `Contributor` on the CRG's RG. Role propagation takes **up to 60 min** | The main reason pre-registration exists. Propagation wait state (§5) | S2 |
| C12 | The AKS API caller needs `capacityReservationGroups/write` on a shared CRG | CPO identity custom role (§6.3) | S2 |
| C13 | **Node auto-provisioning (NAP) does not support shared/cross-subscription CRGs** | DR node pools must be standard AKS node pools (VR-10) | S2 |
| C14 | A CRG must contain ≥1 reservation. An empty group gives a warning and no association | VR-06 | S2 |
| C15 | Associating an **existing** node pool with a CRG is Preview. Zonal pools get a rolling cordon/drain/reboot. Regional user pools must scale to 0 first. System pools need a new pool | DR standby pools are created **with** `--crg-id` at creation time. In-place association is not relied on during DR | S2 |
| C16 | Deleting a node pool or cluster implicitly dissociates it from the CRG | Used in failback. No explicit dissociation call is needed | S2 |
| C17 | Association does not guarantee capacity beyond the reserved quantity. Overflow VMs are on-demand with no SLA. maxSurge needs headroom | Expected behaviour. QCE sizes for surge (architecture §9.2 `bluegreen_surge_pct`) | S2 |
| C18 | Sharing costs nothing extra. Unused reservation is billed to the provider; VM usage is billed to the consumer | No chargeback change | S1 |

---

## 3. Definitions

**Pre-registration** of a `(prodSubscription, drfloorCRG)` pair is complete only when **all** of the elements below are true and verified:

| ID | Element | Scope | Verified by |
|----|---------|-------|-------------|
| PR-a | Prod subscription ID present in the CRG's `properties.sharingProfile.subscriptionIds` | Provider sub (Platform Capacity) | ARG query (§7.7) |
| PR-b | `share/action` granted in the Prod sub to the CRG-owner principal | Consumer sub | Role assignment GET |
| PR-c | Deploy permissions (`capacityReservationGroups/read`, `/deploy/action`, `capacityReservations/read`, `/deploy/action`) for the DR cluster deployment identity on the CRG | Provider sub, CRG scope | Role assignment GET |
| PR-d | The CPO caller identity holds `capacityReservationGroups/write` on the CRG | Provider sub, CRG scope | Role assignment GET (granted once per CRG, shared by all consumers) |
| PR-e | Every DR-standby cluster UAMI in the Prod sub for that failover region holds `Contributor`, or the custom role `CRG-AKS-Associate`, on `rg-capacity-{geo}-{region}` | Provider sub, RG scope | Role assignment GET + propagation wait |
| PR-f | Zone mapping of the Prod sub in the failover region recorded and aligned with the provider's logical zones | Registration record | Subscriptions – List Locations |
| PR-g | Prod sub quota headroom in the failover region ≥ the domain's DR capacity need for the reserved SKUs | QCE | QCE `quotaHeadroom` API |
| PR-h | Registration record status `ACTIVE_STANDBY` with the current `policy_version` | CPO registration store | Reconciler |

**Notes:**

- If a Prod sub has no DR-standby cluster in the failover region yet, PR-e does not apply. The registration is `ACTIVE_STANDBY` with `uamiCoverage = n/a`. When the standby cluster is created, PR-e is applied before that cluster is marked ready (trigger T4).
- PR-g failing does not prevent sharing. It puts the registration in `ACTIVE_STANDBY_DEGRADED` and opens a QCE quota request.

**Other terms:** *Provider sub* = Platform Capacity subscription hosting `rg-capacity-{geo}-{region}`. *Consumer* = any subscription in a CRG's `sharingProfile`. *Failover pin* = the DR region assigned to a Prod home region by the placement matrix (architecture §6.4). *Registration* = one `CRGPreRegistration` custom resource per `(prodSubId, drfloorCrgId)` (§6.1). *CPO registration store* = the Kubernetes API server (etcd) of the CPO management cluster, holding the `CRGPreRegistration` CRs.

### 3.1 CRG Type Name for the Shared Capacity Pool

The shared capacity pool CRG (the subject of this document) has two approved `{crg-type}` token options. Either may be used; the choice is a deployment-time configuration. All tooling, tags, ARG queries and policy rules must accept both.

| Option | `{crg-type}` token | Full example | Rationale |
|--------|--------------------|-------------|-----------|
| **Option A** (original) | `drfloor` | `crg-us-cus-drfloor-wms` | Explicit DR intent; makes the DR role of the pool self-evident in resource listings |
| **Option B** (preferred) | `shared` | `crg-us-cus-shared-wms` | Neutral — reflects that the CRG is a shared capacity pool occupied by CVAL in steady state and by Prod during DR, with no implied ownership by either consumer |

> **Recommendation:** Adopt `shared` for new deployments. `drfloor` remains valid and all references in this document apply equally to both. The tag `crg-type` on the ARM resource carries the actual token; CPO logic filters by this tag, not by the name string.

> **Consistency note:** The architecture document (§5.3 Naming Convention) is the authoritative source for `{crg-type}` values. Architecture v0.3 currently lists `prod`, `drfloor` and `nonprod` only; adding `shared` there is a required update (§14, item 6). The configured token is set by `preRegistration.sharedPoolCrgType` (§10). If a single token is standardised in a future architecture revision, this document will be updated accordingly.

> **Convention in this document:** "drfloor CRG" and `drfloorCrgId` refer to the shared capacity pool CRG whichever token is configured. Field names stay unchanged so that records remain stable if the token changes. In the v0.3 CRD schema (§6.1) the spec field is named `sharedPoolCrgId`; it holds the same value as `drfloorCrgId` in v0.2 and in the prose of this document.

---

## 4. Triggers

Every trigger is converted into a **desired-state change** in the registration store. Triggers never call Azure directly; the reconciler (§7) executes the change. This keeps one code path for event-driven and periodic work.

**Kubernetes manifestation (v0.3).** Each trigger now manifests as a `CRGPreRegistration` CR **create, update or delete** in the `acrme-system` namespace. The CR is written by one of two producers:

- **Directly by the subscription vending pipeline** (or GitOps from the deployment-group repo) for T1, T6 and T7, using the Kubernetes API (primary) or the REST API (§6.2, secondary) if the pipeline cannot reach the API server.
- **By the CPO trigger controller** (`crgpreregistration-trigger-controller`, also in the `cpo` deployment), which watches Prod subscription events, the placement matrix and the CRG catalogue (T2, T3, T4, T5, T9) and creates, patches or deletes CRs accordingly.

The `crgpreregistration-controller` then reconciles the CR (§7). Desired-state actions in the table below map to CR operations as follows: *create the registration* = CR create; *re-evaluate / back to `PENDING`* = `spec` patch (bumps `metadata.generation`) or annotation `capacity.acrme.io/reconcile-requested`; *`DEREGISTER_REQUESTED`* = `spec.desiredState: Deregistered` followed by CR deletion, which is held by the finalizer `capacity.acrme.io/prereg-cleanup` until §8.3 completes. T8 (periodic) uses the controller's resync period; T10 (break-glass) adds the reconcile-requested annotation via `kubectl annotate` or `cpoctl`.

| ID | Trigger | Source event | Desired-state action | Priority |
|----|---------|-------------|----------------------|----------|
| T1 | **Prod subscription onboarded** for a domain in a home region | Subscription vending pipeline emits `SubscriptionCreated` (env=prod), or the CPO sees a new Prod sub in the Git deployment-group repo | Create a registration for the domain's `drfloor` CRG in the failover-pin region. Must reach `ACTIVE_STANDBY` before the sub's first Prod cluster is marked ready (gate G1) | P1 |
| T2 | **Failover pin assigned or changed** (placement matrix edit) | Git PR merged on `placement-matrix.yaml` | New pin: create the registration. Old pin: mark it `DEREGISTER_REQUESTED`, but only after the new registration is `ACTIVE_STANDBY` (make-before-break) | P1 |
| T3 | **New `drfloor` CRG created** (new region or domain) or **overflow CRG `-02`** created | CPO catalogue change | Create registrations for every Prod sub whose failover pin and domain match. For `-02`, see §7.9 | P1 |
| T4 | **DR-standby cluster created / UAMI rotated** in a Prod sub | CPO cluster reconcile (`resource-role=dr-standby`) | Apply PR-e for the new UAMI, wait for propagation, re-verify. The cluster is not marked ready until PR-e is verified | P1 |
| T5 | **Domain re-attribution** (GAP-13, e.g., `platform` → `wms`) | Catalogue change on the subscription's `domain-group` | Register on the new domain's CRG first. After that registration is `ACTIVE_STANDBY` and the old CRG has no active associations from the sub, deregister from the old CRG | P2 |
| T6 | **Subscription rollover / replacement** (`-01` → `-02`) | Vending pipeline `SubscriptionSuperseded` | Same as T1 for the new sub. The old sub follows T7 once it is empty | P2 |
| T7 | **Prod subscription offboarded / decommissioned** | `SubscriptionDecommissionRequested` | `DEREGISTER_REQUESTED`, subject to RB-01 | P3 |
| T8 | **Periodic reconciliation** | Timer, every `reconcileIntervalMinutes` (default 60) | Full desired-vs-actual diff, drift remediation (§7.8) | P2 |
| T9 | **Policy version change** (custom role definition, tag model, config) | Git merge on `preRegistration` config | Re-evaluate all registrations. Records with a stale `policy_version` go back to `PENDING` | P3 |
| T10 | **Manual / break-glass** | `cpoctl prereg sync --sub X --crg Y` (audited, needs approval) | Force a single-pair reconcile | P1 |

**Gate G1 (onboarding gate):** A Prod cluster in a new Prod sub may go `Ready` in the CPO once its drfloor registration is `ACTIVE_STANDBY` or `ACTIVE_STANDBY_DEGRADED`. If the registration is `BLOCKED` or `FAILED` after `onboardingGateTimeoutMinutes` (default 120), G1 **does not block** the Prod cluster, in line with the principle that a missing reservation is a risk, not a block. Instead the CPO:

- marks the cluster `Ready (DR-unprotected)`,
- raises Sev-2 alert `PREREG_MISSING`, and
- records a risk acceptance entry against the domain.

---

## 5. Registration State Machine

One state machine runs per `(prodSubId, drfloorCrgId)`, i.e., per `CRGPreRegistration` CR.

**Where the state lives (v0.3).** The registration phase is stored in `status.phase` on the `CRGPreRegistration` CR. Only the `crgpreregistration-controller` writes it; it drives every transition below by updating the CR's **status subresource** (`/status`), together with the matching `status.conditions` (§6.1) and `status.lastTransitionTime`. Users and the REST API can change `spec` only; RBAC denies them `update`/`patch` on `crgpreregistrations/status`.

```
                 ┌──────────────────────────────────────────────────────────┐
                 │                                                          │
   (T1/T2/T3/T5/T6)                                                         │
        │                                                                   │
        ▼                                                                   │
   ┌─────────┐ VR pass ┌──────────────┐ ok ┌────────┐ ok ┌──────────────────┐│
   │ PENDING ├────────►│ RBAC_GRANTED ├───►│ SHARED ├───►│ PROPAGATION_WAIT ││
   └──┬───┬──┘         └──────┬───────┘    └───┬────┘    └────────┬─────────┘│
      │   │ VR hard fail      │ err            │ err              │ timer    │
      │   ▼                   ▼                ▼                  ▼          │
      │ ┌─────────┐       ┌────────────────────────┐        ┌──────────┐     │
      │ │ BLOCKED │       │ RETRY_BACKOFF (n<max)  │        │ VERIFYING│     │
      │ └────┬────┘       └──────────┬─────────────┘        └────┬─────┘     │
      │      │ cause cleared         │ n ≥ maxRetries      all PR│ pass      │
      │      └──►PENDING             ▼                           ▼           │
      │                        ┌──────────┐ compensate  ┌─────────────────┐  │
      │                        │  FAILED  ├────────────►│ (rollback §8.2) │  │
      │                        └──────────┘             └─────────────────┘  │
      │                                                                      │
      │                 ┌────────────────┐ PR-g fail ┌───────────────────────┴──┐
      │                 │ ACTIVE_STANDBY │◄─────────►│ ACTIVE_STANDBY_DEGRADED  │
      │                 └──┬──────────┬──┘ PR-g ok   └──────────────────────────┘
      │      DR_EVENT_ACTIVE│          │ drift detected
      │                    ▼          └──────────► PENDING (re-converge)
      │               ┌────────┐ failback complete
      │               │ IN_USE ├──────────────────► ACTIVE_STANDBY
      │               └────────┘
      ▼
 DEREGISTER_REQUESTED ──► DEREGISTERING ──► DEREGISTERED (terminal; record kept for audit)
        ▲  (T2 old pin, T5, T7)    │ active associations found (RB-01)
        │                          ▼
        └──────────────────── DEREGISTER_HELD
```

### 5.1 State definitions and transition rules

| State | Meaning | Entry condition | Exit transitions |
|------------------------------|--------------------|----------------------|--------------------------------|
| `PENDING` | Desired, not yet applied | Trigger creates the record, drift is detected, or `policy_version` is stale | All VRs pass → `RBAC_GRANTED` (after W3–W5). Hard VR fail → `BLOCKED`. Soft VR fail → continue with a warning |
| `BLOCKED` | Cannot proceed; needs a configuration or capacity change | Hard VR failure (e.g., VR-07 consumer limit, VR-03 domain mismatch, VR-06 empty CRG) | Cause cleared (re-evaluated every reconcile) → `PENDING` |
| `RBAC_GRANTED` | PR-b, PR-c, PR-d, PR-e role assignments created or confirmed | W3–W5 succeeded | W6 sharingProfile update ok → `SHARED`. Error → `RETRY_BACKOFF` |
| `SHARED` | PR-a applied (sub in `sharingProfile`) | W6 PUT returned 200 and the read-back contains the ID | Zone map recorded (W7) → `PROPAGATION_WAIT` |
| `PROPAGATION_WAIT` | Waiting for RBAC propagation | Entered with timestamp `propagationStart` | `now − propagationStart ≥ propagationWaitMinutes` (default 60) → `VERIFYING`. If no new UAMI assignment was created in this pass, the wait is skipped (`0`) |
| `VERIFYING` | Running the verification suite W8 | Timer elapsed | All PR-a…PR-f pass. Then PR-g pass → `ACTIVE_STANDBY`, PR-g fail → `ACTIVE_STANDBY_DEGRADED`. Any PR-a…PR-f fail → `RETRY_BACKOFF` |
| `RETRY_BACKOFF` | Transient failure | Azure 409/429/5xx, ETag mismatch, verify fail | Bounded exponential backoff with full jitter, `random.uniform(0, min(maxBackoffSeconds, baseBackoffSeconds·2^n))` (normative formula in §7.5) → re-enter the failed step. `n ≥ maxRetries` → `FAILED` |
| `FAILED` | Retries exhausted | — | Compensation (§8.2) runs. Record stays `FAILED` and raises Sev-2 `PREREG_FAILED`. T8/T10 can reset it to `PENDING` |
| `ACTIVE_STANDBY` | Fully pre-registered; DR-ready | Verification passed | `DR_EVENT_ACTIVE` for the source region → `IN_USE`. Drift → `PENDING`. Deregister trigger → `DEREGISTER_REQUESTED` |
| `ACTIVE_STANDBY_DEGRADED` | Shared and RBAC complete, but consumer quota headroom (PR-g) is short | — | PR-g passes on a later reconcile → `ACTIVE_STANDBY` |
| `IN_USE` | DR event active; Prod DR node pools associated | ACRME engine `DR_EVENT_ACTIVE` with `source-region` = registration's home region | ACRME `STEADY_STATE` after failback, and DR pools deleted or dissociated → `ACTIVE_STANDBY` |
| `DEREGISTER_REQUESTED` | Removal desired | T2 (old pin), T5 (old domain), T7 | Precondition RB-01 checks → `DEREGISTERING` or `DEREGISTER_HELD` |
| `DEREGISTER_HELD` | Active associations from this sub exist on the CRG | RB-01 failed | Re-checked each reconcile. Once there are no associations → `DEREGISTERING` |
| `DEREGISTERING` | Reverse steps executing (§8.3) | — | Success → `DEREGISTERED`. Error → retry with backoff, then `FAILED` |
| `DEREGISTERED` | Terminal | — | Kept for at least `auditRetentionDays` |

**Invariants:**

- **INV-1:** No state transition deletes a sharingProfile entry except `DEREGISTERING`.
- **INV-2:** `IN_USE` cannot be entered or left by the CPO alone; it mirrors the ACRME engine state.
- **INV-3:** During `INCIDENT_HOLD` (ACRME), the reconciler is **write-frozen** for the affected regions. It verifies only, never mutates, unless break-glass T10 is used.
- **INV-4:** At most one in-flight mutation per CRG (per-CRG lock, §7.4).

---

## 6. Desired-State Model, Interfaces and Identities

### 6.1 CRD Schema (Primary Interface)

The registration record is a Kubernetes custom resource. This is the **primary** interface to the pre-registration service, and the Kubernetes API server of the CPO management cluster is the **source of truth** for desired and observed state (replacing the v0.2 "Git-reconciled store / Cosmos DB or CRD" option).

| Property | Value |
|----------|-------|
| API group / version | `capacity.acrme.io` / `v1alpha1` |
| Kind / plural / short name | `CRGPreRegistration` / `crgpreregistrations` / `crgprereg` |
| Scope | **Namespaced**, in `acrme-system` only |
| Reconciler | `crgpreregistration-controller` in the `cpo` deployment (Python, kopf 1.45.x) |
| Manifest | `deploy/crds/crgpreregistrations.capacity.acrme.io.yaml` (requires Kubernetes ≥ 1.29 for CEL `x-kubernetes-validations`) |
| Subresources | `status` (written by the controller only) |
| Finalizer | `capacity.acrme.io/prereg-cleanup` — holds deletion until the §8.3 deregistration sequence completes |
| Admission | `ValidatingAdmissionWebhook` `crgpreregistration.capacity.acrme.io` on CREATE and UPDATE (§8.1) |
| Object name | Deterministic: `{prodSubAlias}--{crgName}` (e.g., `prereg-wms-prod-eus2-01--crg-us-cus-drfloor-wms`) |

**Scope choice — namespaced in `acrme-system`.** The CR is namespace-scoped rather than cluster-scoped so that write access can be granted with a namespaced `Role` (vending pipeline service account, trigger controller, REST API backend, break-glass group) without any cluster-wide privilege, and so that a future split per geo or per tenant (e.g., `acrme-system-eu`) needs no API change. All CRs live in `acrme-system`; the webhook rejects CRs created in any other namespace.

**CRD skeleton (normative fields; OpenAPI abbreviated):**

```yaml
apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: crgpreregistrations.capacity.acrme.io
spec:
  group: capacity.acrme.io
  scope: Namespaced
  names:
    kind: CRGPreRegistration
    listKind: CRGPreRegistrationList
    plural: crgpreregistrations
    singular: crgpreregistration
    shortNames: [ crgprereg ]
    categories: [ acrme ]
  versions:
    - name: v1alpha1
      served: true
      storage: true
      subresources:
        status: {}
      additionalPrinterColumns:
        - { name: Domain,   type: string, jsonPath: .spec.domainGroup }
        - { name: Home,     type: string, jsonPath: .spec.homeRegion }
        - { name: Failover, type: string, jsonPath: .spec.failoverRegion }
        - { name: Phase,    type: string, jsonPath: .status.phase }
        - { name: Ready,    type: string, jsonPath: '.status.conditions[?(@.type=="Ready")].status' }
        - { name: Age,      type: date,   jsonPath: .metadata.creationTimestamp }
      schema:
        openAPIV3Schema:
          type: object
          properties:
            spec:                                   # desired state (vending pipeline / trigger controller / REST API)
              type: object
              required: [ prodSubscriptionId, sharedPoolCrgId, domainGroup, homeRegion, failoverRegion ]
              properties:
                prodSubscriptionId:   { type: string, format: uuid }
                prodSubscriptionAlias: { type: string }                  # e.g. sub-plat-compute-wms-prod-eus2-01
                sharedPoolCrgId:      { type: string }                   # full ARM ID; crg-type tag drfloor | shared (§3.1). = drfloorCrgId in v0.2
                crgOrdinal:           { type: integer, minimum: 1, default: 1 }   # 1 = base, 2 = -02 overflow (§7.9)
                domainGroup:          { type: string }                   # one of the 19 domain groups
                homeRegion:           { type: string }
                failoverRegion:       { type: string }                   # from placement matrix failover pin; != homeRegion (VR-04)
                zoneMapping:                                             # optional pre-seeded / expected mapping; observed map in status.zoneMap
                  type: object
                  properties:
                    mode: { type: string, enum: [ Auto, Expected ], default: Auto }
                    providerToConsumer: { type: object, additionalProperties: { type: string } }
                consumerRoles:                                           # identities to grant on the CRG / capacity RG (PR-c, PR-d, PR-e)
                  type: array
                  items:
                    type: object
                    required: [ role, principalId ]
                    properties:
                      role:        { type: string, enum: [ ClusterUami, DeploymentIdentity, AksCaller ] }
                      principalId: { type: string, minLength: 1 }        # v0.4: empty principalId rejected at admission (OQ-04)
                      clusterId:   { type: string }                     # for ClusterUami: DR-standby cluster (tag resource-role=dr-standby)
                      roleDefinition: { type: string }                  # Contributor | CRG-AKS-Associate | CRG-Consumer-Deploy | CRG-AKS-Caller
                desiredState: { type: string, enum: [ Registered, Deregistered ], default: Registered }
            status:                                 # observed state (crgpreregistration-controller only)
              type: object
              properties:
                phase:
                  type: string
                  enum: [ PENDING, BLOCKED, RBAC_GRANTED, SHARED, PROPAGATION_WAIT, VERIFYING, RETRY_BACKOFF,
                          FAILED, ACTIVE_STANDBY, ACTIVE_STANDBY_DEGRADED, IN_USE, DEREGISTER_REQUESTED,
                          DEREGISTER_HELD, DEREGISTERING, DEREGISTERED ]
                conditions:                                              # standard metav1.Condition list
                  type: array
                  items:
                    type: object
                    required: [ type, status ]
                    properties:
                      type:   { type: string, enum: [ Ready, RbacGranted, SharingProfileActive, Verified,
                                                      DataResidencyApprovalRequired, SharedIdentityWarning ] }
                      status: { type: string, enum: [ "True", "False", "Unknown" ] }
                      reason: { type: string }
                      message: { type: string }
                      lastTransitionTime: { type: string, format: date-time }
                      observedGeneration: { type: integer }
                lastTransitionTime:  { type: string, format: date-time }  # last status.phase change
                observedGeneration:  { type: integer }                    # = metadata.generation once reconciled (§7)
                observedCrgRevision: { type: string }                     # CRG ETag (or ARM changedTime if no ETag, OQ-01) at last verify
                policyVersion:       { type: string }
                elements:            { type: object, additionalProperties: { type: boolean } }  # PRa…PRg
                uamiCoverage:        { type: string }                     # "1/1" | "n/a"
                zoneMap:
                  type: object
                  properties:
                    providerToConsumer: { type: object, additionalProperties: { type: string } }
                    capturedAt: { type: string, format: date-time }
                quota:               { type: object, x-kubernetes-preserve-unknown-fields: true }
                retries:             { type: integer }
                propagationStart:    { type: string, format: date-time }
                lastVerifiedTime:    { type: string, format: date-time }
                correlationId:       { type: string }
```

**Condition semantics:**

| Condition | `True` when | Typical phases |
|-----------|-------------|----------------|
| `RbacGranted` | PR-b, PR-c, PR-d and PR-e role assignments exist at the exact scopes | `RBAC_GRANTED` onwards |
| `SharingProfileActive` | PR-a: the Prod sub ID is in the CRG `sharingProfile` (read-back / ARG confirmed) | `SHARED` onwards |
| `Verified` | W8 verification of PR-a…PR-f passed after the propagation wait | `ACTIVE_STANDBY`, `ACTIVE_STANDBY_DEGRADED`, `IN_USE` |
| `Ready` | `Verified=True` and phase ∈ {`ACTIVE_STANDBY`, `ACTIVE_STANDBY_DEGRADED`, `IN_USE`}. `reason: Degraded` when PR-g fails | Gate G1 reads this condition |
| `DataResidencyApprovalRequired` | Informational (OQ-06). The failover CRG is outside the home region's data-residency boundary (e.g. ME → `switzerlandnorth`). A per-domain approval must be on record. **Never blocks** registration or changes `status.phase` | Any phase from `RBAC_GRANTED` |
| `SharedIdentityWarning` | Informational (OQ-04). The `DeploymentIdentity` principal is also used by another domain group. Valid configuration; **never blocks** or changes `status.phase` | Any phase |

**Example CR (spec as submitted; status as written by the controller):**

```yaml
apiVersion: capacity.acrme.io/v1alpha1
kind: CRGPreRegistration
metadata:
  name: prereg-wms-prod-eus2-01--crg-us-cus-drfloor-wms      # deterministic: {prodSubAlias}--{crgName}
  namespace: acrme-system
  labels: { domain-group: wms, home-region: eastus2, failover-region: centralus }
  finalizers: [ capacity.acrme.io/prereg-cleanup ]
spec:
  prodSubscriptionId: "00000000-0000-0000-0000-000000000000"
  prodSubscriptionAlias: sub-plat-compute-wms-prod-eus2-01
  sharedPoolCrgId: /subscriptions/{platCapSub}/resourceGroups/rg-capacity-us-centralus/providers/Microsoft.Compute/capacityReservationGroups/crg-us-cus-drfloor-wms
  crgOrdinal: 1
  domainGroup: wms
  homeRegion: eastus2
  failoverRegion: centralus                 # from placement matrix (failover pin)
  zoneMapping: { mode: Auto }
  consumerRoles:                            # DR-standby clusters discovered by tag: resource-role=dr-standby, source-region=homeRegion
    - role: ClusterUami
      clusterId: /subscriptions/{prodSub}/resourceGroups/.../managedClusters/aks-wms-dr-0
      principalId: "…"
      roleDefinition: Contributor
    - role: DeploymentIdentity
      principalId: "…"
      roleDefinition: CRG-Consumer-Deploy
    - role: AksCaller
      principalId: "{id-cpo-aks objectId}"
      roleDefinition: CRG-AKS-Caller
  desiredState: Registered
status:
  phase: ACTIVE_STANDBY
  observedGeneration: 3
  observedCrgRevision: "W/\"…\""            # replaces v0.2 crgEtagAtLastWrite
  policyVersion: "prereg-2026.12.1"
  elements: { PRa: true, PRb: true, PRc: true, PRd: true, PRe: true, PRf: true, PRg: true }
  uamiCoverage: "1/1"
  zoneMap:                                  # provider logical zone -> consumer logical zone (same physical)
    providerToConsumer: { "1": "2", "2": "1", "3": "3" }
    capturedAt: "2026-12-09T10:00:00Z"
  quota: { sku: Standard_D16ds_v5, family: standardDDSv5Family, requiredVcpu: 640, headroomVcpu: 800 }
  retries: 0
  lastTransitionTime: "…"
  lastVerifiedTime: "…"
  correlationId: "…"
  conditions:
    - { type: RbacGranted,          status: "True", reason: AssignmentsPresent }
    - { type: SharingProfileActive, status: "True", reason: InSharingProfile }
    - { type: Verified,             status: "True", reason: AllChecksPassed }
    - { type: Ready,                status: "True", reason: Verified }
```

**Creating a CR with `kubectl` (primary path):**

```bash
kubectl apply -n acrme-system -f prereg-wms-prod-eus2-01--crg-us-cus-drfloor-wms.yaml
kubectl get crgprereg prereg-wms-prod-eus2-01--crg-us-cus-drfloor-wms -n acrme-system -w   # watch status.phase
kubectl wait crgprereg/prereg-wms-prod-eus2-01--crg-us-cus-drfloor-wms -n acrme-system \
  --for=condition=Ready --timeout=150m
```

**Who may write what (Kubernetes RBAC):**

| Principal | `crgpreregistrations` | `crgpreregistrations/status` |
|-----------|----------------------|------------------------------|
| Vending pipeline SA, trigger controller SA, REST API backend SA | create, get, list, watch, patch (spec), delete | none |
| `crgpreregistration-controller` SA | get, list, watch, patch (finalizers / annotations) | update, patch |
| Platform Eng operators | get, list, watch | none |
| Break-glass group (PIM, audited) | all | none |

### 6.2 REST API (Secondary Interface)

The REST API is retained as the **secondary** interface for callers that cannot reach the Kubernetes API server directly: CI/CD runners outside the management network, the portal, and admin / break-glass tooling (`cpoctl`). It is a thin wrapper served by the `cpo` deployment (`cpo-prereg-api`), authenticated with Entra ID tokens and mapped to the same authorisation as the Kubernetes RBAC above.

| Method / path | Behaviour | Kubernetes operation |
|---------------|-----------|----------------------|
| `POST /api/v1/prereg` | Body = the CR `spec` fields (§6.1). Computes the deterministic name, creates the CR in `acrme-system`. Returns `201` with `{id, name, phase}`, `200` if an identical CR exists (idempotent), `409` if a CR with the same name and a different spec exists. Webhook rejections are returned as `422` with the VR ID | `create` (server-side apply, field manager `cpo-prereg-api`) |
| `GET /api/v1/prereg/{id}` | Returns `spec` and `status` (phase, conditions, `lastTransitionTime`, `observedCrgRevision`) of the CR. `{id}` = CR name | `get` |
| `DELETE /api/v1/prereg/{id}` | Requests deregistration. Returns `202`; the finalizer holds the CR until §8.3 completes (RB-01 may hold it in `DEREGISTER_HELD`). Poll with `GET` | `delete` |

> **Note:** The REST endpoints are thin wrappers that create, read or delete `CRGPreRegistration` CRs; they hold no state of their own and never call Azure. The Kubernetes API server is the source of truth, and all validation (webhook, §8.1), reconciliation (§7) and audit (§9) apply identically regardless of which interface created the CR. New features are delivered on the CRD first; the REST API may lag and is not required to expose every field.

> **Rule 1 justification (v0.4).** The project manages platform resources CRD-first. The REST API exists only because some callers (CI/CD runners outside the management network, the portal, break-glass tooling) have **no network path or Kubernetes credentials for the management cluster's API server**, and exposing the API server to them would widen its attack surface. That is the technical reason a CRD alone cannot serve them. The REST layer therefore adds no behaviour: every request is translated into the same CR operation shown in the table above.

### 6.3 Identities and least-privilege roles

**Azure access scope (v0.4, Rule 2).** Two kinds of Azure access must not be confused:

| Who | How Azure is called | Why |
|-----|---------------------|-----|
| Deployed runtime components (`crgpreregistration-controller`, admission webhook, trigger controller) | Azure SDK for Python (`azure-identity` `WorkloadIdentityCredential`, `azure-mgmt-compute`, `azure-mgmt-authorization`, `azure-mgmt-resource`) using AKS Workload Identity. The credential reads `AZURE_TENANT_ID`, `AZURE_CLIENT_ID` and `AZURE_FEDERATED_TOKEN_FILE`, which the Workload Identity webhook injects into the pod. No secrets are stored anywhere. | An MCP server is a tooling interface, not a production runtime dependency |
| Engineers and AI agents doing live checks, investigation or one-off changes | Azure MCP server only | Gives one audited, consistent path for interactive control-plane and data-plane work |

The controller's ServiceAccount (`deploy/rbac/namespace-and-serviceaccounts.yaml`) carries the `azure.workload.identity/client-id` annotation for `id-cpo-prereg`. The client ID is an identifier, not a secret.

| Identity | Type | Role | Scope | Created by |
|----------|------|------|-------|-----------|
| `id-cpo-prereg` | Workload identity (federated) for the CPO reconciler | `CRG-PreReg-Operator` (custom) | Each `rg-capacity-{geo}-{region}` (provider) | Platform IAM, once per region |
| `id-cpo-prereg` | same | `CRG-Consumer-Grantor` (custom, see below) | Each Prod Compute sub | Vending pipeline at sub creation |
| `id-cpo-aks` | CPO identity that calls the AKS API for node pools | `CRG-AKS-Caller` (custom): `capacityReservationGroups/read`, `/write`, `/deploy/action`, `capacityReservations/read`, `/deploy/action` | Each drfloor CRG (PR-d) | Reconciler, once per CRG |
| Cluster UAMI (`uami-aks-{domain}-{cluster}`) | User-assigned MI per DR-standby cluster | `Contributor` (Microsoft-documented minimum), or custom `CRG-AKS-Associate` once validated (OQ-02) | `rg-capacity-{geo}-{failoverRegion}` (PR-e) | Reconciler |
| CRG owner principal (provider side) | `id-cpo-prereg` | Receives `share/action` in the consumer sub (PR-b) | Prod sub | Reconciler |

**Custom role definitions (normative):**

```json
{
  "Name": "CRG-PreReg-Operator",
  "Description": "Manage sharingProfile on shared capacity pool CRGs (crg-type drfloor or shared) and grant CRG roles in capacity RGs.",
  "Actions": [
    "Microsoft.Compute/capacityReservationGroups/read",
    "Microsoft.Compute/capacityReservationGroups/write",
    "Microsoft.Compute/capacityReservationGroups/capacityReservations/read",
    "Microsoft.Authorization/roleAssignments/read",
    "Microsoft.Authorization/roleAssignments/write",
    "Microsoft.Authorization/roleAssignments/delete",
    "Microsoft.Resources/subscriptions/resourceGroups/read"
  ],
  "Condition": "Role assignment write/delete constrained (ABAC) to roleDefinitionId IN {Contributor or CRG-AKS-Associate, CRG-AKS-Caller, CRG-Consumer-Deploy}",
  "AssignableScopes": [ "/subscriptions/{platCapSub}/resourceGroups/rg-capacity-*" ]
}
```

```json
{
  "Name": "CRG-Consumer-Grantor",
  "Description": "Grant the CRG owner share/action in a consumer (Prod) subscription.",
  "Actions": [
    "Microsoft.Authorization/roleAssignments/read",
    "Microsoft.Authorization/roleAssignments/write",
    "Microsoft.Authorization/roleAssignments/delete",
    "Microsoft.Resources/subscriptions/locations/read",
    "Microsoft.Compute/locations/usages/read"
  ],
  "Condition": "Role assignment write/delete constrained (ABAC) to roleDefinitionId == CRG-Share-Grant",
  "AssignableScopes": [ "/subscriptions/{prodSub}" ]
}
```

```json
{ "Name": "CRG-Share-Grant",
  "Actions": [ "Microsoft.Compute/capacityReservationGroups/share/action" ],
  "AssignableScopes": [ "/subscriptions/{prodSub}" ] }
```

```json
{ "Name": "CRG-Consumer-Deploy",
  "Actions": [
    "Microsoft.Compute/capacityReservationGroups/read",
    "Microsoft.Compute/capacityReservationGroups/deploy/action",
    "Microsoft.Compute/capacityReservationGroups/capacityReservations/read",
    "Microsoft.Compute/capacityReservationGroups/capacityReservations/deploy/action" ],
  "AssignableScopes": [ "/subscriptions/{platCapSub}/resourceGroups/rg-capacity-*" ] }
```

> **Note:** ABAC conditions on role-assignment writes ("constrain roles") limit the blast radius of a compromised reconciler identity. If the tenant has not enabled ABAC-constrained delegation, a PIM-eligible assignment with automated activation is the fallback (OQ-03).

---

## 7. Registration Workflow — Controller Reconcile Loop

### 7.0 Reconcile model (v0.3)

The registration workflow is implemented as the reconcile function of the `crgpreregistration-controller` (kopf handlers `@kopf.on.create`, `@kopf.on.update`, `@kopf.on.resume` and `@kopf.timer` on `crgpreregistrations.capacity.acrme.io`, all delegating to one `reconcile(spec, status, meta, patch, logger)` function). The steps W0–W10 below are the **body of that reconcile function**, executed for one `CRGPreRegistration` CR per call. Each call advances `status.phase` by as many states as can be completed without waiting, then returns.

```text
Reconcile(ctx, req{namespace: acrme-system, name}):
  cr ← Get(CRGPreRegistration, req)                    # not found → return (deleted)
  if cr.deletionTimestamp ≠ nil or cr.spec.desiredState == Deregistered:
       run §8.3 deregistration (DEREGISTER_REQUESTED → DEREGISTERING → DEREGISTERED / DEREGISTER_HELD)
       on DEREGISTERED → remove finalizer capacity.acrme.io/prereg-cleanup ; return
  ensure finalizer present
  if acrmeState(region) ∈ freezeOnAcrmeStates and no break-glass annotation: verify-only (INV-3) ; requeue
  if cr.metadata.generation ≠ cr.status.observedGeneration or policyVersion stale: phase ← PENDING
  W0  acquire per-CRG Lease (coordination.k8s.io/v1, name = hash(sharedPoolCrgId))   # still needed: see below
  W1–W2  resolve CRG, controller-side re-validation of VR-01…VR-12
  W3–W5  role assignments (PR-b…PR-e)                  → phase RBAC_GRANTED, condition RbacGranted=True
  W6     sharingProfile RMW (PR-a)                     → phase SHARED, condition SharingProfileActive=True
  W7     zone map (PR-f)                               → phase PROPAGATION_WAIT, status.propagationStart
  PW     if now − propagationStart < propagationWaitMinutes: raise kopf.TemporaryError(delay=remaining)
  W8–W9  verification + quota headroom                 → ACTIVE_STANDBY | ACTIVE_STANDBY_DEGRADED, Verified/Ready
  W10    write the kopf `patch.status` object (status subresource) with status.observedGeneration ← metadata.generation,
         emit audit events, release Lease
  transient error → phase RETRY_BACKOFF, raise kopf.TemporaryError(delay=backoff(n))   # §7.5
  steady state    → return; @kopf.timer(interval=reconcileIntervalMinutes·60) re-enters  # T8
```

**Idempotency and deduplication.** The v0.2 per-record idempotency lock is replaced by the kopf framework's standard mechanisms:

- **Per-object serialisation:** kopf processes events for one object strictly sequentially (one worker per object key) and batches bursts of events that arrive while a handler runs (`settings.batching`), so a CR is never reconciled by two workers at once and spec patch / annotation / resync bursts collapse into one pass.
- **Generation tracking:** `metadata.generation` increases on every `spec` change; the controller writes `status.observedGeneration` only after a reconcile of that generation completes. `generation ≠ observedGeneration` means "spec not yet applied". Status-only updates do not bump `generation`; the update handler is registered with `field='spec'` (plus an annotation filter for the break-glass annotation), so status writes do not re-trigger the controller.
- **Level-based design:** every step is safe to repeat (deterministic role-assignment GUIDs, set-semantics RMW), so a crash mid-reconcile simply re-runs from the current `status.phase`.

**Per-CRG lease still required.** Queue deduplication works per CR, but several CRs (different Prod subs) target the **same** CRG `sharingProfile`. The W0 per-CRG lease (§7.4), implemented as a `coordination.k8s.io/v1` `Lease` in `acrme-system`, therefore remains mandatory for W6 and for any other CRG writer. Replica coordination for the controller is enabled in addition through kopf **peering** (`KopfPeering` `crgpreregistration-controller` in `acrme-system`, manifest `deploy/kopf/kopfpeering-crd.yaml`, run with `--peering=crgpreregistration-controller --namespace=acrme-system`): only the highest-priority live replica processes events, others pause. Peering is priority-based rather than lease-based, which is why the per-CRG `Lease` above stays mandatory — it, not peering, is the correctness guard for `sharingProfile` writes.

### 7.1 Step overview

| Step | Action | Target | API | Idempotency key |
|------|--------|--------|-----|-----------------|
| W0 | Acquire per-CRG lock (per-CR deduplication is handled by the work queue, §7.0) | Registration store | K8s `coordination.k8s.io/v1` Lease in `acrme-system`, TTL `lockTtlSeconds` | `crgId` |
| W1 | Load the `CRGPreRegistration` CR (`spec`) and resolve the CRG from the **node pool's region / failover pin**, never from the subscription name (GAP-16) | Catalogue | internal | `recordName` |
| W2 | Run validation rules VR-01…VR-12 | — | GET CRG, ARG, QCE | — |
| W3 | Grant `CRG-Share-Grant` in the Prod sub to `id-cpo-prereg` (PR-b) | Consumer sub | `PUT /subscriptions/{prodSub}/providers/Microsoft.Authorization/roleAssignments/{guid}` | Deterministic GUID = UUIDv5(`prodSub:CRG-Share-Grant:principal`) |
| W4 | Ensure `CRG-AKS-Caller` for `id-cpo-aks` (PR-d) and `CRG-Consumer-Deploy` for the DR cluster deployment identity (PR-c) on the CRG | Provider CRG scope | `PUT {crgId}/providers/Microsoft.Authorization/roleAssignments/{guid}` | UUIDv5(`scope:role:principal`) |
| W5 | Grant each DR-standby cluster UAMI `Contributor` / `CRG-AKS-Associate` on `rg-capacity-{geo}-{failoverRegion}` (PR-e) | Provider RG scope | `PUT /subscriptions/{platCapSub}/resourceGroups/rg-capacity-…/providers/Microsoft.Authorization/roleAssignments/{guid}` | UUIDv5 |
| W6 | Read-modify-write `sharingProfile` (PR-a) | Provider CRG | `GET` then `PUT {crgId}?api-version=2024-03-01` with `If-Match` | Set semantics (§7.3) |
| W7 | Capture the zone mapping (PR-f) | Consumer sub | `GET /subscriptions/{prodSub}/locations?api-version=2022-12-01` (`availabilityZoneMappings`). Compare with the provider sub's mapping | — |
| W8 | Verify (after propagation wait) | ARG + ARM | §7.7 | — |
| W9 | Quota headroom (PR-g) | QCE | `GET /qce/v1/headroom?sub=&region=&family=` | — |
| W10 | Persist status (kopf `patch.status` on the CR status subresource, set `status.observedGeneration`), emit audit events and a Kubernetes Event on the CR, release the lock | K8s API, log sink | — | `metadata.generation` |

All role-assignment PUTs use deterministic GUIDs, so a repeat returns `409 RoleAssignmentExists`. That response is **treated as success** after a GET confirms the same principal, role and scope.

### 7.1a Grounded API versions (v0.4, Rule 3 / Rule 11)

Every Azure and Kubernetes API version used by this design is pinned and was checked against Microsoft Learn on 10 Dec 2026:

| Operation | Pinned version | Source (Microsoft Learn) |
|-----------|----------------|--------------------------|
| CRG `sharingProfile` GET/PUT (W6, §8.3) | `Microsoft.Compute/capacityReservationGroups` `2024-03-01` | *Share a Capacity Reservation Group* — learn.microsoft.com/azure/virtual-machines/capacity-reservation-group-share |
| Role assignment PUT/GET/DELETE (W3–W5, §8.3) | `Microsoft.Authorization/roleAssignments` `2022-04-01` (first stable version that supports `principalType`, which is required to avoid replication-delay failures for new managed identities) | *Assign Azure roles using the REST API* — learn.microsoft.com/azure/role-based-access-control/role-assignments-rest |
| Zone mapping (W7) | `Subscriptions – List Locations` `2022-12-01` (`availabilityZoneMappings`) | *What are availability zones?* — learn.microsoft.com/azure/reliability/availability-zones-overview |
| Workload Identity credential | `azure-identity` `WorkloadIdentityCredential` (env `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_FEDERATED_TOKEN_FILE`) | learn.microsoft.com/python/api/azure-identity/azure.identity.workloadidentitycredential |
| CRDs | `apiextensions.k8s.io/v1` with `x-kubernetes-validations` (CEL), Kubernetes ≥ 1.29 | Kubernetes CRD validation rules. AKS supported versions in Dec 2026 are 1.35–1.37 (learn.microsoft.com/azure/aks/supported-kubernetes-versions) |
| Lock | `coordination.k8s.io/v1` `Lease` | Kubernetes core API (stable) |

When an SDK is used instead of raw REST, the SDK client must be constructed with the pinned `api_version` above, or the SDK release must be bounded in `pyproject.toml` so that its default matches. The controller's `pyproject.toml` will declare bounded ranges (for example `kopf>=1.45,<1.46` and `azure-identity>=1.27,<2`).

### 7.2 W3–W5 role assignment request (example)

```http
PUT /subscriptions/{prodSub}/providers/Microsoft.Authorization/
    roleAssignments/{uuidv5}?api-version=2022-04-01
Host: management.azure.com
Content-Type: application/json

{
  "properties": {
    "roleDefinitionId": "/subscriptions/{prodSub}/providers/Microsoft.Authorization/roleDefinitions/{CRG-Share-Grant-id}",
    "principalId": "{id-cpo-prereg objectId}",
    "principalType": "ServicePrincipal",
    "description": "GAP-17 prereg: share/action for crg-us-cus-drfloor-wms (corr={correlationId})"
  }
}
```

`principalType` is always set. This avoids replication-delay failures for newly created principals (UAMIs).

### 7.3 W6 sharingProfile read-modify-write (normative algorithm)

```text
procedure ADD_CONSUMER(crgId, subId):
  require holdsLock(crgId)
  resp   ← GET crgId?api-version=2024-03-01
  etag   ← resp.headers.ETag        # if ARM does not return ETag for CRG, rely on lock + post-verify (OQ-01)
  cur    ← set(resp.properties.sharingProfile.subscriptionIds[*].id)  (normalise: lower-case, "/subscriptions/{guid}")
  if "/subscriptions/"+subId ∈ cur: return NOOP
  if |cur| + 1 > hardConsumerLimit (100): return BLOCKED(VR-07)
  new    ← cur ∪ {"/subscriptions/"+subId}
  guard: |new| == |cur| + 1          # never shrink in ADD
  body   ← { location: resp.location, zones: resp.zones,
             properties: { sharingProfile: { subscriptionIds: [ {id: x} for x in sorted(new) ] } } }
  PUT crgId (If-Match: etag) body
  on 412 → RETRY (re-read)            on 409/429/5xx → RETRY_BACKOFF
  readBack ← GET crgId ; assert set(readBack…) == new
  emit audit SHARING_PROFILE_UPDATED {before: cur, after: new}

procedure REMOVE_CONSUMER(crgId, subId):   # only from DEREGISTERING
  same as ADD with new ← cur \ {subId}
  guard: |new| == |cur| − 1  AND  |new| ≥ 1 unless allowEmptySharingProfile == true (default false)
```

Example PUT body (from [S1]):

```json
{
  "location": "centralus",
  "zones": ["1","2","3"],
  "properties": {
    "sharingProfile": {
      "subscriptionIds": [
        { "id": "/subscriptions/{cvalSub-wms-cus-01}" },
        { "id": "/subscriptions/{prodSub-wms-eus2-01}" }
      ]
    }
  }
}
```

**Guardrails:**

- **GR-1:** Any PUT whose resulting set is smaller than the read set is rejected unless the caller is `REMOVE_CONSUMER`.
- **GR-2:** A PUT that would remove an ID **not** owned by the current operation is rejected. This protects CVAL consumers and other Prod subs.
- **GR-3:** The CLI/PowerShell equivalents (`az capacity reservation group update --sharing-profile …`, `Update-AzCapacityReservationGroup -SharingProfile …`) are **forbidden for humans** on shared capacity pool CRGs (`crg-type` = `drfloor` or `shared`), because they also replace the whole list. This is enforced through an Azure Policy deny on `sharingProfile` writes by any principal other than `id-cpo-prereg` and the break-glass group.

### 7.4 Concurrency

- **Per-CRG lease (W0):** `lockTtlSeconds` defaults to 120 and is renewed every 30 s. Only the lease holder may PUT `sharingProfile`. Many registrations against the same CRG are batched in one RMW per reconcile pass, up to `maxConsumersPerBatch` (default 20). This cuts PUT volume and ETag churn.
- **Optimistic concurrency:** `If-Match` with the GET ETag. A 412 triggers a re-read and a retry. This does not count against `maxRetries` until `maxEtagConflicts` (default 5) is reached.
- **Cross-writer protection:** Other CPO controllers that write the CRG (e.g., reservation quantity changes from the expansion workflow, architecture §10.4) must take the **same lease**. Both write the CRG resource, and a stale full-resource PUT could revert `sharingProfile`. Quantity changes should use the child `capacityReservations/{name}` resource, never the group PUT.

### 7.5 Retries and errors

| Error | Classification | Handling |
|-------|---------------|----------|
| 429 / `Retry-After` | Transient | Honour `Retry-After`, else backoff |
| 409 `RoleAssignmentExists` | Idempotent success | GET to confirm, then continue |
| 409 conflicting operation on CRG | Transient | Backoff |
| 412 Precondition Failed | Concurrency | Re-read, retry (§7.4) |
| 400 `PrincipalNotFound` (new UAMI) | Transient up to 10 min | Backoff. `principalType` is set |
| 403 `AuthorizationFailed` on CPO identity | Config | `FAILED` immediately (no retry storm), Sev-2 `PREREG_IDENTITY_MISCONFIG` |
| 400 sharing limit / validation | Hard | `BLOCKED` (VR-07) |
| 5xx | Transient | Backoff |
| Defaults | — | `baseBackoffSeconds 15`, `maxBackoffSeconds 900`, `maxRetries 8` |

**Backoff formula (normative, v0.4, Rule 12).** `delay(n) = random.uniform(0, min(maxBackoffSeconds, baseBackoffSeconds · 2^n))` ("full jitter"), where `n` is the 0-based retry count. A `Retry-After` header overrides the computed delay but is capped at `maxBackoffSeconds`. After `maxRetries` the CR moves to `FAILED`, with the last Azure error code, the HTTP status, the operation and the correlation ID recorded in `status.conditions[].message` and the audit event. In kopf this is `raise kopf.TemporaryError(msg, delay=delay(n))`; the retry count is persisted in `status.retries` (§6.1 schema) so it survives restarts. Unrecoverable failures use `kopf.PermanentError`. A CLI or one-shot job (for example `cpoctl`) exits non-zero on unrecoverable failure.

### 7.6 Zone mapping (W7)

1. Call `GET /subscriptions/{sub}/locations` for both the provider sub and the Prod sub. Read `availabilityZoneMappings[] {logicalZone, physicalZone}` for `failoverRegion`.
2. Build `providerToConsumer[logical_p] = logical_c` where `physical(p) == physical(c)`.
3. Store it in `status.zoneMap`. The CPO **must** use the mapped consumer-logical zone when it creates DR node pools, so each node pool lands in the physical zone where the reservation exists.
4. If the region has fewer zones than the reservation's zone list, or the mapping is incomplete, raise VR-11 (soft) and alert. If the failover region has no availability zones, the reservation is regional and VR-11 does not apply. Zone counts per region must be checked against current Microsoft documentation at onboarding. They are not hard-coded here.

### 7.7 Verification (W8)

| Check | Query / call | Pass condition |
|-------|--------------|----------------|
| PR-a | ARG: `resources \| where type == "microsoft.compute/capacityreservationgroups" \| where id =~ "{crgId}" \| where tostring(properties.sharingProfile) contains "{prodSubId}" \| project id` | 1 row. ARG is used because of the Preview list-by-subscription issue (C9) |
| PR-b/c/d/e | `GET {scope}/providers/Microsoft.Authorization/roleAssignments?$filter=principalId eq '{pid}'` | The expected role is present at the exact scope |
| PR-e effective | Optional `checkAccess` / `permissions` API from the UAMI context for `capacityReservationGroups/read` on the CRG | Allowed. If the API cannot impersonate a UAMI, rely on the propagation wait |
| PR-f | `status.zoneMap` complete for every zone in the CRG `zones` | Complete |
| CRG health | GET CRG `instanceView` / reservations | ≥1 reservation (C14). The SKUs cover the domain's DR capacity contract SKUs |
| PR-g | QCE headroom | `headroomVcpu ≥ requiredVcpu` (per SKU family) |

**Optional synthetic association probe (`syntheticProbe.enabled`, default false):** Once per `syntheticProbe.intervalDays` (default 30), create a 0-node or 1-node standard user node pool with `--crg-id` in a designated probe cluster per Prod sub, then delete it. This proves end-to-end AKS association permissions (`LinkedAuthorizationFailed` would surface here and not during DR). The probe consumes reserved capacity only briefly. It is disabled during `DR_EVENT_ACTIVE` and `INCIDENT_HOLD`.

### 7.8 Reconciliation (T8)

In v0.3, per-CR periodic reconciliation is the controller's `@kopf.timer` at `reconcileIntervalMinutes` (§7.0) plus kopf's `@kopf.on.resume` on restart. The fleet-wide sweep below runs in the trigger controller; where it says "create PENDING" it **creates a `CRGPreRegistration` CR**, and "phase ← PENDING" is a status update by the registration controller.

```text
every reconcileIntervalMinutes:
  desired ← all CRGPreRegistration CRs in acrme-system where spec.desiredState == Registered
  actual  ← ARG: all shared-pool CRGs (tag crg-type in ('drfloor','shared')) with sharingProfile
            + role assignments at rg-capacity-* and CRG scopes
            + Prod subs from vending inventory (env=prod)
  for each Prod sub P with env=prod and active domain D:
       expected CRG ← catalogue(D, failoverPin(homeRegion(P)), sharedPoolCrgType)   # drfloor | shared
       if no record → create PENDING  (event PREREG_MISSING_RECORD, Sev-3)
  for each record R:
       if any PR element false → R.phase ← PENDING (event PREREG_DRIFT, Sev-3; Sev-2 if R was ACTIVE_STANDBY)
  for each sharingProfile entry S on a drfloor CRG not matched by any record (Prod) or CVAL catalogue:
       event SHARING_ORPHAN (Sev-3); NOT auto-removed unless orphanAutoRemove == true AND no associations (default false)
  publish KPIs (§9.5)
```

Reconciliation is **write-frozen** under ACRME `INCIDENT_HOLD` for affected regions (INV-3). During `DR_EVENT_ACTIVE` it is verify-only for the active failover region, except for T10.

### 7.9 Overflow CRG (`-02`) handling

When the base CRG's consumer count reaches `consumerWarnThreshold` (default 90):

1. Raise Sev-3 `CRG_CONSUMER_THRESHOLD` and open a capacity change request for `crg-{geo}-{region}-{drfloor|shared}-{domain}-02` (same token as the `-01` CRG). This follows the architecture §10.4 approval.
2. New registrations for that domain and region go to `-02` once it exists. Existing registrations are **not moved** automatically.
3. Prod subs and the CVAL subs whose capacity they consume at DR **must be co-located on the same CRG ordinal**. At DR, Prod consumes the slots freed by draining CVAL, so Prod and CVAL must be in the same group. The catalogue assigns ordinals per CVAL-cohort, and the Prod registration follows its paired CVAL cohort's ordinal.
4. At `hardConsumerLimit` (100), new registrations are `BLOCKED`.

---

## 8. Validation, Rollback and Deregistration

### 8.1 Validation rules

**Enforcement points (v0.3).** Validation runs in two places:

1. **Admission time — `ValidatingAdmissionWebhook` `crgpreregistration.capacity.acrme.io`.** Registered for `CREATE` and `UPDATE` on `crgpreregistrations.capacity.acrme.io/v1alpha1`, served by the `cpo` deployment, `failurePolicy: Fail`, `sideEffects: None`, `timeoutSeconds: 10`. It enforces **VR-01 through VR-05** (subscription exists and is Prod, target CRG type ∈ {`drfloor`, `shared`} and region, domain match, failover pin, ENV-003), plus structural checks (namespace = `acrme-system`, deterministic name, immutable `prodSubscriptionId` / `sharedPoolCrgId` on UPDATE). Rejections return the VR ID in the denial message, which the REST API maps to `422` (§6.2). The webhook validates the CR only; it never blocks Prod cluster deployment (G1 remains non-blocking).
2. **Reconcile time — controller-side re-validation.** The `crgpreregistration-controller` re-runs **all** rules VR-01 to VR-12 at W2 on every reconcile, because the conditions (subscription state, CRG reservations, consumer count, quota) can change after admission. Failures produce the results in the table below (`BLOCKED`, warning events, `ACTIVE_STANDBY_DEGRADED`).

VR-06 to VR-12 depend on live capacity, quota and cluster state and are **not** enforced by the webhook, to keep admission fast and deterministic.

| ID | Rule | Severity on fail | Result |
|----|------|------------------|--------|
| VR-01 | `prodSubscriptionId` exists, is `Enabled`, and is tagged `env=prod` | Hard | `BLOCKED` |
| VR-02 | Target CRG exists, is tagged `crg-type` ∈ {`drfloor`, `shared`} (§3.1), and its region == `failoverRegion` | Hard | `BLOCKED` |
| VR-03 | Subscription `domain-group` == CRG domain (no cross-domain sharing) | Hard | `BLOCKED` + Sev-2 (possible mis-attribution, GAP-13) |
| VR-04 | `failoverRegion ≠ homeRegion` and matches the placement matrix failover pin | Hard | `BLOCKED` |
| VR-05 | ENV-003: the target is a NonProd-hosted `drfloor` CRG designed for the Prod DR swap. A Prod sub is never registered on a CVAL/`nonprod` CRG, and a `prod` CRG is never registered as a DR target | Hard | `BLOCKED` |
| VR-06 | CRG contains ≥1 capacity reservation with quantity > 0 | Hard | `BLOCKED` (re-checked each reconcile) |
| VR-07 | Consumer count after the add ≤ `hardConsumerLimit` (100). Warn at ≥ `consumerWarnThreshold` | Hard / Soft | `BLOCKED` / warning event |
| VR-08 | CRG reservation SKUs ⊇ DR SKUs in the domain's capacity contract for this home region | Soft | Proceed + Sev-3 `SKU_COVERAGE_GAP` (QCE resize input) |
| VR-09 | Prod sub quota headroom in `failoverRegion` ≥ DR need (PR-g) | Soft | `ACTIVE_STANDBY_DEGRADED` + QCE quota request |
| VR-10 | DR-standby node pools in the Prod sub for `failoverRegion` are **standard** node pools (no NAP) | Hard for the affected pool | Pool excluded from coverage. Sev-2 to the domain |
| VR-11 | Zone mapping complete for all CRG zones | Soft | Proceed + Sev-3 |
| VR-12 | Each DR-standby cluster has a **user-assigned** MI (not system-assigned) | Hard for that cluster | `uamiCoverage < 100%`. Sev-2. CPO cluster remediation |

### 8.2 Rollback (compensation on partial failure)

Compensation runs only from `FAILED`, and only for artefacts **created by this operation**. These are identified by the deterministic role-assignment GUIDs and by the `before/after` sets recorded in the audit events.

| Order | Compensation | Condition |
|-------|--------------|-----------|
| RB-01 | **Precondition for any sharingProfile removal:** ARG shows no VM / VMSS from `prodSubId` associated with the CRG (`capacityReservation.capacityReservationGroup.id =~ crgId`) | Mandatory. If it fails → `DEREGISTER_HELD` / skip removal |
| RB-02 | Remove `prodSubId` from `sharingProfile` (REMOVE_CONSUMER) | Only if this operation added it (audit `before` lacked it) and RB-01 passes |
| RB-03 | Delete the UAMI role assignments created by this operation (W5) | Only GUIDs created in this correlationId |
| RB-04 | Delete the `CRG-Consumer-Deploy` / `CRG-AKS-Caller` assignments created by this operation | Never delete CRG-wide `id-cpo-aks` assignments that existed before |
| RB-05 | Delete the `CRG-Share-Grant` in the Prod sub | Only if no other registration of the same Prod sub depends on it (e.g., during a T2 or T5 transition) |

**Default policy: `rollbackMode: retain-safe`.** This is the default because a partially registered Prod sub is **better for DR than none**. In this mode:

- On `FAILED`, steps RB-03 to RB-05 are skipped. Only harmful partial states are compensated, i.e., a `sharingProfile` entry with no matching RBAC that would cause confusing deploy errors.
- `rollbackMode: full` executes RB-02 to RB-05. It is intended for sandbox and testing.

**Write failure mid-RMW:** if the PUT outcome is unknown (timeout), the next step is always a GET read-back. Compensation is never blind.

### 8.3 Deregistration sequence (`DEREGISTERING`)

1. RB-01 association check. If it fails → `DEREGISTER_HELD`.
2. REMOVE_CONSUMER (W6 inverse) under the lease, with guardrails GR-1 and GR-2.
3. Delete the UAMI assignments on `rg-capacity-{failoverRegion}` for this Prod sub's clusters. Skip any UAMI that still has an active registration on another CRG in the same RG (e.g., `-02`).
4. Delete `CRG-Consumer-Deploy` for this sub's deployment identity on the CRG.
5. Delete `CRG-Share-Grant` in the Prod sub if no other active registration remains for that sub.
6. Verify (ARG plus role GETs), then emit `PREREG_DEREGISTERED` and set `DEREGISTERED`.

**Make-before-break (T2/T5):** the old registration enters `DEREGISTER_REQUESTED` only after the new registration is `ACTIVE_STANDBY`. This ensures there is never a window with zero DR coverage.

### 8.4 DR-time activation and failback

| ACRME state | CPO pre-registration behaviour |
|-------------|-------------------------------|
| `STEADY_STATE` | Normal reconcile. Registrations are `ACTIVE_STANDBY` |
| `DR_DECLARATION_PENDING` | **Pre-flight check**: list the registrations for `source-region`. Any record not `ACTIVE_STANDBY(_DEGRADED)` → Sev-1 `DR_PREFLIGHT_GAP` with the affected domains and subs. This is an input to the DR decision, not a veto |
| `DR_EVENT_ACTIVE` | Records → `IN_USE`. The CPO drains CVAL node pools from the drfloor CRG (architecture §6), then scales or creates Prod DR standard node pools with `--crg-id` using the mapped zone (§7.6). Registrations missing for a sub → that sub's DR pools are created **without** a CRG (best-effort) and alerted. Reconciler is verify-only |
| `FAILBACK_PENDING` | No sharingProfile changes. After Prod DR pools are scaled down or deleted (implicit dissociation, C16), CVAL pools re-associate |
| `INCIDENT_HOLD` | Write-freeze (INV-3) |
| Return to `STEADY_STATE` | Records → `ACTIVE_STANDBY`. A full verification pass runs immediately |

**CVAL drill isolation (GAP-19 interaction):** During a CVAL DR drill (architecture §9.1 `cvalDrillIsolation`, `enforceBy: cpo-runbook`), Prod registrations stay `ACTIVE_STANDBY`. They are **not** removed. The CPO drill runbook blocks Prod-sub node-pool association to the drfloor CRG for the drill's duration (association gate `drillGate=closed`). Only CVAL subs may move between CVAL clusters. Pre-registration is therefore independent of drill state. The drill gate is an association-time control, not a sharing-time control.

---

## 9. Audit Logging

### 9.1 Requirements

- **AL-1:** Every mutating Azure call (role assignment create/delete, CRG PUT) and every state transition emits exactly one structured audit event **before** and one **after** the call (`phase: attempt|result`).
- **AL-2:** Events correlate across Azure Activity Log through `correlationId`. The CPO sets the `x-ms-correlation-request-id` header to the same value.
- **AL-3:** Audit events are immutable. Retention ≥ `auditRetentionDays` (default 400, meeting a 13-month lookback; align with corporate policy).
- **AL-4:** No secrets or tokens in events. Principal object IDs are allowed.
- **AL-5 (v0.3):** Audit events are generated from controller reconcile outcomes (each state transition and Azure mutation in §7). In addition, the **Kubernetes audit log** of the CPO management cluster records every `CRGPreRegistration` create / update / patch / delete (spec and status, including webhook denials), with the requesting user or service account. It is forwarded to the same Log Analytics workspace. CPO events carry `registration.name`, `metadata.uid` and `metadata.generation` so they can be joined to the K8s audit records.

### 9.2 Event schema

```json
{
  "schemaVersion": "1.0",
  "eventId": "uuid",
  "timestamp": "2026-12-09T10:00:00.000Z",
  "eventType": "SHARING_PROFILE_UPDATED",
  "phase": "result",
  "outcome": "Success",
  "severity": "Info",
  "correlationId": "uuid",
  "trigger": { "id": "T1", "source": "subscription-vending", "ref": "SubscriptionCreated/…" },
  "actor": { "identity": "id-cpo-prereg", "objectId": "…", "controllerVersion": "cpo-1.14.0", "breakGlass": false, "approver": null },
  "registration": {
    "name": "prereg-wms-prod-eus2-01--crg-us-cus-drfloor-wms",
    "domainGroup": "wms", "prodSubscriptionId": "…", "homeRegion": "eastus2",
    "failoverRegion": "centralus", "crgId": "…", "crgOrdinal": 1,
    "fromState": "RBAC_GRANTED", "toState": "SHARED", "policyVersion": "prereg-2026.12.1"
  },
  "azure": {
    "operation": "PUT Microsoft.Compute/capacityReservationGroups",
    "resourceId": "…", "apiVersion": "2024-03-01", "httpStatus": 200,
    "armCorrelationId": "…", "etagBefore": "…", "etagAfter": "…"
  },
  "change": {
    "sharingProfileBefore": ["/subscriptions/a", "/subscriptions/b"],
    "sharingProfileAfter":  ["/subscriptions/a", "/subscriptions/b", "/subscriptions/c"],
    "consumerCountAfter": 3,
    "roleAssignment": null
  },
  "error": null
}
```

### 9.3 Event types

`PREREG_REQUESTED`, `VALIDATION_FAILED` (with `ruleId`), `ROLE_ASSIGNMENT_CREATED`, `ROLE_ASSIGNMENT_DELETED`, `SHARING_PROFILE_UPDATED`, `ZONE_MAP_CAPTURED`, `PROPAGATION_WAIT_STARTED`, `VERIFICATION_PASSED`, `VERIFICATION_FAILED`, `STATE_TRANSITION`, `RETRY_SCHEDULED`, `PREREG_FAILED`, `COMPENSATION_EXECUTED`, `PREREG_DRIFT`, `PREREG_MISSING_RECORD`, `SHARING_ORPHAN`, `CRG_CONSUMER_THRESHOLD`, `DR_PREFLIGHT_GAP`, `DEREGISTER_HELD`, `PREREG_DEREGISTERED`, `BREAK_GLASS_INVOKED`, `SYNTHETIC_PROBE_RESULT`.

### 9.4 Sinks

| Sink | Content | Purpose |
|------|---------|---------|
| Log Analytics workspace (Platform), custom table `CpoPreRegAudit_CL` | All events | Query, alerting, workbooks |
| Immutable storage (blob, time-based retention policy, legal-hold capable) | All events (export) | Tamper-evident retention |
| Azure Activity Log (Platform Capacity + Prod subs) → same workspace via diagnostic settings | Native ARM records | Cross-check: every `roleAssignments/write` and CRG `write` has a matching CPO event (detection rule AL-D1 flags unmatched writes = out-of-band change) |
| Kubernetes audit log (CPO management cluster) → same workspace | All `CRGPreRegistration` API operations, webhook denials, requesting principal (AL-5) | Who changed desired state, through which interface (`kubectl`, GitOps, REST API backend SA) |
| QCE event bus | `ACTIVE_STANDBY` / `DEGRADED` / `DEREGISTERED`, consumer counts | QCE contract monitoring (architecture §11.3) |

### 9.5 Alerts and KPIs

| ID | Signal | Severity | Route |
|----|--------|----------|-------|
| A-1 | `DR_PREFLIGHT_GAP` | Sev-1 | DR incident bridge |
| A-2 | Prod sub without an `ACTIVE_STANDBY*` registration for > `missingPreRegGraceMinutes` (default 180) | Sev-2 | Platform Eng on-call |
| A-3 | `PREREG_FAILED`, `PREREG_IDENTITY_MISCONFIG` | Sev-2 | Platform Eng on-call |
| A-4 | Drift on a previously `ACTIVE_STANDBY` record | Sev-2 | Platform Eng |
| A-5 | Consumer count ≥ `consumerWarnThreshold` | Sev-3 | Capacity mgmt queue |
| A-6 | Out-of-band sharingProfile / role change (AL-D1) | Sev-2 | Security + Platform Eng |
| A-7 | `ACTIVE_STANDBY_DEGRADED` > 7 days | Sev-3 | QCE / domain |
| A-8 | `uamiCoverage < 100%` or VR-10 / VR-12 failure | Sev-2 | Domain platform lead |

**KPIs (published per domain, geo and failover region):**

- **Pre-registration coverage** = Prod subs with `ACTIVE_STANDBY*` ÷ Prod subs in scope. Target **100%**.
- **Full-readiness coverage** = subs `ACTIVE_STANDBY` with `uamiCoverage = 100%` and PR-g pass ÷ subs in scope.
- **Mean time to pre-register** (T1 event → `ACTIVE_STANDBY`). Target ≤ `onboardingGateTimeoutMinutes`.
- Drift events per week.
- Consumer count per CRG, against the warn threshold and the hard limit.

---

## 10. Configuration

Extends architecture §9.1 (all values configurable; defaults shown):

```yaml
preRegistration:
  enabled: true
  sharedPoolCrgType: shared                 # shared | drfloor (§3.1); recommended: shared
  featureFlag: crg-sharing-preview          # GAP-01
  reconcileIntervalMinutes: 60
  propagationWaitMinutes: 60                # MS Learn: AKS MI role propagation up to 60 min
  onboardingGateTimeoutMinutes: 120         # G1; never blocks Prod cluster readiness
  missingPreRegGraceMinutes: 180
  retries: { baseBackoffSeconds: 15, maxBackoffSeconds: 900, maxRetries: 8, maxEtagConflicts: 5 }
  lock: { lockTtlSeconds: 120, renewSeconds: 30 }
  batching: { maxConsumersPerBatch: 20 }
  consumers: { consumerWarnThreshold: 90, hardConsumerLimit: 100 }
  rollbackMode: retain-safe                 # retain-safe | full
  allowEmptySharingProfile: false
  orphanAutoRemove: false
  uamiRole: Contributor                     # Contributor | CRG-AKS-Associate (after OQ-02 validation)
  syntheticProbe: { enabled: false, intervalDays: 30 }
  freezeOnAcrmeStates: [ INCIDENT_HOLD ]
  verifyOnlyOnAcrmeStates: [ DR_EVENT_ACTIVE, FAILBACK_PENDING ]
  audit: { workspace: law-platform-capacity, table: CpoPreRegAudit_CL, auditRetentionDays: 400, immutableExport: true }
```

**Delivery as a first-class API object (v0.3).** The operator-level `preRegistration:` block above may be delivered as a cluster-scoped singleton `CRGPreRegistrationOperatorConfig` custom resource (`capacity.acrme.io/v1alpha1`, name `default`) instead of a static ConfigMap or Helm value. This keeps configuration a versioned, validated, audited API object (K8s audit log, AL-5), lets GitOps manage it alongside the `CRGPreRegistration` CRs, and lets the controller react to changes without a restart. A change to its `spec` bumps `policyVersion` and triggers T9. The normative manifest, including every default above and CEL rules (`consumerWarnThreshold < hardConsumerLimit`, `baseBackoffSeconds ≤ maxBackoffSeconds`, `renewSeconds < lockTtlSeconds`, name must be `default`), is `deploy/crds/crgpreregistrationoperatorconfigs.capacity.acrme.io.yaml`. The sample is `deploy/samples/operatorconfig-default.yaml`. The field names and defaults are identical to the YAML block; a ConfigMap remains acceptable for bootstrap, and if both exist the CR takes precedence.

```yaml
apiVersion: capacity.acrme.io/v1alpha1
kind: CRGPreRegistrationOperatorConfig
metadata:
  name: default                             # singleton, cluster-scoped
spec:
  preRegistration:
    enabled: true
    sharedPoolCrgType: shared               # shared | drfloor (§3.1)
    reconcileIntervalMinutes: 60
    propagationWaitMinutes: 60
    onboardingGateTimeoutMinutes: 120       # G1; never blocks Prod cluster readiness
    # … remaining keys exactly as in the YAML block above
status:
  observedGeneration: 4
  policyVersion: "prereg-2026.12.1"
  conditions: [ { type: Accepted, status: "True" } ]
```

---

## 11. Testing Plan

| Level | Scope | Key cases |
|-------|-------|-----------|
| Unit | State machine, RMW algorithm, guardrails, VR rules, GUID determinism | Each transition in §5.1. GR-1/GR-2 reject shrink. Duplicate add = NOOP. 100th/101st consumer. Stale ETag → retry |
| Contract | Azure API mocks (recorded responses) | 409 `RoleAssignmentExists`, 412, 429 with Retry-After, `PrincipalNotFound` |
| Integration (sandbox) | Dedicated sandbox provider sub + 2 consumer subs + 1 AKS cluster with UAMI | Full T1 flow. Measure the actual propagation time. Create a node pool with `--crg-id` cross-sub (verifies C11/C12 and catches `LinkedAuthorizationFailed`). Concurrent RMW by two workers. Deregister with an active association → `DEREGISTER_HELD` |
| Zone mapping | Two subs with differing logical zone maps | DR node pool lands in the reserved physical zone (validate via VM `instanceView` / reservation utilisation) |
| Negative | Missing UAMI, NAP pool, cross-domain sub, empty CRG | Expected `BLOCKED` / alerts. Never a deployment block |
| DR drill | One domain, one region pair, scheduled game day | Pre-flight check, CVAL drain, Prod association success, failback, return to `ACTIVE_STANDBY` |
| CVAL drill | GAP-19 gate | Prod registration untouched. Prod association blocked by drill gate |
| Chaos | Kill the reconciler mid-PUT, lease expiry, ARM throttling | No lost consumers (read-back), no duplicate grants, convergence within 2 reconcile intervals |
| Audit | Event completeness | Every Activity Log write has a CPO event (AL-D1 zero false negatives in test) |
| Manifest (v0.4, Rule 10) | CRDs, RBAC, samples in `deploy/` | Offline: `pytest deploy/tests` emulates admission (defaults, OpenAPI schema, every CEL rule, immutability, both CRG tokens, RBAC table). Authoritative check on a ≥ 1.29 cluster: `kubectl apply --dry-run=server -f deploy/crds -f deploy/samples` |

---

## 12. Rollout Plan

| Phase | Scope | Exit criteria |
|-------|-------|---------------|
| R0 — Build | CRDs (`CRGPreRegistration`, `CRGPreRegistrationOperatorConfig`), `crgpreregistration-controller`, trigger controller, admission webhook, REST API wrapper, roles, audit table, workbooks | Unit + contract tests green. Security review of custom roles and ABAC conditions |
| R1 — Sandbox | Sandbox subs | Integration suite green. Measured propagation time recorded (tune `propagationWaitMinutes`) |
| R2 — Shadow (verify-only) | All geos, writes disabled | Coverage report produced. Identify existing Prod subs lacking registration (backfill list) |
| R3 — Backfill | Existing Prod subs, domain by domain (start with low-count domains, then `commerce`, `catman`, `platform`) | Coverage ≥ 99% per domain. No out-of-band alerts |
| R4 — Enforce G1 + event triggers | Vending T1, placement T2, catalogue T3 | MTTR-register ≤ target. First DR game day passed |
| R5 — Steady state | Periodic reconcile, KPIs in the QCE dashboard | Coverage 100% sustained for 30 days |

**Rollback of the rollout:** set `enabled: false`. The reconciler stops and existing registrations are **retained**. Nothing is unshared automatically.

---

## 13. Risks and Open Questions

| ID | Item | Mitigation / owner |
|----|------|--------------------|
| R-01 | CRG Sharing is Preview (C1). API or semantics may change before GA | Feature flag. API-version pinning. GAP-01 tracking. Platform Eng |
| R-02 | AKS requires `Contributor` on the CRG RG for the cluster UAMI. That is broad: it covers all CRGs in `rg-capacity-{region}` across domains | OQ-02: validate a narrower custom role, or move to a per-domain capacity RG (`rg-capacity-{geo}-{region}-{domain}`) so the RG scope = the domain scope. Security + Platform Eng |
| R-03 | Zone-outage VMSS reprovisioning with a shared CRG is unsupported (C10) | Documented. Zone-outage DR is best-effort. Revisit at GA |
| R-04 | Propagation wait (≤60 min) lengthens onboarding | G1 never blocks. Onboarding is asynchronous |
| R-05 | 100-consumer limit with Prod + CVAL populations (architecture §8.3 peak ~31 for `platform`) | VR-07 / A-5. `-02` ordinal by CVAL cohort (§7.9) |
| R-06 | Full-list PUT by any other writer (human CLI, another controller) can drop consumers | Shared lease. Azure Policy deny (GR-3). AL-D1 detection |
| R-07 | NAP not supported for shared CRG (C13) | VR-10. Domain guidance: DR pools are standard node pools |
| OQ-01 | Does ARM return and honour an `ETag` / `If-Match` on `capacityReservationGroups` PUT? | Verify in R1. If not, rely on lease + read-back (already in the design) |
| OQ-02 | Minimum custom role for the cluster UAMI instead of `Contributor` | R1 test. Default stays `Contributor` (Microsoft-documented) |
| OQ-03 | Is ABAC-constrained role-assignment delegation enabled in the tenant? | IAM team |
| OQ-04 | Do Prod and DR-standby clusters use the same deployment identity for PR-c, or does each domain have its own? | CPO team |
| OQ-05 | ~~Exact `Subscriptions – List Locations` API version exposing `availabilityZoneMappings`~~ | **Closed v0.4:** `2022-12-01` (Microsoft Learn, *What are availability zones?*, §7.1a) |
| OQ-06 | Treatment of 2-region geos and ME cross-geo DR (Switzerland North default, GAP-05): the failover CRG is in another geo; same flow, but `geo` in the RG name differs | Catalogue resolves by failover region. Verify data-residency approval per domain |

---

## 14. Required Updates to the Architecture Document (v0.3)

> **Status:** All six items below were applied in Architecture Document **Draft v0.4** (10 December 2026).

1. **§8.1** — Replace the "`Reader` on the CRG" statement with the §1.4 table: a cluster UAMI with `Contributor` on the CRG RG (system-assigned not supported), the AKS API caller with `capacityReservationGroups/write` on the CRG, and `share/action` granted in the consumer sub.
2. **§8.2** — Add that DR node pools must be standard node pools (no NAP for shared CRGs), and must use the consumer-mapped logical zone.
3. **§8.5** — Reference this design as the implementation of the CPO responsibility (step 2).
4. **GAP-17** — Status "Design drafted (this document)". Remaining: R0–R5 build.
5. **§9.1** — Add the `preRegistration:` configuration block (§10).
6. **§5.3** — Add `shared` as an alternative `{crg-type}` token alongside `drfloor` (e.g. `crg-us-cus-shared-wms`), and apply the same option to §5.2 CRG Types (§3.1).

---

## Appendix A — Reference CLI Equivalents (for runbooks / break-glass only)

**Kubernetes (primary interface) — inspect and operate registrations:**

```bash
# List all registrations with phase / readiness (printer columns from §6.1)
kubectl get crgpreregistration -n acrme-system
kubectl get crgprereg -n acrme-system -l domain-group=wms,failover-region=centralus -o wide

# Full detail: spec, status.phase, conditions (Ready/RbacGranted/SharingProfileActive/Verified), events
kubectl describe crgpreregistration prereg-wms-prod-eus2-01--crg-us-cus-drfloor-wms -n acrme-system

# Registrations not Ready (DR pre-flight view)
kubectl get crgprereg -n acrme-system -o json | jq -r '.items[]
  | select(([.status.conditions[]? | select(.type=="Ready" and .status=="True")] | length) == 0)
  | [.metadata.name, .status.phase] | @tsv'

# T10 break-glass: force a reconcile of one pair (audited via K8s audit log)
kubectl annotate crgprereg prereg-wms-prod-eus2-01--crg-us-cus-drfloor-wms -n acrme-system \
  capacity.acrme.io/reconcile-requested="$(date -u +%FT%TZ)" --overwrite

# Request deregistration (finalizer holds the CR until §8.3 completes / DEREGISTER_HELD)
kubectl delete crgprereg prereg-wms-prod-eus2-01--crg-us-cus-drfloor-wms -n acrme-system --wait=false

# Operator config (§10)
kubectl get crgpreregistrationoperatorconfig default -o yaml
```

**REST API (secondary interface):**

```bash
curl -s -H "Authorization: Bearer $TOKEN" \
  https://<cpo-prereg-api-host>/api/v1/prereg/prereg-wms-prod-eus2-01--crg-us-cus-drfloor-wms | jq '.status.phase'
```

**Azure CLI (break-glass / verification of the underlying Azure state):**

```bash
# PR-b: grant share/action in Prod sub (consumer)
az role assignment create --assignee-object-id <id-cpo-prereg-oid> --assignee-principal-type ServicePrincipal \
  --role "CRG-Share-Grant" --scope /subscriptions/<prodSub>

# PR-e: cluster UAMI Contributor on capacity RG (provider)
az role assignment create --assignee-object-id <uami-oid> --assignee-principal-type ServicePrincipal \
  --role Contributor --scope /subscriptions/<platCapSub>/resourceGroups/rg-capacity-us-centralus

# PR-a: BREAK-GLASS ONLY — replaces the whole list; always pass the FULL current set + new ID
az capacity reservation group update -n crg-us-cus-drfloor-wms -g rg-capacity-us-centralus \
  --sharing-profile "subscriptions/<existing1>" "subscriptions/<existing2>" "subscriptions/<prodSub>"

# Verify PR-a via ARG
az graph query -q "resources | where type == 'microsoft.compute/capacityreservationgroups' \
  | where tostring(properties.sharingProfile) contains '<prodSub>' | project name, id"

# DR-time: create a standard DR node pool on the shared CRG (requires caller write on CRG)
az aks nodepool add -g <rg> --cluster-name aks-wms-dr-0 -n drpool1 \
  --node-vm-size Standard_D16ds_v5 --zones <mapped-zone> --node-count <n> --crg-id <drfloorCrgId>
```
