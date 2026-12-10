# GAP-17 sandbox test suite: Maintainer's Guide

This guide covers building, changing, operating and troubleshooting the sandbox suite in
`tools/gap17_sandbox/`. For how to run it and read its output, see the
[End-User Guide](gap17-sandbox-end-user-guide.md).

## 1. Layout

| Path | Responsibility |
|---|---|
| `tools/gap17_sandbox/cli.py` | argparse subcommands (`bootstrap`, `test`, `report`, `teardown`, `sweep`, `all`), exit codes, SIGTERM-to-teardown |
| `config.py` | TOML parsing and validation into frozen dataclasses; run-ID generation |
| `context.py` | per-run `Context`: config, ledger, logger, lazy ARM client, process runner, evidence writer |
| `state.py` | `RunState` ledger (`state.json`, atomic writes); `create_run_dir` (never reuses a directory) |
| `resources.py` | API versions, names, tags, ownership check, request bodies, custom-role actions (design §6.3) |
| `arm.py` | `ArmClient` (retry, long-running-operation polling, verified delete); `AzureCoreTransport` (azure-core plus `DefaultAzureCredential`) |
| `retry.py` | bounded exponential backoff with full jitter; `Retry-After` parsing |
| `bootstrap.py` | ordered, idempotent `Step`s; OQ-01 and OQ-03 probes; `env.sh` / `env.json` |
| `kube.py` | pinned kind and kubectl (SHA-256 verified install), `KindCluster`, Docker preflight |
| `tiers.py` | pytest command per tier, environment, JUnit parsing, `OQ-0x result:` capture |
| `report.py` | OQ verdicts, Markdown and HTML report, `results.json`, `SHA256SUMS` |
| `teardown.py` | ledger teardown in reverse order; tag-based sweep |
| `logs.py` / `errors.py` | JSON-lines logger with run and correlation IDs and redaction; exception types mapped to exit codes |
| `deploy/sandbox/*.sh` | thin bash wrappers (`set -euo pipefail`, `PYTHONPATH=tools`) |
| `deploy/sandbox/sandbox.example.toml` | documented config template (the real `sandbox.toml` is git-ignored) |
| `tools/tests/test_gap17_sandbox.py`, `sandbox_fakes.py` | offline tests with an in-memory ARM and a fake process runner |

## 2. Design decisions

1. **Ledger first.** Every resource is recorded in `state.json` *before* its create call, and the file is
   replaced atomically (`os.replace`). Teardown therefore works after a crash at any point, including a
   crash between "PUT accepted" and "PUT finished".
2. **Ownership checked twice.** Bootstrap refuses to adopt a resource without the run tag (`SafetyError`).
   Teardown re-reads each resource and refuses one that has lost its tag or marker. Role assignments and
   definitions cannot carry tags, so they carry the marker `acrme-sandbox gap17 run=<id>` in
   `description`, and role names start with `ACRME-SBX-<id>-`.
3. **Deterministic names and GUIDs** (`uuid5` over run ID + purpose). A re-run with the same run ID
   reaches the same resources, so every PUT is idempotent and `RoleAssignmentExists` counts as success.
4. **Unique run directories.** `create_run_dir` uses `mkdir(exist_ok=False)`, so earlier evidence is
   never overwritten.
5. **Teardown never stops early.** Each item is attempted. The command exits 5 if anything remains. The
   `Microsoft.Compute` registration is never undone.
6. **Dry runs touch nothing.** `Context.arm` is created lazily, so `--dry-run` never builds a credential,
   never opens a socket, and never creates a run directory. A unit test enforces this.
7. **SHA256SUMS is the last write.** The log line announcing the report is written *before* hashing, so
   `sha256sum -c` passes. `kubeconfig` (which holds a client key) is excluded and deleted with the cluster.

### 2.1 Binding rule 1 (CRD-first): why ARM REST is used here

The ACRME CRDs and RBAC are applied to kind with `kubectl apply --server-side`, which is CRD-first. The
sandbox **Azure** resources are created with ARM REST calls, not Azure Service Operator (ASO) CRDs. The
technical reasons:

* ASO on a throw-away kind cluster has no Workload Identity issuer. It would need a client secret or
  certificate stored as a Kubernetes Secret, which binding rule 8 forbids.
* OQ-01 must observe the raw ARM `ETag` response header and `If-Match` behaviour. ASO reconciles
  resources and does not expose those headers.
* Teardown must verify deletion synchronously and report it per resource. ASO deletes asynchronously
  through finalizers.

On a persistent sandbox AKS cluster with Workload Identity, ASO v2 CRDs are the future CRD-first path for
the long-lived prerequisites.

