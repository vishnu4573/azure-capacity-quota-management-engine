# GAP-17 Pre-Registration — End-User Guide

This guide is for the people and pipelines that **ask for** a Prod subscription to be pre-registered on a shared
capacity pool CRG: the subscription vending pipeline, GitOps owners of the deployment-group repo, domain platform
leads and on-call engineers. The full specification is the
[GAP-17 design document](gap17_cpo_drfloor_preregistration_design.md); this guide shows how to use it.

> **Implementation status (December 2026).** The CRDs, RBAC, samples and offline admission tests in
> [`deploy/`](../../deploy/README.md) exist in this repository. The `crgpreregistration-controller`, the trigger
> controller, the admission webhook and the REST wrapper are **specified but not yet implemented**. Until the
> controller runs, a `CRGPreRegistration` you create is stored and validated by the API server, but nobody sets
> `status.phase`. The status behaviour below describes the specified contract.

## 1. What a registration does

One `CRGPreRegistration` custom resource asks the platform to make one Prod subscription a consumer of one shared
capacity pool CRG in that subscription's **failover region**. When the controller has finished, the Prod
subscription's DR-standby AKS clusters can create node pools on the CRG during a DR event.

Key rules you can rely on:

- **A missing registration never blocks a Prod deployment.** Gate G1 waits up to `onboardingGateTimeoutMinutes`
  (default 120). After that the cluster becomes `Ready (DR-unprotected)`, a Sev-2 `PREREG_MISSING` alert fires, and
  a risk-acceptance entry is recorded (design §4).
- **Prod and NonProd CRGs stay separate (ENV-003).** A Prod subscription is never registered on a CVAL/`nonprod` CRG,
  and a `prod` CRG is never a DR target (VR-05).
- **Both CRG tokens are valid.** `shared` is the preferred token; `drfloor` stays valid. The CRD rejects any other
  token in `sharedPoolCrgId` (design §3.1).
- **Regions are not tied to an environment.** The failover region comes from the placement matrix failover pin and
  must differ from the home region (VR-04).

## 2. Before you start

| You need | Where it comes from |
|----------|---------------------|
| `kubectl` 1.29+ with access to the CPO management cluster, namespace `acrme-system` | Platform Eng |
| Membership of a principal bound to the `crgpreregistration-writer` Role (vending pipeline SA, trigger SA, REST backend SA) | [`deploy/rbac/bindings.yaml`](../../deploy/rbac/bindings.yaml) |
| Prod subscription ID and alias, domain group, home region | Subscription vending |
| Failover region and the shared pool CRG ARM ID | Placement matrix + CRG catalogue |
| Principal object IDs of the DR-standby cluster UAMI, the deployment identity, and `id-cpo-aks` | Cluster / identity inventory |

Principal object IDs and client IDs are identifiers, not secrets. Never put a token, key or password in a CR.

## 3. Create a registration (primary path: Kubernetes API)

Start from a sample and replace the placeholder GUIDs:

- [`deploy/samples/crgpreregistration-shared.yaml`](../../deploy/samples/crgpreregistration-shared.yaml) —
  `wms`, `eastus2` → `centralus`, CRG `crg-us-cus-shared-wms` (preferred token).
- [`deploy/samples/crgpreregistration-drfloor.yaml`](../../deploy/samples/crgpreregistration-drfloor.yaml) —
  `genai`, `uaenorth` → `switzerlandnorth`, CRG `crg-eu-swn-drfloor-genai` (cross-geo DR, cost attributed to the
  Middle East).

