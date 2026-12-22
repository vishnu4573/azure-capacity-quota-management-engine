#!/usr/bin/env bash
# Delete everything a run created (reverse order, each delete verified), or sweep tagged leftovers.
# Usage:
#   deploy/sandbox/sandbox-cleanup.sh RUN_DIR [--dry-run]          # from the run's ledger (normal path)
#   deploy/sandbox/sandbox-cleanup.sh --sweep [--run-id ID] [--include-unexpired] [--dry-run]
# Exit 5 = something could not be deleted (listed in the output); re-run, then check the Azure portal.
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"
if [[ "${1:-}" == "--sweep" ]]; then
  shift
  suite sweep --config "${CONFIG}" "$@"
fi
RUN_DIR="${1:?usage: sandbox-cleanup.sh RUN_DIR [--dry-run] | --sweep [...]}"
shift
set +e
"${PYTHON}" -m gap17_sandbox teardown --run-dir "${RUN_DIR}" "$@"
rc=$?
set -e
# Refresh the report so it shows the teardown result (skipped for --dry-run).
if [[ " $* " != *" --dry-run "* ]]; then
  "${PYTHON}" -m gap17_sandbox report --run-dir "${RUN_DIR}" >/dev/null
fi
exit "${rc}"
