# GAP-17 test suite (CPO `CRGPreRegistration` controller)

Tests for design `docs/design/gap17_cpo_drfloor_preregistration_design.md` (v0.4). They cover the open questions
OQ-01 to OQ-04 and OQ-06, the §5.1 state machine, the §7.5 retry rules and invariants INV-1, INV-3 and INV-4.

The kopf controller is not in the repository yet, so the suite tests a **reference model** in `model/`. The
model is plain Python. It reaches Azure only through `Protocol` ports (`CrgClient`, `RoleAssignmentClient`,
`AssociationProbe`, ...), which the tests fill with in-memory fakes (`fakes.py`). When the controller lands, its
handlers should call the same ports, and these tests become its contract tests.

## End-user guide

### Run

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt

# Offline suite: no network, no credentials (the default)
pytest deploy/tests/gap17/ -v --tb=short -m "not integration and not azure_live"

# Whole repo suite, the same command CI uses
pytest -q deploy/tests tools/tests
```

### Test tiers

| Marker | Needs | Enable with | Default |
|--------|-------|-------------|---------|
| *(none)* | nothing; Azure SDK modules are replaced by `MagicMock` | — | runs |
| `integration` | a Kubernetes API server with the CRDs installed and `kubectl` on `PATH` | `--integration` | skipped |
| `azure_live` | Azure credentials (Workload Identity / `DefaultAzureCredential`) and a sandbox | `--azure-live` | skipped |

The markers are registered in the root `pyproject.toml` (`--strict-markers` catches typos). The flags are
defined in `deploy/tests/conftest.py`.

### Live (sandbox) runs

The `azure_live` tests are **read-only by default**. They need IDs only, never secrets:

| Variable | Used by | Purpose |
|----------|---------|---------|
| `ACRME_LIVE_SUBSCRIPTION_ID` | all | sandbox platform-capacity subscription |
| `ACRME_LIVE_CRG_ID` | all | full ARM ID of a sandbox shared-pool CRG |
| `ACRME_LIVE_CLUSTER_UAMI_PRINCIPAL_ID` | OQ-02 | DR-standby cluster UAMI |
| `ACRME_LIVE_CPO_PRINCIPAL_ID` | OQ-03 | `id-cpo-prereg` |
| `ACRME_LIVE_ALLOW_WRITES=1` | OQ-01 | also send a stale `If-Match` (expects 412). The update is tags-only |

```bash
export ACRME_LIVE_SUBSCRIPTION_ID=<sandbox-sub> ACRME_LIVE_CRG_ID=/subscriptions/.../capacityReservationGroups/<crg>
pytest deploy/tests/gap17 -m azure_live --azure-live -s   # -s prints the "OQ-0x result:" lines
```

Scope (binding rule 2): engineers and agents run live Azure checks through the Azure MCP server. These
skeletons are for a sandbox CI job that authenticates with Workload Identity.

To create the prerequisites, run every tier, build an evidence report and clean up in one command, use
`deploy/sandbox/sandbox-suite.sh`. See the
[sandbox suite End-User Guide](../../../docs/design/gap17-sandbox-end-user-guide.md) and the
[Maintainer's Guide](../../../docs/design/gap17-sandbox-maintainer-guide.md).

### What each file answers

| File | Question | Offline | Live |
|------|----------|---------|------|
| `test_oq01_etag.py` | OQ-01: does ARM return and honour `ETag` / `If-Match` on CRG PUT? | ETag stored in `status.observedCrgRevision` and sent as `If-Match`; no ETag → lease + read-back; 412 → `RETRY_BACKOFF`, re-read, retry with the new ETag | GET headers; optional stale `If-Match` |
| `test_oq02_uami_role.py` | OQ-02: Contributor vs `CRG-AKS-Associate` for the cluster UAMI | Contributor at the capacity-RG scope; custom role resolved and accepted when the probe passes; 403 `LinkedAuthorizationFailed` → `BLOCKED` / `InsufficientUamiRole` + Sev-2, never escalates to Contributor | role of the UAMI on the capacity RG |
| `test_oq03_abac.py` | OQ-03: ABAC-constrained delegation | condition + `conditionVersion "2.0"` accepted; `AuthorizationConditionNotSupported` → `abac_enabled=False`, retry without condition, WARNING with PIM text, `ConfigurationWarning`; `InvalidCondition` is not swallowed | condition on `id-cpo-prereg` assignments |
| `test_oq04_identity.py` | OQ-04: shared vs per-domain deployment identity | two identities → two assignments; one shared → one; empty `principalId` rejected (webhook + CRD `minLength: 1`); same principal across `wms` / `execml` → `SharedIdentityWarning`, not an error | `integration`: `kubectl apply --dry-run=server` rejects an empty `principalId` |
| `test_oq06_geo.py` | OQ-06: 2-region geos, ME cross-geo DR | failover ≠ home accepted; equal → VR-04; `uaenorth → switzerlandnorth` logs `CrossGeoRegistration` (INFO) and sets `DataResidencyApprovalRequired=True` without blocking; every 2-region catalogue geo is a standard registration; RG = `rg-capacity-{geo}-{failoverRegion}`, wrong geo → VR-02 | — |
| `test_state_machine.py` | §5.1 | every transition in the table (explicit list, checked for equality with the model), CRD phase enum, `RETRY_DUE` resumes the failed step, illegal transitions raise, 429 paths | — |
| `test_backoff.py` | §7.4 / §7.5 | `random.uniform(0, min(maxBackoffSeconds, base·2^n))` per attempt; `Retry-After` wins, capped; `maxRetries` → `FAILED` + Sev-2 `PREREG_FAILED` with code/status/operation/correlation ID; 403 on the CPO identity fails at once; 412 counted separately until `maxEtagConflicts` | — |
| `test_invariants.py` | INV-1, INV-3, INV-4 | removal refused outside `DEREGISTERING` (all 14 other phases), GR-2; `INCIDENT_HOLD` freezes writes but allows verify, break-glass and other regions unaffected; no write without the lease; busy lease → requeue; 6 concurrent registrations never overlap and lose no update | — |

## Maintainer's guide

### Layout

```
deploy/tests/conftest.py   --integration / --azure-live, skip logic, cost-model/src on sys.path
deploy/tests/gap17/
  conftest.py              fixtures: azure_mock (autouse offline), valid_spec, valid_cr, crg_response_factory,
                           crd_version_schema, harness / harness_factory, registration, live_env
  helpers.py               constants (placeholder GUIDs), make_spec / make_cr, Harness, log_events, phase_of
  fakes.py                 FakeCrgClient (ETag/If-Match, 412 injection, in-flight counter), FakeRoleAssignmentClient,
                           FakeResolver, RecordingAlerts, StaticAcrme, FakeProbe, RecordingRng
  model/                   reference model: phases, backoff, arm, lease, sharing, rbac, geo, admission, fleet,
                           reconciler, logs (JSON lines with correlation IDs, secret redaction)
