# Shared by the sandbox wrappers: run the Python suite from the repository root with tools/ on PYTHONPATH.
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "${REPO_ROOT}"
PYTHON="${PYTHON:-python3}"
export PYTHONPATH="${REPO_ROOT}/tools${PYTHONPATH:+:${PYTHONPATH}}"
CONFIG="${SANDBOX_CONFIG:-deploy/sandbox/sandbox.toml}"

suite() {
  exec "${PYTHON}" -m gap17_sandbox "$@"
}
