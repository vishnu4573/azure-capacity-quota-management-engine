"""Retries (design §7.4, §7.5): full-jitter formula, Retry-After cap, maxRetries -> FAILED + Sev-2."""

from __future__ import annotations

import random
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock, call

import jsonschema
import pytest

from .helpers import Harness, Obj
from .model.arm import ArmError
from .model.backoff import RetryPolicy, backoff_ceiling, full_jitter_delay
from .model.phases import Phase
from .model.reconciler import Registration

DEFAULT = RetryPolicy()


def test_defaults_match_design() -> None:
    assert (DEFAULT.base_backoff_seconds, DEFAULT.max_backoff_seconds, DEFAULT.max_retries) == (15.0, 900.0, 8)
    assert DEFAULT.max_etag_conflicts == 5


@pytest.mark.parametrize("n", range(12))
def test_full_jitter_calls_uniform_zero_to_capped_exponential(n: int) -> None:
    rng = MagicMock(wraps=random.Random(n))  # noqa: S311 - backoff jitter, not crypto
    ceiling = min(DEFAULT.max_backoff_seconds, DEFAULT.base_backoff_seconds * 2**n)

    delay = full_jitter_delay(n, DEFAULT, rng)

    assert rng.uniform.call_args_list == [call(0.0, ceiling)]
    assert 0.0 <= delay <= ceiling
    assert backoff_ceiling(n, DEFAULT) == ceiling


def test_retry_after_overrides_and_is_capped() -> None:
    rng = MagicMock(wraps=random.Random(0))  # noqa: S311 - backoff jitter, not crypto
    assert full_jitter_delay(0, DEFAULT, rng, retry_after=42.0) == 42.0
    assert full_jitter_delay(0, DEFAULT, rng, retry_after=10_000.0) == DEFAULT.max_backoff_seconds
    rng.uniform.assert_not_called()


@pytest.mark.parametrize("kwargs", [{"base_backoff_seconds": 0}, {"base_backoff_seconds": 1000.0}, {"max_retries": -1}])
def test_invalid_policy_is_rejected(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="must be"):
        RetryPolicy(**kwargs)


def _drive_to_failure(h: Harness, reg: Registration, err: Callable[[], ArmError]) -> list[float | None]:
    h.reconciler.run_pending(reg)
    delays: list[float | None] = []
    for _ in range(h.reconciler.policy.max_retries + 1):
        h.crg.put_errors.append(err())
        delays.append(h.reconciler.run_share(reg))
        if reg.phase is Phase.FAILED:
            break
        h.reconciler.resume(reg)
    return delays


def test_reconciler_uses_formula_windows_then_fails_with_sev2_after_max_retries(
    harness: Harness, registration: Registration, crd_version_schema: Obj
) -> None:
    delays = _drive_to_failure(
        harness, registration, lambda: ArmError(503, "ServiceUnavailable", operation="PUT capacityReservationGroups")
    )

    windows = [b for _, b in harness.rng.calls]
    assert windows == [min(900.0, 15.0 * 2**n) for n in range(8)]  # 15, 30, ... 900, 900
    assert delays[:8] == windows  # RecordingRng returns the top of the window
    assert delays[8] is None
    assert registration.phase is Phase.FAILED
    assert registration.retries == DEFAULT.max_retries
    assert [(a.name, a.severity) for a in harness.alerts.alerts] == [("PREREG_FAILED", 2)]
    msg = registration.conditions["Ready"].message
    for part in (
        "code=ServiceUnavailable",
        "status=503",
        "operation=PUT capacityReservationGroups",
        registration.correlation_id,
    ):
        assert part in msg
    jsonschema.validate(registration.status(), crd_version_schema["properties"]["status"])


def test_identity_misconfigured_fails_immediately_without_retry(harness: Harness, registration: Registration) -> None:
    harness.rbac_client.errors.append(ArmError(403, "AuthorizationFailed", "id-cpo-prereg lacks write"))

    assert harness.reconciler.run_pending(registration) is None

    assert registration.phase is Phase.FAILED
    assert registration.retries == 0
    assert harness.rng.calls == []
    assert [(a.name, a.severity) for a in harness.alerts.alerts] == [("PREREG_IDENTITY_MISCONFIG", 2)]


def test_etag_conflicts_do_not_count_until_max_etag_conflicts(
    harness_factory: Callable[..., Harness], registration: Registration
) -> None:
    h = harness_factory(policy=RetryPolicy(max_retries=2, max_etag_conflicts=2))
    h.reconciler.run_pending(registration)
    for expected_retries in (0, 0, 1, 2):
        h.crg.concurrent_writes_before_put = 1
        h.reconciler.run_share(registration)
        assert registration.retries == expected_retries
        h.reconciler.resume(registration)
    h.crg.concurrent_writes_before_put = 1
    h.reconciler.run_share(registration)
    assert registration.phase is Phase.FAILED


def test_non_transient_error_is_not_retried(harness: Harness, registration: Registration) -> None:
    harness.reconciler.run_pending(registration)
    harness.crg.put_errors.append(ArmError(400, "InvalidParameter", "bad body"))
    with pytest.raises(ArmError, match="InvalidParameter"):
        harness.reconciler.run_share(registration)
    assert registration.retries == 0
