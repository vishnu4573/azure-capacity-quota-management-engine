#!/usr/bin/env bash
# One command: bootstrap -> all test tiers -> teardown (always, unless --keep) -> report with evidence.
# Usage: deploy/sandbox/sandbox-suite.sh [--dry-run] [--keep] [--tiers offline,integration,azure_live]
# Exit: 0 ok | 2 config | 3 Azure/K8s operation | 4 tests failed | 5 teardown incomplete | 1 unexpected
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"
suite all --config "${CONFIG}" "$@"
