# GAP-17 Pre-Registration — Maintainer's Guide

For Platform Engineering engineers who build, deploy and operate the GAP-17 pre-registration service. The
normative specification is the [GAP-17 design document](gap17_cpo_drfloor_preregistration_design.md); users should
read the [End-User Guide](gap17-end-user-guide.md).

> **Implementation status (December 2026).** Delivered in this repository: the CRDs, the kopf peering object, RBAC,
> samples and offline tests in [`deploy/`](../../deploy/README.md). Not yet delivered: the Python kopf
> `crgpreregistration-controller`, the trigger controller, the admission webhook, the REST wrapper and their
> container images. Sections marked **(planned)** describe the specified contract for those components.

## 1. Components

| Component | Language / framework | Status | Source of truth |
|-----------|----------------------|--------|-----------------|
| `CRGPreRegistration` CRD (`capacity.acrme.io/v1alpha1`) | Declarative YAML, OpenAPI v3 + CEL | Delivered | [`deploy/crds/crgpreregistrations.capacity.acrme.io.yaml`](../../deploy/crds/crgpreregistrations.capacity.acrme.io.yaml) |
| `CRGPreRegistrationOperatorConfig` CRD (singleton `default`) | Declarative YAML | Delivered | [`deploy/crds/crgpreregistrationoperatorconfigs.capacity.acrme.io.yaml`](../../deploy/crds/crgpreregistrationoperatorconfigs.capacity.acrme.io.yaml) |
| `KopfPeering` CRD + peering object | Declarative YAML | Delivered | [`deploy/kopf/kopfpeering-crd.yaml`](../../deploy/kopf/kopfpeering-crd.yaml) |
| Namespace, ServiceAccounts, Roles, bindings | Declarative YAML | Delivered | [`deploy/rbac/`](../../deploy/rbac/roles.yaml) |
| `crgpreregistration-controller` | Python 3.11+, kopf 1.45.x, Azure SDK for Python | Planned | Design §7 |
| Trigger controller, admission webhook, `cpo-prereg-api` | Python | Planned | Design §4, §8.1, §6.2 |

**Why Python and kopf (Rule 4).** Python is first in the project language order, and kopf provides the operator
primitives the design needs (handlers, timers, finalizers, peering, `TemporaryError(delay=)`) with a small code
base. Go/controller-runtime is superseded. Rust (`kube-rs`) is the documented fallback only if profiling shows the
Python controller cannot meet the reconcile budget.

## 2. Dependencies (bounded, Rule 11)

| Dependency | Bound | Used by |
|------------|-------|---------|
| Kubernetes API server | ≥ 1.29 (CEL `x-kubernetes-validations` GA); AKS 1.35–1.37 in standard support in Dec 2026 | CRDs |
| `kubectl` | ≥ 1.29 | Apply / dry run |
| `envsubst` (gettext) | any | Rendering the Workload Identity client ID |
| `pytest>=8,<10`, `PyYAML>=6.0,<7`, `jsonschema>=4.22,<5`, `ruff>=0.5,<1`, `mypy>=1.10,<3` | [`requirements-dev.txt`](../../requirements-dev.txt) | Offline tests and linters |
| `kopf>=1.45,<1.46`, `azure-identity>=1.27,<2`, `azure-mgmt-compute`, `azure-mgmt-authorization`, `azure-mgmt-resource` (bounds to be set in the controller `pyproject.toml`) | Planned | Controller |
| Azure REST versions: CRG `2024-03-01`, role assignments `2022-04-01`, Subscriptions List Locations `2022-12-01` | Design §7.1a | Controller |

## 3. Build and verify offline

```bash
python3.11 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q deploy/tests                         # 26 tests: defaults, OpenAPI schema, every CEL rule, RBAC table, pinned API versions
ruff check deploy && ruff format --check deploy
mypy --strict --ignore-missing-imports deploy/tests
```

The tests emulate admission in Python. They are a fast gate, not a substitute for a real API server. The
authoritative check (Rule 10) is the server-side dry run in §4, which needs a cluster.

