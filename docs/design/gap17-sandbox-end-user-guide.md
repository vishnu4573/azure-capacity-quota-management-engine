# GAP-17 sandbox test suite: End-User Guide

This guide covers running the GAP-17 test suite against a **sandbox** Azure subscription. One command
creates the prerequisites, runs every test tier, writes a report with evidence, and deletes everything it
created. Each phase can also be run on its own.

The Maintainer's Guide covers internals, dependencies and day-2 runbooks:
[gap17-sandbox-maintainer-guide.md](gap17-sandbox-maintainer-guide.md).

> **Warning: this suite creates billable Azure resources.** A capacity reservation is billed at the
> pay-as-you-go rate of its VM size from creation until deletion, whether or not a VM uses it. With the
> defaults (`Standard_D2s_v5` × 1) a normal run lasts minutes, so the cost is small. `create_aks = true`
> also creates an AKS cluster with two node pools, which is slower and costs more. Run it in a **sandbox**
> subscription only, never in a production subscription.

## 1. What the suite does

```
 bootstrap ──► test ──► teardown ──► report
 (create)     (3 tiers)  (always runs     (report.md / .html,
                          in `all`)        results.json, SHA256SUMS)
```

| Phase | What happens | Output in the run directory |
|---|---|---|
| **bootstrap** | Registers `Microsoft.Compute` if needed. Creates the capacity resource group, a shared-pool CRG (`crg-shared-<run>`), a capacity reservation, CRG sharing to the consumer subscription, two user-assigned identities (cluster UAMI, CPO identity), the three design §6.3 custom roles, the OQ-02 Contributor assignment, and the OQ-03 ABAC-conditioned assignment probe. Optionally creates AKS with a CRG-associated node pool. Creates a kind cluster with the ACRME CRDs and RBAC. | `state.json`, `env.sh`, `env.json`, `evidence/azure/*.json`, `evidence/kubernetes/*.txt` |
| **test** | Runs `offline`, then `integration` (kind), then `azure_live` (sandbox) with pytest, using the identifiers bootstrap produced. | `tests/<tier>.junit.xml`, `tests/<tier>.log` |
| **teardown** | Deletes every resource in the run ledger in reverse dependency order. Re-reads each one first to check ownership, and verifies each delete. | `teardown.json` |
| **report** | Writes a per-open-question verdict, tier results, a resource table, the teardown outcome, and an evidence index with SHA-256 hashes. | `report.md`, `report.html`, `results.json`, `SHA256SUMS`, `logs.jsonl` |

The suite answers the design §13 open questions that need a real environment:

| OQ | Question | Answered by |
|---|---|---|
| OQ-01 | Does ARM return and honour an ETag / `If-Match` on a CRG PUT? | `azure_live` tests, plus the raw CRG GET headers captured during bootstrap |
| OQ-02 | Is Contributor enough for the cluster UAMI to associate a node pool with a CRG? | `azure_live` tests; full proof only with `create_aks = true` |
| OQ-03 | Is an ABAC "constrain roles" condition accepted for the CPO identity? | bootstrap probe (records the real error code if it is rejected) plus `azure_live` tests |
| OQ-04 | Does the CRD reject an empty `principalId` server-side? | `integration` tier on kind |
| OQ-06 | 2-region geos and ME cross-geo DR | `offline` tier only (no live dimension) |

## 2. Prerequisites

### 2.1 Workstation or CI runner

| Need | Why | Check |
|---|---|---|
| Python 3.11 or later | the suite and the tests | `python3 --version` |
| `pip install -r requirements-sandbox.txt` | pytest plus the Azure SDK (`azure-identity`, `azure-core`, `azure-mgmt-*`) | `python3 -c "import azure.identity"` |
| Docker running | kind runs Kubernetes in a container | `docker info` |
| `kind` v0.33.0 and `kubectl` v1.35.8 | integration tier | `kind version`, or set `install_tools = true` (Linux only, SHA-256 verified download) |
| Azure sign-in | `DefaultAzureCredential`: `az login` on a workstation, Workload Identity (OIDC) in CI | `az account show` |

To skip Kubernetes entirely, set `[kubernetes] enabled = false`. The integration tier is then reported as
skipped and OQ-04 stays INCONCLUSIVE.

### 2.2 Azure permissions for the identity that runs the suite

> **No subscriptions yet?** Run the landing-zone script first: it creates (or adopts) the provider and
> consumer subscriptions, registers resource providers, grants the roles below and writes `sandbox.toml`.
> See the [Sandbox landing zone: End-User Guide](gap17-sandbox-landing-zone-end-user-guide.md).

