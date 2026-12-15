#!/usr/bin/env bash
# Remove what the landing zone created. Subscriptions are cancelled ONLY with
#   --cancel-subscriptions --confirm-subscription <id> [--confirm-subscription <id>]
# Always run with --dry-run first.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"
LZ_CONFIG="${LANDING_ZONE_CONFIG:-deploy/sandbox/landing-zone.toml}"
suite landing-zone destroy --config "${LZ_CONFIG}" "$@"
