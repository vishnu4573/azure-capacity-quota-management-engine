#!/usr/bin/env bash
# Create the GAP-17 sandbox prerequisites (Azure CRG + reservation + identities + RBAC, kind + CRDs).
# Usage: deploy/sandbox/sandbox-bootstrap.sh [--dry-run] [--run-id ID]
# Config: $SANDBOX_CONFIG (default deploy/sandbox/sandbox.toml). Prints the run directory on success.
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"
suite bootstrap --config "${CONFIG}" "$@"