```yaml
apiVersion: capacity.acrme.io/v1alpha1
kind: CRGPreRegistration
metadata:
  name: prereg-wms-prod-eus2-01--crg-us-cus-shared-wms     # {prodSubAlias}--{crgName}
  namespace: acrme-system                                  # the only allowed namespace
  labels: {domain-group: wms, home-region: eastus2, failover-region: centralus}
spec:
  prodSubscriptionId: "00000000-0000-0000-0000-000000000000"
  prodSubscriptionAlias: sub-plat-compute-wms-prod-eus2-01
  sharedPoolCrgId: /subscriptions/11111111-1111-1111-1111-111111111111/resourceGroups/rg-capacity-us-centralus/providers/Microsoft.Compute/capacityReservationGroups/crg-us-cus-shared-wms
  crgOrdinal: 1
  domainGroup: wms
  homeRegion: eastus2
  failoverRegion: centralus
  zoneMapping: {mode: Auto}
  consumerRoles:
    - {role: ClusterUami, clusterId: /subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-aks-wms-dr/providers/Microsoft.ContainerService/managedClusters/aks-wms-dr-0, principalId: "22222222-2222-2222-2222-222222222222", roleDefinition: Contributor}
    - {role: DeploymentIdentity, principalId: "33333333-3333-3333-3333-333333333333", roleDefinition: CRG-Consumer-Deploy}
    - {role: AksCaller, principalId: "44444444-4444-4444-4444-444444444444", roleDefinition: CRG-AKS-Caller}
  desiredState: Registered
```

Preview, apply, then watch. All three commands are safe to re-run; `kubectl apply` converges to the same object.

```bash
# Server-side validation only: schema, defaults, CEL rules (and the webhook once deployed). Nothing is stored.
kubectl apply --dry-run=server -f deploy/samples/crgpreregistration-shared.yaml

kubectl apply -f deploy/samples/crgpreregistration-shared.yaml
kubectl get crgprereg -n acrme-system -l domain-group=wms -w

# Block until the registration is DR-ready (propagation wait alone can take 60 minutes)
kubectl wait crgprereg/prereg-wms-prod-eus2-01--crg-us-cus-shared-wms -n acrme-system \
  --for=condition=Ready --timeout=150m
```

### Field reference

| Field | Required | Rules |
|-------|----------|-------|
| `prodSubscriptionId` | yes | GUID; immutable after create |
| `prodSubscriptionAlias` | no | Used for the deterministic object name |
| `sharedPoolCrgId` | yes | Full ARM ID of a CRG whose name contains `-shared-` or `-drfloor-`; immutable after create |
| `crgOrdinal` | no (default 1) | `1` = base CRG, `2` = `-02` overflow (design §7.9) |
| `domainGroup` | yes | Must equal the subscription's `domain-group` tag (VR-03) |
| `homeRegion`, `failoverRegion` | yes | Must differ (VR-04, enforced by CEL) |
| `zoneMapping.mode` | no (default `Auto`) | `Auto` or `Expected`; observed mapping appears in `status.zoneMap` |
| `consumerRoles[]` | no | `role` ∈ `ClusterUami`, `DeploymentIdentity`, `AksCaller`; `principalId` required |
| `desiredState` | no (default `Registered`) | `Registered` or `Deregistered` |

Errors you may see at admission time:

| Message contains | Meaning | Fix |
|------------------|---------|-----|
| `failoverRegion must differ from homeRegion` | VR-04 | Use the placement-matrix failover pin |
| `should match` on `sharedPoolCrgId` | The CRG name has neither the `shared` nor the `drfloor` token | Use a shared pool CRG from the catalogue |
| `ClusterUami entries must name the DR-standby clusterId` | A `ClusterUami` role has no `clusterId` | Add the DR-standby cluster ARM ID |
| `is immutable` | You changed `prodSubscriptionId` or `sharedPoolCrgId` | Delete and create a new CR (make-before-break, section 5 below) |
| `VR-01` … `VR-05` (once the webhook runs) | Admission rule failed | See design §8.1 |

## 4. Read the status

