"""Bounded exponential backoff with full jitter (design §7.5, normative formula)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

_MAX_EXPONENT = 62  # keeps base * 2**n finite; the cap applies long before this


class UniformSource(Protocol):
    """The subset of ``random.Random`` the formula needs, so tests can inject a recorder."""

    def uniform(self, a: float, b: float) -> float: ...


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Defaults from §7.5 / §10 (``preRegistration.retries``)."""

    base_backoff_seconds: float = 15.0
    max_backoff_seconds: float = 900.0
    max_retries: int = 8
    max_etag_conflicts: int = 5

    def __post_init__(self) -> None:
        if self.base_backoff_seconds <= 0:
            raise ValueError("base_backoff_seconds must be > 0")
        if self.base_backoff_seconds > self.max_backoff_seconds:
            raise ValueError("base_backoff_seconds must be <= max_backoff_seconds")
        if self.max_retries < 0 or self.max_etag_conflicts < 0:
            raise ValueError("retry limits must be >= 0")


def backoff_ceiling(attempt: int, policy: RetryPolicy) -> float:
    """Upper bound of the jitter window for 0-based retry ``attempt``."""
    if attempt < 0:
        raise ValueError("attempt must be >= 0")
    return min(policy.max_backoff_seconds, policy.base_backoff_seconds * 2.0 ** min(attempt, _MAX_EXPONENT))


def full_jitter_delay(
    attempt: int, policy: RetryPolicy, rng: UniformSource, *, retry_after: float | None = None
) -> float:
    """``random.uniform(0, min(maxBackoffSeconds, baseBackoffSeconds * 2**n))``; Retry-After wins, capped."""
    ceiling = backoff_ceiling(attempt, policy)
    if retry_after is not None:
        return min(max(retry_after, 0.0), policy.max_backoff_seconds)
    return rng.uniform(0.0, ceiling)