### 2.2 Binding rule 2 (Azure MCP) scope

This suite is automation for CI or an engineer's shell, so it uses the Azure SDK (`azure-core` pipeline
plus `DefaultAzureCredential`). It does not use the Azure MCP server, because an MCP server is not a
runtime dependency. Interactive live investigations by engineers and agents still go through the Azure
MCP server.

## 3. API versions (grounded in Microsoft Learn)

| Constant | Version | Used for | Reference |
|---|---|---|---|
| `API_RESOURCES` | `2021-04-01` | resource groups (create, list with tag `$filter`), provider register | [Resource Groups - Create Or Update](https://learn.microsoft.com/rest/api/resources/resource-groups/create-or-update?view=rest-resources-2021-04-01), [Providers - Register](https://learn.microsoft.com/rest/api/resources/providers/register?view=rest-resources-2021-04-01) |
| `API_COMPUTE` | `2024-03-01` | capacity reservation groups (`sharingProfile.subscriptionIds[].id`), capacity reservations | [Capacity Reservation Groups - Create Or Update](https://learn.microsoft.com/rest/api/compute/capacity-reservation-groups/create-or-update?view=rest-compute-2024-03-01) |
| `API_MSI` | `2024-11-30` | user-assigned identities | [User Assigned Identities - Create Or Update](https://learn.microsoft.com/rest/api/managedidentity/user-assigned-identities/create-or-update?view=rest-managedidentity-2024-11-30) |
| `API_AUTHZ` | `2022-04-01` | role definitions; role assignments (`principalType`, `description`, `condition`, `conditionVersion: "2.0"`) | [Role Assignments - Create](https://learn.microsoft.com/rest/api/authorization/role-assignments/create?view=rest-authorization-2022-04-01), [Role Definitions - Create Or Update](https://learn.microsoft.com/rest/api/authorization/role-definitions/create-or-update?view=rest-authorization-2022-04-01) |
| `API_AKS` | `2024-09-01` | managed clusters, agent pools (`properties.capacityReservationGroupID`) | [Agent Pools - Create Or Update](https://learn.microsoft.com/rest/api/aks/agent-pools/create-or-update?view=rest-aks-2024-09-01) |

The ABAC condition follows the Microsoft Learn "constrain roles" delegation example
(`Microsoft.Authorization/roleAssignments:RoleDefinitionId` with `ForAnyOfAnyValues:GuidEquals`).

To bump a version: change the constant in `resources.py`, check the request and response shapes on the
matching Learn page, update this table, run the offline tests, then do one real sandbox run.

## 4. Dependencies

| File | Content |
|---|---|
| `requirements-dev.txt` | pytest, ruff, mypy, PyYAML (offline tiers and quality gates) |
| `requirements-sandbox.txt` | `-r requirements-dev.txt` plus `azure-identity>=1.27,<2`, `azure-core>=1.41,<2`, `azure-mgmt-core>=1.6,<2`, `azure-mgmt-compute>=39,<40`, `azure-mgmt-authorization>=4,<5` |
| `kube.py` | kind `v0.33.0` and kubectl `v1.35.8` with SHA-256 per `amd64` / `arm64`; node image `kindest/node:v1.35.8@sha256:07b2…c0` |

The suite itself imports only the standard library at module import time. `azure-core` and
`azure-identity` are imported lazily inside `AzureCoreTransport`. The `azure-mgmt-*` packages are needed
by the `azure_live` tests, not by the suite.

### 4.1 Bumping kind or kubectl

1. Pick versions from the kind release notes, which list the node image digest for each Kubernetes
   version.
2. Update `KIND_VERSION`, `KUBECTL_VERSION` and `_SHA256` in `kube.py` using the official `.sha256`
   files, update `DEFAULT_KIND_NODE_IMAGE` in `config.py`, and update `sandbox.example.toml`.
3. Delete `<runs_dir>/.tools/` so the new binaries are downloaded and verified.

## 5. Extending the suite

### 5.1 Adding a resource

1. Add the name or ID to `Names`, the request body to `resources.py`, and the API version constant.
2. Add a `Step` in `bootstrap.build_plan`. Use `_ensure()` for taggable resources: it records the
   resource, checks ownership and writes evidence. For untaggable resources, embed `marker(run_id)`.
3. Add the kind to `teardown.ORDER` (a lower number is deleted earlier; children before parents) and to
   `TAGGED` or `_delete_marked`. Extend `sweep_resource_group` if a sweep must find it.
4. Teach `FakeArm` any new collection path, and add tests for create, idempotent re-run, teardown order
   and refusal.

### 5.2 Adding a test tier or OQ

* Tiers: `TIERS` and `tier_command` in `tiers.py`, plus skip rules in `run_tier`.
* OQ verdicts: `OQ_TABLE` in `report.py` maps the test module, the question, and the tier that answers it.
  Tests should print `OQ-0x result: …` lines (run with `-s`), which the report shows as evidence.

## 6. Quality gates

```bash
pip install -r requirements-dev.txt
ruff check deploy tools && ruff format --check deploy tools
mypy --strict --ignore-missing-imports deploy/tests tools
pytest -q deploy/tests tools/tests                      # includes tools/tests/test_gap17_sandbox.py
bash -n deploy/sandbox/*.sh
PYTHONPATH=tools python -m gap17_sandbox all --config deploy/sandbox/sandbox.example.toml --dry-run
```

The offline tests cover config validation, redaction, backoff, ARM retries, bootstrap (order,
idempotency, safety refusal, ABAC fallback), teardown (order, idempotency, partial bootstrap, refusal,
undeletable resources, dry run), sweep, tiers, report checksums, and the CLI (`all` with failures, with
`--keep`, and dry runs).

## 7. Operations (day-2 runbooks)

### 7.1 Exit 5: teardown incomplete

1. Open `<run>/teardown.json` and find the `failed` or `refused` entries.
2. `failed` with "still present after delete": usually a long-running delete (a reservation, or AKS).
   Re-run `deploy/sandbox/sandbox-cleanup.sh <run>`. Teardown is idempotent.
3. `refused`: the resource lost its run tag or marker, so someone changed it. Check it in the portal
   before deleting it by hand. The suite will never delete it.
4. A CRG delete fails while a VM or AKS node pool is still associated: delete the consumer first. AKS and
   node pool are ordered before the CRG, so this happens only with resources created outside the suite.

### 7.2 Lost run directory or cancelled job

Run `deploy/sandbox/sandbox-cleanup.sh --sweep --run-id <id>`. The run ID is in the resource group name
`rg-capacity-<id>` and in the `acrme-sandbox-run` tag. Without a run ID, sweep removes only runs past
their `expires-at` tag. Schedule a daily `--sweep` job as a safety net.

### 7.3 Changing the TTL

`sandbox.ttl_hours` only affects new runs, through the `expires-at` tag. For an existing run, delete it
explicitly with `--sweep --run-id`.

### 7.4 CI job (GitHub Actions sketch)

```yaml
name: gap17-sandbox
on: { workflow_dispatch: {}, schedule: [{ cron: "0 3 * * 1" }] }
permissions: { id-token: write, contents: read }
concurrency: { group: gap17-sandbox, cancel-in-progress: false }
jobs:
  suite:
    runs-on: ubuntu-latest
    timeout-minutes: 120
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.11" }
      - uses: azure/login@v2           # OIDC federated credential; no client secret
        with: { client-id: "${{ vars.SBX_CLIENT_ID }}", tenant-id: "${{ vars.SBX_TENANT_ID }}", allow-no-subscriptions: true }
      - run: pip install -r requirements-sandbox.txt
      - run: deploy/sandbox/sandbox-suite.sh
        env: { SANDBOX_CONFIG: deploy/sandbox/ci.toml }
      - if: always()
        uses: actions/upload-artifact@v4
        with: { name: gap17-sandbox-evidence, path: .sandbox-runs/, retention-days: 30 }
  sweep:
    needs: suite
    if: always()
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: azure/login@v2
        with: { client-id: "${{ vars.SBX_CLIENT_ID }}", tenant-id: "${{ vars.SBX_TENANT_ID }}", allow-no-subscriptions: true }
      - run: pip install -r requirements-sandbox.txt && deploy/sandbox/sandbox-cleanup.sh --sweep
        env: { SANDBOX_CONFIG: deploy/sandbox/ci.toml }
```

`ci.toml` holds identifiers only and can be committed for a dedicated sandbox. Setting
`install_tools = true` there avoids preinstalling kind and kubectl. Give the federated identity the
roles from End-User Guide §2.2, scoped to the sandbox subscriptions only.

### 7.5 Logs

`logs.jsonl` holds one JSON object per line with `ts`, `level`, `event`, `run_id` and `correlation_id`.
Each bootstrap step and teardown item gets its own correlation ID. Useful filters:

```bash
jq -c 'select(.level != "INFO")' .sandbox-runs/<id>/logs.jsonl
jq -c 'select(.event == "arm.retry")' .sandbox-runs/<id>/logs.jsonl
```

ARM request IDs (`x-ms-request-id`) are kept in the evidence files for Microsoft support cases.