| `status.phase` | What it means for you |
|----------------|-----------------------|
| `PENDING` | Accepted; validation and grants are about to run |
| `BLOCKED` | A hard rule failed (for example VR-03, VR-06, VR-07). The controller re-checks every reconcile; fix the cause |
| `RBAC_GRANTED` → `SHARED` → `PROPAGATION_WAIT` → `VERIFYING` | Normal progress. The propagation wait defaults to 60 minutes |
| `RETRY_BACKOFF` | A transient Azure error; the controller retries with bounded exponential backoff and jitter |
| `FAILED` | Retries exhausted or identity misconfigured. Sev-2 alert raised; Platform Eng acts (see the Maintainer's Guide) |
| `ACTIVE_STANDBY` | Done. DR-ready |
| `ACTIVE_STANDBY_DEGRADED` | Shared and granted, but quota headroom (PR-g) is short. Still usable; QCE raises a quota request |
| `IN_USE` | A DR event is active for the home region |
| `DEREGISTER_REQUESTED` / `DEREGISTER_HELD` / `DEREGISTERING` / `DEREGISTERED` | Removal in progress or complete. `HELD` means VMs from the subscription still use the CRG |

Conditions: `RbacGranted`, `SharingProfileActive`, `Verified`, `Ready`. Gate G1 reads `Ready`. Two informational
conditions never block: `DataResidencyApprovalRequired` (cross-geo failover CRG, OQ-06) and `SharedIdentityWarning`
(one deployment identity used by several domains, OQ-04).

```bash
kubectl describe crgprereg prereg-wms-prod-eus2-01--crg-us-cus-shared-wms -n acrme-system
kubectl get crgprereg prereg-wms-prod-eus2-01--crg-us-cus-shared-wms -n acrme-system \
  -o jsonpath='{.status.phase}{"\n"}{range .status.conditions[*]}{.type}={.status} {.reason}{"\n"}{end}'
```

## 5. Change, re-sync or remove a registration

| Goal | Command |
|------|---------|
| Change mutable fields (roles, zone mapping) | Edit the YAML and `kubectl apply -f` again |
| Force a reconcile (break-glass T10, audited) | `kubectl annotate crgprereg <name> -n acrme-system capacity.acrme.io/reconcile-requested="$(date -u +%FT%TZ)" --overwrite` |
| Move to another CRG or failover region | Create the new CR, wait for `Ready`, then delete the old one (make-before-break, design §8.3) |
| Deregister | `kubectl delete crgprereg <name> -n acrme-system --wait=false`; the finalizer `capacity.acrme.io/prereg-cleanup` holds the CR until clean-up finishes |

Undo a mistaken create by deleting the CR. Before the controller runs, deletion is immediate; afterwards the
deregistration sequence removes only the grants that this registration created.

## 6. Secondary path: REST API

Callers that cannot reach the Kubernetes API server (CI/CD runners outside the management network, the portal,
`cpoctl`) use the `cpo-prereg-api` wrapper with an Entra ID token. It creates exactly the same CR (design §6.2).
The wrapper is not implemented yet; the contract is:

```bash
TOKEN="$(az account get-access-token --resource <cpo-prereg-api-app-id-uri> --query accessToken -o tsv)"
curl -sf -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  https://<cpo-prereg-api-host>/api/v1/prereg -d @spec.json          # 201 created, 200 identical exists, 409 conflict, 422 VR failure
curl -sf -H "Authorization: Bearer $TOKEN" https://<cpo-prereg-api-host>/api/v1/prereg/<name> | jq '.status.phase'
curl -sf -X DELETE -H "Authorization: Bearer $TOKEN" https://<cpo-prereg-api-host>/api/v1/prereg/<name>   # 202
```

Never write the token to a file or log.

## 7. Getting help

| Symptom | First step |
|---------|------------|
| Stuck in `PROPAGATION_WAIT` for over 60 minutes | Check `propagationWaitMinutes` in the operator config; then contact Platform Eng |
| `BLOCKED` with VR-03 | The subscription may be attributed to the wrong domain (GAP-13); raise it with the domain owner |
| `ACTIVE_STANDBY_DEGRADED` for more than 7 days | Alert A-7 routes to QCE; check quota requests |
| `DEREGISTER_HELD` | VMs from the subscription still use the CRG; scale DR pools down first |
