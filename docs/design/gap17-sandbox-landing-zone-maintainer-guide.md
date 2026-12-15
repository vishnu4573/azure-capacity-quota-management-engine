# GAP-17 sandbox landing zone: Maintainer's Guide

Code:

- `tools/gap17_sandbox/landing_zone.py` holds the config, apply, quota check, `sandbox.toml` writer, destroy and CLI.
- It is wired into `python -m gap17_sandbox landing-zone {plan,apply,status,destroy}`.

Wrappers:

- `deploy/sandbox/sandbox-landing-zone.sh`
- `deploy/sandbox/sandbox-landing-zone-destroy.sh`

Both source `_common.sh`.

Tests: `tools/tests/test_gap17_landing_zone.py` runs offline against a scripted in-memory ARM.

User documentation: [End-User Guide](gap17-sandbox-landing-zone-end-user-guide.md).

## 1. Design decisions

| Decision | Reason |
|---|---|
| REST through the suite's `ArmClient`, not CRDs | **Rule 1 exception.** No cluster exists yet when this runs; it creates the subscriptions a cluster would live in. Subscription aliases, billing scopes, management-group membership and subscription cancel are tenant- and billing-level operations that Azure Service Operator does not model. |
| Azure SDK transport (`azure-core` + `DefaultAzureCredential`), not the Azure MCP | **Rule 2 scope.** This is an operator-run tool, like the CPO runtime. The Azure MCP is used by the agent for its own live inspection and is not a runtime dependency. |
| Python | Reuses the existing suite package: retry, logging, ledger and transport. |
| Ledger-first writes | The record is written before the PUT. A crash in between still leaves something destroy can act on. |
| Deterministic names | Alias `acrme-sbx-<role>-<suffix>`. Role-assignment GUID = `deterministic_guid(ledger_id, sub:role:principal)`. Re-runs converge. |
| Ownership checks | Role assignments carry the marker in their description; CI resources carry the `acrme-landing-zone=<suffix>` tag. Foreign objects are refused with a `SafetyError`, never adopted. |
| Quota check warns only | It does not block, consistent with G1: a missing reservation never blocks. Quota can be raised separately. |

## 2. API versions (grounded with Microsoft Learn)

| Operation | API | Version |
|---|---|---|
| Alias create/get/delete | `PUT/GET/DELETE /providers/Microsoft.Subscription/aliases/{name}` | 2021-10-01 |
| Cancel subscription | `POST /subscriptions/{id}/providers/Microsoft.Subscription/cancel` | 2021-10-01 |
| Subscription get/list, resource groups | `Microsoft.Resources` | 2021-04-01 |
| Tags at scope (Merge/Delete) | `PATCH /{scope}/providers/Microsoft.Resources/tags/default` | 2021-04-01 |
| Provider register / get | `POST …/providers/{ns}/register`, `GET …/providers/{ns}` | 2021-04-01 |
| Management-group subscription | `PUT /providers/Microsoft.Management/managementGroups/{g}/subscriptions/{s}` | 2023-04-01 |
| Role assignments | `Microsoft.Authorization/roleAssignments` | 2022-04-01 |
| UAMI + federated identity credential | `Microsoft.ManagedIdentity` | 2024-11-30 |
| Resource SKUs (`$filter=location eq '…'`, the only supported filter) | `Microsoft.Compute/skus` | 2021-07-01 |
| Compute usages | `Microsoft.Compute/locations/{loc}/usages` | 2024-03-01 |

Built-in role IDs:

- Owner `8e3af657-a8ff-443c-a75c-2fe8c4bcb635`
- Contributor `b24988ac-6180-42dd-a4ec-7f592c3c5db0`
- User Access Administrator `18d7d88d-d35e-4fb5-a5c3-7773c20a72d9`

## 3. Apply order

1. `GET /subscriptions` preflight.
2. For each subscription (provider, then consumer):
   1. ensure the subscription (adopt, or alias GET → PUT → poll → wait until `GET /subscriptions/{id}` is visible);
   2. tag (Merge);
   3. management group (adopted only; created subscriptions get it in the alias body);
   4. register providers (GET → POST → poll `registrationState`);
   5. role assignments.
3. CI identity (optional): resource group, UAMI, federated credential `<identity>-oidc`, then Contributor on each subscription.
4. Quota and SKU check (warnings are stored in `probes`).
5. Write `sandbox.toml` atomically (temp file + rename; timestamped backup when `--force` is used).

For newly created subscriptions, `SubscriptionNotFound`, `AuthorizationFailed` and `InvalidAuthenticationToken` are retried with bounded backoff. These are propagation delays. Role assignments also retry `PrincipalNotFound`.

## 4. Build and verify

```bash
B=~/.venvs/acrme-sbx/bin
$B/ruff check deploy tools && $B/ruff format --check deploy tools
$B/mypy --strict --ignore-missing-imports tools
$B/python -m pytest -q tools/tests/test_gap17_landing_zone.py
bash -n deploy/sandbox/*.sh
PYTHON=$B/python LANDING_ZONE_CONFIG=deploy/sandbox/landing-zone.example.toml \
  deploy/sandbox/sandbox-landing-zone.sh --dry-run    # fails: billing_scope missing (expected for the example)
```

Dependencies are those already pinned in `requirements-sandbox.txt` (`azure-core`, `azure-identity`). There are no new packages.

## 5. Day-2 runbooks

| Symptom | Action |
|---|---|
| Alias PUT returns 403 / `AuthorizationFailed` on the billing scope | The caller lacks the billing role (see End-User Guide §1). Either get the role, or switch to adopt mode with `existing_subscription_id`. |
| Alias stays `Accepted` until timeout (exit 3) | Re-run `apply`. It GETs the existing alias and resumes polling; it never creates twice. Raise `poll_timeout_seconds` if this keeps happening. |
| `SubscriptionNotFound` right after create, retries exhausted | Propagation is slow. Wait a few minutes and re-run `apply`; it is idempotent. |
| `SafetyError: … exists without the landing-zone marker` | A role assignment with the same deterministic name was created by someone else. Inspect it and delete it manually, or change `name_suffix`. |
| `RoleAssignmentExists` | The same principal and role already exist under another name. The tool records `created=false` and destroy keeps it. |
| Quota warning | Request an increase: Portal → Quotas → Compute (or the `Microsoft.Quota` API). Alternatively, change `sandbox.sku` / `zone` and re-run with `--force`. |
| Zone warning | Logical zones differ per subscription. Choose a zone that is offered in *both* subscriptions. |
| `sandbox.toml` differs → `ConfigError` | Review the diff, then run `apply --force`; a backup `sandbox.toml.bak-<ts>` is kept. |
| Ledger lost (`.sandbox-runs` deleted) | Re-run `apply` with the same suffix. Existing aliases are then recorded as *pre-existing* (`created=false`), so destroy will **not** cancel them. Cancel them in the portal if needed. Role assignments with the marker are re-adopted. |
| Destroy refused: resource groups remain | Run `deploy/sandbox/sandbox-teardown.sh` or `sweep`, then delete any leftover groups, then re-run destroy. |
| Rollback of a partial apply | Run `destroy` (`--dry-run` first). It removes only ledger entries this tool created. |

## 6. Security

- No credentials are stored in config, logs or evidence; secrets and tokens are redacted by `logs.redact`.
- Least privilege: `contributor_uaa` is available instead of Owner. The CI identity gets Contributor only, on the sandbox subscriptions only, with an OIDC subject pinned to one repository environment.