## 4. Deploy (idempotent, preview first)

Order matters: CRDs must be `Established` before CRs, and the namespace must exist before namespaced objects.

```bash
export CPO_CONTROLLER_UAMI_CLIENT_ID=<client-id-of-id-cpo-prereg>       # identifier, not a secret

# Preview: validated by the server, nothing persisted
kubectl apply --dry-run=server -f deploy/crds -f deploy/kopf
envsubst < deploy/rbac/namespace-and-serviceaccounts.yaml | kubectl apply --dry-run=server -f -
kubectl apply --dry-run=server -f deploy/rbac/roles.yaml -f deploy/rbac/bindings.yaml
kubectl diff -f deploy/crds

# Apply
kubectl apply -f deploy/crds
kubectl wait --for=condition=Established crd/crgpreregistrations.capacity.acrme.io \
  crd/crgpreregistrationoperatorconfigs.capacity.acrme.io crd/kopfpeerings.kopf.dev --timeout=60s
envsubst < deploy/rbac/namespace-and-serviceaccounts.yaml | kubectl apply -f -
kubectl apply -f deploy/kopf -f deploy/rbac/roles.yaml -f deploy/rbac/bindings.yaml
kubectl apply -f deploy/samples/operatorconfig-default.yaml
kubectl apply --dry-run=server -f deploy/samples/crgpreregistration-shared.yaml -f deploy/samples/crgpreregistration-drfloor.yaml
```

Bind the `crgpreregistration-viewer` Role to the Platform Eng operators' Entra group and the
`crgpreregistration-breakglass` Role to the PIM break-glass group in your environment overlay. Those bindings are
not in the repository because group object IDs are environment-specific.

### Controller deployment (planned)

- One `Deployment` with two replicas in `acrme-system`, ServiceAccount `crgpreregistration-controller`, pod label
  `azure.workload.identity/use: "true"`. kopf peering `crgpreregistration-controller` makes one replica active.
- Azure access uses `WorkloadIdentityCredential` from `azure-identity`; the Workload Identity webhook injects
  `AZURE_TENANT_ID`, `AZURE_CLIENT_ID` and `AZURE_FEDERATED_TOKEN_FILE`. No secrets, connection strings or keys are
  stored in manifests, images or logs (Rule 8).
- `id-cpo-prereg` gets `CRG-PreReg-Operator` on each `rg-capacity-{geo}-{region}` and `CRG-Consumer-Grantor` on
  each Prod Compute subscription, with ABAC conditions limiting which roles it can assign (design §6.3).

## 5. Configure

All operator settings live in the `CRGPreRegistrationOperatorConfig` named `default`; omitted keys take the CRD
defaults, which equal design §10. CEL enforces `consumerWarnThreshold < hardConsumerLimit`,
`baseBackoffSeconds ≤ maxBackoffSeconds`, `renewSeconds < lockTtlSeconds`, and the name `default`.

| Key | Default | Change when |
|-----|---------|-------------|
| `enabled` | `true` | Set `false` to stop all reconciliation (kill switch) |
| `sharedPoolCrgType` | `shared` | Only if the estate standardises on `drfloor` |
| `propagationWaitMinutes` | `60` | After R1 measures the real propagation time |
| `onboardingGateTimeoutMinutes` | `120` | G1 timeout; G1 never blocks Prod readiness |
| `retries` | `15 / 900 / 8 / 5` | Throttling patterns change |
| `rollbackMode` | `retain-safe` | `full` only in sandbox |

```bash
kubectl apply --dry-run=server -f deploy/samples/operatorconfig-default.yaml
kubectl apply -f deploy/samples/operatorconfig-default.yaml
kubectl get crgpreregistrationoperatorconfig default -o yaml
```

A spec change bumps `policyVersion` and triggers T9: every registration with a stale policy returns to `PENDING`.

## 6. Operate

### Logging (Rule 7)

