# deploy/ — GAP-17 Kubernetes manifests

The CRD-first (Rule 1) interface for GAP-17 CPO pre-registration
([design doc §6.1](../docs/design/gap17_cpo_drfloor_preregistration_design.md)).

| Path | Contents |
|------|----------|
| `crds/crgpreregistrations.capacity.acrme.io.yaml` | Namespaced `CRGPreRegistration` (`capacity.acrme.io/v1alpha1`) with status subresource, printer columns, OpenAPI patterns and CEL rules |
| `crds/crgpreregistrationoperatorconfigs.capacity.acrme.io.yaml` | Cluster-scoped singleton `CRGPreRegistrationOperatorConfig` (`default`) holding all §10 settings with defaults |
| `kopf/kopfpeering-crd.yaml` | `KopfPeering` CRD and the `crgpreregistration-controller` peering object (replica coordination for the Python kopf controller) |
| `rbac/` | Namespace, ServiceAccounts, least-privilege Roles/ClusterRoles and SA bindings implementing the §6.1 "who may write what" table |
| `samples/` | One `shared` and one `drfloor` registration plus the default operator config |
| `tests/` | Offline admission emulation (defaults, OpenAPI schema, CEL rules) and static manifest checks |

## Requirements

- Kubernetes **1.29 or later**, because the CRDs use `x-kubernetes-validations` (CEL), which went GA in 1.29.
  Every AKS minor in standard support in December 2026 (1.35–1.37) meets this.
- `kubectl` 1.29 or later, and `envsubst` to render the Workload Identity client ID.

## Apply (idempotent; preview first)

```bash
export CPO_CONTROLLER_UAMI_CLIENT_ID=<client-id-of-the-controller-UAMI>   # an identifier, not a secret

# 1. Preview: the server validates everything and persists nothing
kubectl apply --dry-run=server -f deploy/crds -f deploy/kopf
envsubst < deploy/rbac/namespace-and-serviceaccounts.yaml | kubectl apply --dry-run=server -f -
kubectl apply --dry-run=server -f deploy/rbac/roles.yaml -f deploy/rbac/bindings.yaml
kubectl diff -f deploy/crds                    # what changes on an existing cluster

# 2. Apply. Re-running is safe; kubectl apply converges to the same state.
kubectl apply -f deploy/crds
kubectl wait --for=condition=Established crd/crgpreregistrations.capacity.acrme.io \
  crd/crgpreregistrationoperatorconfigs.capacity.acrme.io crd/kopfpeerings.kopf.dev --timeout=60s
envsubst < deploy/rbac/namespace-and-serviceaccounts.yaml | kubectl apply -f -
kubectl apply -f deploy/kopf -f deploy/rbac/roles.yaml -f deploy/rbac/bindings.yaml
kubectl apply -f deploy/samples/operatorconfig-default.yaml
```

The server-side dry run is the authoritative check (Rule 10). The offline tests below emulate it, but they do
not replace it. **The server-side dry run has not been run against a live cluster from this repository yet**,
because no cluster was available when these manifests were written.

## Rollback

| Situation | Action |
|-----------|--------|
| Stop all reconciliation, keep data | `kubectl patch crgpreregistrationoperatorconfig default --type=merge -p '{"spec":{"preRegistration":{"enabled":false}}}'` |
| Revert a CRD schema change | `git checkout <previous-tag> -- deploy/crds && kubectl apply -f deploy/crds`. Stored objects stay readable because the version stays `v1alpha1`. |
| Remove the feature entirely | Disable as above, then delete the CRs, then the CRDs. **Deleting a CRD deletes every CR of that kind**, so export them first with `kubectl get crgprereg -A -o yaml > backup.yaml`. |

## Verify offline

```bash
pip install -r requirements-dev.txt
pytest -q deploy/tests
ruff check deploy && ruff format --check deploy
mypy --strict --ignore-missing-imports deploy/tests
```

For usage, see the [GAP-17 End-User Guide](../docs/design/gap17-end-user-guide.md). For operations, see the
[GAP-17 Maintainer's Guide](../docs/design/gap17-maintainer-guide.md).
