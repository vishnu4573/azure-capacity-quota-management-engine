#!/usr/bin/env bash
# Create/adopt the sandbox subscriptions and prerequisites, then write deploy/sandbox/sandbox.toml.
# Usage: sandbox-landing-zone.sh [--dry-run] [--force]      (status: sandbox-landing-zone.sh status)
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"
LZ_CONFIG="${LANDING_ZONE_CONFIG:-deploy/sandbox/landing-zone.toml}"
if [[ "${1:-}" == "status" || "${1:-}" == "plan" ]]; then
  cmd="$1"; shift
  suite landing-zone "${cmd}" --config "${LZ_CONFIG}" "$@"
fi
suite landing-zone apply --config "${LZ_CONFIG}" "$@"