The controller emits one JSON object per line with `correlationId`, `registration.name`, `metadata.uid`,
`metadata.generation`, `fromState`/`toState` and the Azure operation. The same `correlationId` is sent as
`x-ms-correlation-request-id` so events join to the Azure Activity Log (AL-2). Tokens, keys and connection strings
are never logged (AL-4); principal object IDs are allowed. Audit events go to `CpoPreRegAudit_CL` (design §9).

### Retries (Rule 12)

`delay(n) = random.uniform(0, min(maxBackoffSeconds, baseBackoffSeconds · 2^n))`, `Retry-After` honoured but capped,
`status.retries` persisted across restarts, `FAILED` after `maxRetries` with the last Azure error code, HTTP status,
operation and correlation ID in the condition message. A 403 `AuthorizationFailed` on the CPO identity goes to
`FAILED` immediately to avoid a retry storm.

### Everyday queries

```bash
kubectl get crgprereg -n acrme-system                               # printer columns: Domain, Home, Failover, Phase, Ready, Age
kubectl get crgprereg -n acrme-system -o json | jq -r '.items[]
  | select(([.status.conditions[]? | select(.type=="Ready" and .status=="True")] | length) == 0)
  | [.metadata.name, .status.phase] | @tsv'                          # not Ready (DR pre-flight view)
kubectl get kopfpeering crgpreregistration-controller -n acrme-system -o yaml   # which replica is active
```

## 7. Day-2 runbooks

| Situation | Steps |
|-----------|-------|
| **Stop everything now** (bad release, ARM incident) | `kubectl patch crgpreregistrationoperatorconfig default --type=merge -p '{"spec":{"preRegistration":{"enabled":false}}}'`. Existing registrations are retained; nothing is unshared. Re-enable with `true` |
| **`FAILED` with `PREREG_IDENTITY_MISCONFIG`** | Check the `id-cpo-prereg` role assignments and ABAC condition at the CRG RG and Prod subscription scope (inspect through the Azure MCP). Fix, then force a reconcile with the `capacity.acrme.io/reconcile-requested` annotation |
| **`FAILED` after retries** | Read the condition message (error code, status, correlation ID). Find the Activity Log record by correlation ID. Once the cause is gone, annotate to reset to `PENDING` |
| **`BLOCKED` VR-07 (consumer limit)** | Request the `-02` overflow CRG (design §7.9). New registrations move to ordinal 2; existing ones stay |
| **Drift (A-4)** | The controller returns the record to `PENDING` and re-converges. If drift repeats, look for out-of-band writers (AL-D1, alert A-6) |
| **`DEREGISTER_HELD`** | VMs from the Prod subscription are still associated with the CRG (RB-01). Scale down or delete DR pools, then wait for the next reconcile |
| **Upgrade CRDs** | Edit `deploy/crds`, run `pytest deploy/tests`, `kubectl diff -f deploy/crds`, `kubectl apply --dry-run=server -f deploy/crds`, then apply. Additive changes stay in `v1alpha1`; breaking changes need a new version and a conversion plan |
| **Roll back a CRD change** | `git checkout <previous-tag> -- deploy/crds && kubectl apply -f deploy/crds` |
| **Remove the feature** | Disable, export (`kubectl get crgprereg -A -o yaml > backup.yaml`), delete CRs (finalizers run deregistration), then delete the CRDs. Deleting a CRD deletes every CR of that kind |
| **Break-glass Azure change** | Use the Azure CLI commands in design Appendix A only with approval. `az capacity reservation group update --sharing-profile` replaces the whole list: always pass the full current set plus the new ID |

## 8. Azure access scope (Rule 2)

- The deployed controller, webhook and trigger controller call Azure through the **Azure SDK with Workload
  Identity**. An MCP server is a tooling interface, not a production runtime dependency.
- Engineers and AI agents doing live investigation, verification or one-off changes use the **Azure MCP server
  only**, so every interactive call goes through one audited path.

## 9. Rule 1 note

The CRD is the primary interface. The REST wrapper exists only for callers with no network path or credentials for
the management cluster API server (design §6.2); it adds no behaviour of its own.
