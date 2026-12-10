# Binding rules audit (December 2026)

This audit checks the repository against the twelve ACRME binding rules on branch
`feat/binding-rules-compliance-and-zensical`.

| # | Rule | Status | Evidence / gap |
|---|------|--------|----------------|
| 1 | CRD-first | Met | `deploy/crds` (`CRGPreRegistration`, `CRGPreRegistrationOperatorConfig`). The REST API is kept only for callers with no path to the API server; the reason is stated in design §6.2 |
| 2 | Live Azure only via Azure MCP; runtime uses SDK + Workload Identity | Met (scope noted) | No live Azure calls were made in this work. Design §6.3 and the Maintainer's Guide §8 state the scope. The cost-model `prices` command calls the public, unauthenticated Retail Prices API. When an agent refreshes prices interactively, it should use the Azure MCP `pricing` tool |
| 3 | Ground specs with Microsoft Docs MCP | Partly met | Design §7.1a. CRG `2024-03-01` and the AKS/Workload Identity facts are grounded. `2022-12-01` (List Locations) was taken from the text of the Microsoft Learn availability zones page, not from the ARM REST reference. `roleAssignments 2022-04-01` was not fully re-verified. Both need a recheck |
| 4 | Python → Rust → Azure CLI | Met | Cost model and tests are in Python, and the controller is specified as Python/kopf. Rust `kube-rs` is the fallback, and the Azure CLI is used only for break-glass |
| 5 | PEP 8, strict typing, declarative YAML | Met | `ruff` and `mypy --strict` pass for `cost-model`, `deploy/tests` and `tools` |
| 6 | End-User + Maintainer guides | Met for delivered components | Guides exist for the cost model and for GAP-17. The controller guides describe a planned component |
| 7 | Modular code, JSON logs with correlation IDs, redaction | Met | `acrme_cost_model.logging_utils` (redaction) and the JSON logs in `tools/docs_site.py` |
| 8 | Zero secrets, MI/WI, least privilege | Met | The Workload Identity SA annotation is rendered with `envsubst` (an identifier, not a secret). The RBAC follows the design §6.1 table. `test_manifests.py` scans for secret markers |
| 9 | Idempotent, `--dry-run`, rollback | Met | Cost-model CLI `--dry-run` with `git checkout -- output/` rollback. `kubectl apply --dry-run=server` plus the rollback table in `deploy/README.md`. `docs_site.py stage --dry-run` |
| 10 | Runnable verification | **Partly met** | pytest: cost model 43 passed, deploy 26 passed, tools tests. `kubectl apply --dry-run=server` has **not** been run, because no cluster or kubectl was available. CEL rules were emulated in Python, not run on an API server |
| 11 | Pinned versions | Met | `pyproject.toml` and `requirements-*.txt` use bounded versions, with `zensical==0.1.6`. Kubernetes and Azure API versions are pinned (design §7.1a) |
| 12 | Backoff with jitter, error context, non-zero exits | Met | `acrme_cost_model.retry` (full jitter, capped `Retry-After`). Controller formula in design §7.5. CLI exit codes 0/1/2/3. `docs_site.py` makes no network calls, so it needs no retry, but it does use non-zero exits |

## Open choices and why

- **kopf rather than controller-runtime.** Rule 4 puts Python first, and kopf covers handlers, timers,
  finalizers and peering with the least code to maintain.
- **Staged docs site rather than `docs_dir = "docs"`.** The pages live in `docs/`, `deploy/` and `cost-model/`.
  Staging keeps each source in place and blocks broken links and unapproved files.
