"""Exit codes and exception types shared by every phase of the sandbox suite."""

from __future__ import annotations

from typing import Final

EXIT_OK: Final = 0
EXIT_UNEXPECTED: Final = 1
EXIT_CONFIG: Final = 2
EXIT_OPERATION: Final = 3
EXIT_TESTS_FAILED: Final = 4
EXIT_TEARDOWN_INCOMPLETE: Final = 5


class SandboxError(Exception):
    """Base error. ``exit_code`` is what the CLI returns when the error is not handled."""

    exit_code: int = EXIT_UNEXPECTED


class ConfigError(SandboxError):
    exit_code = EXIT_CONFIG


class OperationError(SandboxError):
    """An Azure or Kubernetes operation failed after the bounded retries."""

    exit_code = EXIT_OPERATION


class SafetyError(SandboxError):
    """Refused to act on a resource the suite cannot prove it owns (missing run tag or marker)."""

    exit_code = EXIT_OPERATION


class TeardownIncompleteError(SandboxError):
    exit_code = EXIT_TEARDOWN_INCOMPLETE
