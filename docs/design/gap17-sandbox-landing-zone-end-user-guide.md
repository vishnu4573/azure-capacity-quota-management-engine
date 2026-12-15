# GAP-17 sandbox landing zone: End-User Guide

The landing-zone script prepares Azure **before** you run `deploy/sandbox/sandbox-suite.sh`. It:

1. **creates** the provider and consumer subscriptions (Subscription Alias API), or **adopts** subscriptions you already have;
2. tags them, and can place adopted subscriptions in a management group;
3. registers the resource providers the suite needs;
4. grants the identity that runs the suite its roles;
5. optionally creates a CI user-assigned managed identity with a GitHub OIDC federated credential, so CI needs no secret;
6. checks SKU availability, zone and vCPU quota. This check **only warns**; it never blocks;
7. writes `deploy/sandbox/sandbox.toml` for the sandbox suite.

Related: [Maintainer's Guide](gap17-sandbox-landing-zone-maintainer-guide.md) · [Sandbox suite End-User Guide](gap17-sandbox-end-user-guide.md)

## 1. Prerequisites

| Item | Detail |
|---|---|
| Tools | Python 3.11+, `pip install -r requirements-sandbox.txt`, Azure CLI (`az login`) |
| Authentication | `DefaultAzureCredential`: `az login` locally, Workload Identity in CI. No secrets in any file. |
| To **create** subscriptions | A billing role on the billing scope. **EA:** Enrollment Account Owner, or the enrollment-account subscription creator role. **MCA:** owner or contributor on the invoice section, or the *Azure subscription creator* role. **MPA:** created through the partner (customer scope). |
| To **adopt** subscriptions | Owner on each subscription you adopt. No billing role is needed. This is the recommended path when you lack billing rights. |
| Management group (optional) | Management Group Contributor on the target group. |

## 2. Quick start

```bash
cp deploy/sandbox/landing-zone.example.toml deploy/sandbox/landing-zone.toml   # git-ignored
# edit: name_suffix, billing_scope (create) OR existing_subscription_id (adopt), runner.principal_id
az login
deploy/sandbox/sandbox-landing-zone.sh --dry-run    # plan only: makes no Azure calls
deploy/sandbox/sandbox-landing-zone.sh              # apply; safe to re-run
deploy/sandbox/sandbox-landing-zone.sh status       # read the ledger; makes no Azure calls
deploy/sandbox/sandbox-suite.sh --dry-run           # then continue with the sandbox suite
```

To find your object ID for `runner.principal_id`, run `az ad signed-in-user show --query id -o tsv`.

To use a config file somewhere else, set `LANDING_ZONE_CONFIG=path/to/file.toml`. To use a specific interpreter, set `PYTHON=/path/to/python`.

## 3. Create or adopt

| Mode | When `existing_subscription_id` is… | What happens | Destroy behaviour |
|---|---|---|---|
| Create | not set | `PUT` alias `acrme-sbx-<role>-<suffix>`. Requires `billing.billing_scope`. | Cancelled **only** with `--cancel-subscriptions` **and** `--confirm-subscription <id>` |
| Adopt | set | The subscription is checked to be `Enabled`; no alias call is made | **Never cancelled.** Only the tool's tags and role assignments are removed. |
| Pre-existing alias | not set, but the alias already exists and is not in this ledger | The alias is read and treated as adopted | Never cancelled |

The provider and consumer subscriptions must be different, because CRG sharing needs two subscriptions. Setting `[consumer] enabled = false` gives a single-subscription sandbox; in that case the sharing tests are skipped.

## 4. Configuration reference (`landing-zone.toml`)

| Section.key | Default | Rule |
|---|---|---|
| `landing_zone.name_suffix` | required | `^[a-z][a-z0-9]{1,11}$`; this value names the aliases and the ledger |
| `landing_zone.runs_dir` | `.sandbox-runs` | Ledger location: `<runs_dir>/landing-zone-<suffix>/state.json` |
| `landing_zone.sandbox_config` | `deploy/sandbox/sandbox.toml` | Output file |
| `landing_zone.poll_timeout_seconds` | 1800 | Range 60–7200 |
| `billing.billing_scope` | — | Required when creating. Accepts an MCA `…/invoiceSections/…`, an EA `…/enrollmentAccounts/…` or an MPA `…/customers/…` scope. |
| `billing.workload` | `Production` | `Production` or `DevTest` |
| `governance.management_group_id` | — | The group ID, not a path |
| `governance.subscription_owner_id` | — | Object ID; used for create only |
| `governance.tags` | `{}` | String values, at most 40 tags. The tool adds `acrme-*` tags of its own. |
| `providers.extra` | `[]` | Added to Microsoft.Compute and Microsoft.ManagedIdentity. Microsoft.ContainerService and Microsoft.Network are added when `create_aks = true`. |
| `provider/consumer.enabled` | `true` | The provider cannot be disabled |
| `provider/consumer.existing_subscription_id` | — | A GUID → adopt mode |
| `provider/consumer.display_name` | derived | Alias display name |
| `runner.principal_id` | — | If omitted, no role assignments are made |
| `runner.principal_type` | `User` | `User`, `ServicePrincipal` or `Group` |
| `runner.role_model` | `owner` | `owner` (Owner) or `contributor_uaa` (Contributor + User Access Administrator) |
| `ci.enabled` | `false` | If true, `ci.subject` is required, e.g. `repo:<owner>/<repo>:environment:sandbox` |
| `ci.resource_group` / `identity_name` / `issuer` / `audience` | `rg-acrme-sbx-ci` / `id-acrme-sbx-ci` / GitHub issuer / `api://AzureADTokenExchange` | |
| `sandbox.location` / `zone` / `sku` / `capacity` / `create_aks` | `eastus2` / — / `Standard_D2s_v5` / 1 / false | Copied into `sandbox.toml` and used for the quota check |
| `retry.base_seconds` / `max_backoff_seconds` / `max_attempts` | 2 / 60 / 6 | Bounded exponential backoff with jitter |

The tool makes no assumption that a region belongs to an environment: `sandbox.location` is just the region used for the sandbox test resources.

## 5. Outputs

- `deploy/sandbox/sandbox.toml`.
  - If the file already exists with the same content, nothing is written.
  - If the content differs, apply stops and asks for `--force`. With `--force`, the old file is kept as `sandbox.toml.bak-<timestamp>`.
  - The output is validated with the suite's own config parser before it is written.
- `.sandbox-runs/landing-zone-<suffix>/`:
  - `state.json`: the ledger of everything created or adopted;
  - `logs.jsonl`: structured JSON logs with redaction;
  - `evidence/*.json`: the ARM responses, redacted.
- When `ci.enabled = true`, apply prints `AZURE_CLIENT_ID`, `AZURE_TENANT_ID` and `AZURE_SUBSCRIPTION_ID`. Put them in the GitHub environment as **variables**; they are identifiers, not secrets.

## 6. Destroy

```bash
deploy/sandbox/sandbox-landing-zone-destroy.sh --dry-run          # read-only list
deploy/sandbox/sandbox-landing-zone-destroy.sh                    # role assignments, CI identity, tags
deploy/sandbox/sandbox-landing-zone-destroy.sh --cancel-subscriptions \
  --confirm-subscription <provider-id> --confirm-subscription <consumer-id>
```

- Role assignments and CI resources are removed newest-first, and only when they carry the landing-zone marker or tag.
- Subscription cancellation is refused while any resource group remains. Run `sandbox-teardown.sh` or `sweep` first.
- Provider registrations and management-group placement are left in place; both are harmless.
- The exit code is `5` if anything was refused or failed.

> **What cancelling a subscription means (Microsoft Learn: [Cancel your Azure subscription](https://learn.microsoft.com/azure/cost-management-billing/manage/cancel-azure-subscription)):**
>
> - Billing stops immediately and services are disabled: VMs are deallocated and storage becomes read-only.
> - You can delete the subscription after 3 days (customer-led) or 7 days (field- or partner-led). Azure deletes it automatically 90 days after cancellation.
> - A pay-as-you-go subscription can be reactivated in the portal. For other types, contact support within 90 days.
> - Deleting an alias alone does **not** cancel a subscription.

## 7. Exit codes

| Code | Meaning |
|---|---|
| 0 | OK. Quota warnings are still exit 0. |
| 2 | Configuration error |
| 3 | Azure operation failed after bounded retries |
| 5 | Destroy incomplete (refused or failed items) |
| 1 | Unexpected error |

## 8. Cost

Subscriptions themselves cost nothing. The landing zone creates no billable resources: the CI identity and role assignments are free. Costs start with `sandbox-suite.sh`; see that guide.