| Scope | Minimum | Used for |
|---|---|---|
| Provider (capacity) subscription | **Owner**, or Contributor + **User Access Administrator** | resource group, CRG, reservation, identities; custom role definitions (subscription-level object, assignable only to the run's resource group); role assignments; provider registration |
| Consumer subscription (if set) | `Microsoft.Compute/capacityReservationGroups/share/action` (Owner covers it) | CRG sharing |
| Consumer subscription with `create_aks = true` | Contributor, plus Managed Identity Operator on the cluster UAMI | AKS cluster and node pool |

The suite never asks for or stores a secret. The config file holds identifiers only.

### 2.3 Quota

The provider subscription needs vCPU quota for `capacity` × the vCPUs of `sku` in `location` (and `zone`).
A quota error stops bootstrap at the `capacity-reservation` step. The resources already created are then
deleted by teardown (see §6).

## 3. Configure

```bash
cp deploy/sandbox/sandbox.example.toml deploy/sandbox/sandbox.toml   # git-ignored
$EDITOR deploy/sandbox/sandbox.toml
```

| Key | Default | Meaning |
|---|---|---|
| `sandbox.run_prefix` | `sbx` | 2–6 lowercase characters. Run ID = `<prefix><yymmddHHMM><4 hex>` |
| `sandbox.ttl_hours` | `8` | written to the `expires-at` tag. `sweep` without `--run-id` removes expired runs only |
| `sandbox.runs_dir` | `.sandbox-runs` | one new directory per run, never reused |
| `azure.provider_subscription_id` | — (required) | sandbox platform-capacity subscription |
| `azure.consumer_subscription_id` | empty | sandbox consumer subscription. Empty means no sharing step. Must differ from the provider subscription |
| `azure.location` | — (required) | any region with quota. Regions are not tied to an environment |
| `azure.zone` | empty | `1`, `2` or `3` for a zonal reservation. Empty means regional |
| `azure.sku` / `azure.capacity` | `Standard_D2s_v5` / `1` | reservation size. Capacity is limited to 1–10 |
| `azure.allow_writes` | `true` | OQ-01 also sends a stale `If-Match` (a tags-only update, expects 412) |
| `azure.probe_abac` | `true` | OQ-03 tries the ABAC-conditioned assignment first |
| `azure.create_aks` | `false` | OQ-02 end-to-end: AKS plus a CRG-associated node pool. **Slow and more expensive** |
| `azure.poll_timeout_seconds` | `1800` | per-resource long-running-operation timeout (60–7200) |
| `kubernetes.enabled` | `true` | create a kind cluster for the integration tier |
| `kubernetes.node_image` | `kindest/node:v1.35.8@sha256:…` | must be digest-pinned |
| `kubernetes.install_tools` | `false` | download pinned kind and kubectl into `<runs_dir>/.tools` if they are missing |
| `retry.*` | `2` / `60` / `6` | bounded exponential backoff with full jitter on 408, 429, 5xx and transport errors |

Every value is validated before anything runs. A bad value exits with code 2 and names the key.

## 4. Run

### 4.1 Whole suite (recommended)

```bash
az login                                         # or Workload Identity in CI
deploy/sandbox/sandbox-suite.sh --dry-run        # print the full plan; no Azure or process calls
deploy/sandbox/sandbox-suite.sh                  # bootstrap -> test -> teardown -> report
```

Options (all wrappers forward their arguments):

| Option | Effect |
|---|---|
| `--tiers offline,integration,azure_live` | run a subset (comma list) |
| `--run-id sbxmytest01` | explicit run ID (6–24 lowercase letters/digits). It must not exist yet |
| `--keep` | **skip teardown** to inspect resources. You must clean up yourself (§4.2) |
| `--dry-run` | print the plan with request bodies and API versions; creates nothing |

Use another config file with `SANDBOX_CONFIG=path/to/file.toml`, and another interpreter with
`PYTHON=/path/to/python`.

Without the wrappers: `PYTHONPATH=tools python -m gap17_sandbox all --config deploy/sandbox/sandbox.toml`.

### 4.2 Phase by phase

```bash
deploy/sandbox/sandbox-bootstrap.sh                          # prints the run directory
RUN=.sandbox-runs/sbx2612101030ab12
source $RUN/env.sh                                           # optional: run tests by hand with the same IDs
deploy/sandbox/sandbox-run-tests.sh $RUN                     # tests + report (--tiers ... allowed)
deploy/sandbox/sandbox-cleanup.sh $RUN --dry-run             # list what would be deleted
deploy/sandbox/sandbox-cleanup.sh $RUN                       # delete, then refresh the report
```

`env.sh` holds identifiers only (`ACRME_LIVE_*`, `KUBECONFIG`), the same contract as
[deploy/tests/gap17/README.md](../../deploy/tests/gap17/README.md).

### 4.3 Clean up leftovers (lost run directory, killed CI job)

```bash
deploy/sandbox/sandbox-cleanup.sh --sweep --dry-run                    # expired runs, read-only
deploy/sandbox/sandbox-cleanup.sh --sweep                              # delete expired runs
deploy/sandbox/sandbox-cleanup.sh --sweep --run-id sbx2612101030ab12   # one run, expired or not
deploy/sandbox/sandbox-cleanup.sh --sweep --include-unexpired          # every suite run (careful)
```

Sweep finds resource groups tagged `acrme-sandbox=gap17` in both subscriptions. In each one it deletes
AKS, unshares and deletes CRGs and reservations, deletes the role assignments and custom roles that carry
the run marker, and deletes the resource group. It also deletes kind clusters named `acrme-<prefix>…`.

## 5. What to expect

### 5.1 Console and timing

Each step writes one JSON line to stderr, such as `bootstrap.step.start`, `resource.created`,
`arm.retry` or `teardown.item`. Every line carries `run_id` and a `correlation_id`. The same lines go to
`<run>/logs.jsonl`. Secrets, tokens, SAS signatures and similar values are redacted.

Typical durations (estimates; they depend on the region and load):

| Step | Typical |
|---|---|
| resource group, CRG, identities, roles | seconds each |
| capacity reservation | about 1–5 min |
| role-assignment retries while a new identity replicates | up to about 1 min |
| kind cluster and CRDs | about 1–2 min |
| test tiers | offline under 1 min; live a few minutes |
| AKS (`create_aks = true`) | about 20–40 min to create, about 10 min to delete |
| teardown | about 2–10 min (the reservation delete dominates) |

### 5.2 Run directory

```
.sandbox-runs/<run-id>/
├── state.json            ledger of everything created (written before each create)
├── env.sh / env.json     ACRME_LIVE_* identifiers for the live tiers
├── kubeconfig            kind admin config (deleted with the cluster; never hashed)
├── evidence/
│   ├── azure/NN-<kind>-<name>.json    redacted ARM responses: body + ETag / x-ms-request-id / date
│   ├── azure/oq03-abac-probe.json     ABAC accepted or rejected, error code, request ID
│   └── kubernetes/*.txt               kind create, apply output, CRDs, api-resources, server dry-run
├── tests/<tier>.junit.xml, <tier>.log
├── teardown.json         one line per resource: deleted | already-gone | unshared | failed | refused
├── results.json          machine-readable summary
├── report.md / report.html
├── logs.jsonl
└── SHA256SUMS            written last; `sha256sum -c SHA256SUMS` proves nothing changed afterwards
```

### 5.3 Reading the report

| Verdict | Meaning | Action |
|---|---|---|
| **ANSWERED** | the live tier for this OQ ran and passed. Read the "Evidence" column for the actual answer (e.g. the ETag value, the ABAC result) | record the answer in the design's OQ table |
| **FAILED** | at least one test for this OQ failed or errored | open `tests/<tier>.log` and the failing-tests table |
| **INCONCLUSIVE** | the tier that answers it was skipped or collected nothing (e.g. kind disabled, SDK missing) | fix the prerequisite and re-run |
| **OFFLINE-ONLY** | OQ-06 has no live dimension; offline tests passed | none |

**OQ-03:** if the probe shows `accepted=False code=<X>`, the bootstrap fell back to an unconditioned
assignment, which is the design's documented fallback. `<X>` is the real error code to put in the design
in place of the assumed `AuthorizationConditionNotSupported`.

**OQ-02:** without `create_aks`, only the role assignment is proven. With it, the "AKS node pool
association" evidence shows whether Contributor was enough (`associated=True`), or the exact error code.

### 5.4 Exit codes

| Code | Meaning | What to do |
|---|---|---|
| 0 | all requested tiers passed (skipped tiers count as passed) and teardown was complete | — |
| 1 | unexpected error or interruption (Ctrl-C or SIGTERM still runs teardown in `all`) | read `logs.jsonl` |
| 2 | configuration or validation error, or the run directory already exists | fix the named key |
| 3 | an Azure or Kubernetes operation failed after retries, or a safety refusal | see §7 |
| 4 | one or more tests failed | see the report |
| 5 | **teardown incomplete: resources may still be billing** | re-run cleanup on the run directory, then sweep (§4.3) |

## 6. Cleanup guarantees

* `all` always runs teardown in a `finally` block, after a bootstrap failure, a test failure, Ctrl-C or
  a CI cancellation (SIGTERM). The only exception is `--keep`.
* Every resource is written to `state.json` **before** it is created, so a crash at any point leaves a
  complete list.
* Only resources this run created are deleted. Each one is re-read before deletion and must still carry
  the run's tags. Role assignments and role definitions cannot be tagged, so they must carry the
  `acrme-sandbox gap17 run=<id>` marker, and role names must start with `ACRME-SBX-<id>-`. Anything
  else is reported as `refused` and left alone.
* Every delete is verified (a GET must return 404). A failure does not stop the remaining deletes. Exit
  code 5 lists what is left.
* Not undone: the `Microsoft.Compute` provider registration. It is subscription-wide, free, and
  other workloads may rely on it.
* Teardown and sweep are idempotent: running them again only reports `already-gone`.

## 7. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| exit 3 at `capacity-reservation` with a quota error | not enough vCPU quota for the SKU in the region or zone | request quota, or change `sku`, `location` or `zone` |
| `SafetyError … not tagged for run` | a resource with the deterministic name exists and was not created by this run | use a new run ID; investigate the existing resource |
| `PrincipalNotFound` retries in the log | new identity not yet replicated in Entra ID | expected; retried with backoff |
| `RoleAssignmentExists` | same assignment GUID already present | treated as success (idempotent) |
| `AuthorizationFailed` or `LinkedAuthorizationFailed` | missing role from §2.2 (often share/action in the consumer subscription) | grant the role, re-run |
| OQ-03 `accepted=False` | ABAC condition rejected for this role or scope | a finding, not a failure; see §5.3 |
| `docker daemon not reachable` / `kind not found` | Docker stopped or tools missing | start Docker, or set `install_tools = true` |
| `azure_live` tests all skipped | Azure SDK not installed (`preflight.sdk_missing` warning) | `pip install -r requirements-sandbox.txt` |
| exit 5 | a delete timed out or was refused | re-run cleanup; check `teardown.json` |

## 8. CI usage

Run it in a manual or scheduled sandbox job that authenticates with **Workload Identity federation
(OIDC)**. `DefaultAzureCredential` picks up `AZURE_CLIENT_ID`, `AZURE_TENANT_ID` and
`AZURE_FEDERATED_TOKEN_FILE` with no secret. Grant the federated identity only the roles in §2.2 on the
sandbox subscriptions.

```yaml
# sketch: GitHub Actions job (see the Maintainer's Guide for the full job)
permissions: { id-token: write, contents: read }
steps:
  - uses: actions/checkout@v4
  - uses: azure/login@v2
    with: { client-id: ${{ vars.SBX_CLIENT_ID }}, tenant-id: ${{ vars.SBX_TENANT_ID }}, allow-no-subscriptions: true }
  - run: pip install -r requirements-sandbox.txt
  - run: deploy/sandbox/sandbox-suite.sh
    env: { SANDBOX_CONFIG: deploy/sandbox/ci.toml }
  - if: always()
    uses: actions/upload-artifact@v4
    with: { name: gap17-sandbox, path: .sandbox-runs/ }
```

Add a scheduled `sandbox-cleanup.sh --sweep` job as a safety net for cancelled runs.

## 9. Scope notes

* **Binding rule 2 (Azure MCP):** engineers and agents run their own live Azure checks through the
  Azure MCP server. This suite is CI and runtime-style automation. It authenticates with
  `DefaultAzureCredential` (Workload Identity in CI) through the Azure SDK, because an MCP server is not
  a runtime dependency.
* **Binding rule 1 (CRD-first):** the sandbox Azure resources are created through ARM REST calls, not
  Azure Service Operator CRDs, for technical reasons. Running ASO on a throw-away kind cluster would need
  a credential Secret, and the OQ-01 test needs the raw `ETag` header, which ASO does not expose. The
  ACRME CRDs themselves are applied CRD-first (server-side apply) to kind. See the Maintainer's Guide.
* Prod and NonProd CRGs stay separate (ENV-003). The sandbox CRG is a single shared-pool CRG
  (`crg-type=shared`) in a sandbox subscription. It does not model a fixed DR percentage, and its region
  is chosen freely.
