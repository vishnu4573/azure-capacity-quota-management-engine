#!/usr/bin/env bash
# Run the test tiers against a bootstrapped run, then write the report with evidence.
# Usage: deploy/sandbox/sandbox-run-tests.sh RUN_DIR [--tiers offline,integration,azure_live]
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"
RUN_DIR="${1:?usage: sandbox-run-tests.sh RUN_DIR [--tiers ...]}"
shift
set +e
"${PYTHON}" -m gap17_sandbox test --run-dir "${RUN_DIR}" "$@"
rc=$?
set -e
"${PYTHON}" -m gap17_sandbox report --run-dir "${RUN_DIR}"
exit "${rc}"