```

### Dependencies

`requirements-dev.txt` (pytest, PyYAML, jsonschema, ruff, mypy; bounded versions). The region catalogue comes
from `cost-model/src/acrme_cost_model/catalogue.py`, which `deploy/tests/conftest.py` puts on `sys.path`, so the
cost-model package does not have to be installed. Live tests also need `azure-identity`,
`azure-mgmt-compute` and `azure-mgmt-authorization`; they are skipped through `pytest.importorskip` when absent.

### Quality gates (same as `ci/github-actions-ci.yml`)

```bash
ruff check deploy tools && ruff format --check deploy tools
mypy --strict --ignore-missing-imports deploy/tests tools
pytest -q deploy/tests tools/tests
```

### Keeping the suite in sync with the design

- **State table.** `test_state_machine.EXPECTED` is the explicit copy of §5.1. Change the design, the model's
  `TRANSITIONS` and `EXPECTED` together; `test_table_is_complete_and_matches_model` fails on drift.
- **Phase enum.** Must equal the CRD `status.phase` enum (tested).
- **Condition types.** `status()` output is validated against the CRD status schema. A new condition type
  must be added to the CRD enum first (v0.4 added `DataResidencyApprovalRequired` and `SharedIdentityWarning`).
- **Retry defaults.** `RetryPolicy` defaults mirror §7.5 / §10 (`15 s`, `900 s`, `8`, `maxEtagConflicts 5`).

### Assumptions and findings to confirm

1. **ABAC error code.** `AuthorizationConditionNotSupported` is an assumption, not found in Microsoft Learn.
   The OQ-03 live check must confirm the real code; then update `model/rbac.ABAC_UNSUPPORTED_CODES`.
2. **US residency.** The catalogue splits `US` / `US3` for DR pairing; the model treats both as one
   data-residency boundary with the `us` token (matches `rg-capacity-us-centralus` in the design).
3. **Saudi Arabia.** `saudiarabiacentral` is not in the catalogue, so OQ-06 uses `uaenorth`. An uncatalogued
   home region is BLOCKED by VR-02 in the model; decide whether home regions need their own catalogue entry.
4. **Lease must be non-reentrant (finding).** The INV-4 concurrency test failed with a holder-reentrant lease:
   two workers with the same holder identity (two kopf handlers in one pod) overlapped on one CRG. The
   controller needs an in-process per-CRG lock in addition to the `coordination.k8s.io` Lease.
5. **Break-glass annotation.** T10 reuses `capacity.acrme.io/reconcile-requested` in the model; confirm the
   final annotation name with the design owners.

### Day-2

- A flaky INV-4 run points at a real race in the code under test, not at timing. Do not add retries to the test.
- To answer an OQ in R1: run the live tier against the sandbox with `-s`, paste the `OQ-0x result:` lines into
  design §13, then close the OQ in the change log.
