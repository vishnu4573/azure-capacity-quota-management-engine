"""Bounded exponential backoff with full jitter for transient HTTP and network failures."""

from __future__ import annotations

import random
import time
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Final, TypeVar

T = TypeVar("T")

RETRYABLE_STATUS: Final[frozenset[int]] = frozenset({408, 429, 500, 502, 503, 504})


class RetryExhaustedError(RuntimeError):
    """All attempts failed; ``__cause__`` holds the last error."""


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Backoff parameters. Delay for attempt n (0-based) is uniform(0, min(cap, base * 2**n))."""

    max_attempts: int = 6
    base_delay_s: float = 1.0
    max_delay_s: float = 60.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.base_delay_s <= 0 or self.max_delay_s < self.base_delay_s:
            raise ValueError("require 0 < base_delay_s <= max_delay_s")

    def backoff(self, attempt: int, rng: random.Random) -> float:
        """Full-jitter delay for 0-based ``attempt``."""
        ceiling = min(self.max_delay_s, self.base_delay_s * (2**attempt))
        return rng.uniform(0.0, ceiling)


def is_retryable(exc: BaseException) -> bool:
    """True for 408/429/5xx HTTP errors and transient network errors."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in RETRYABLE_STATUS
    return isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError))


def retry_after_seconds(exc: BaseException, now: datetime | None = None) -> float | None:
    """Parse a Retry-After header (seconds or HTTP date) from an HTTPError, if present."""
    if not isinstance(exc, urllib.error.HTTPError) or exc.headers is None:
        return None
    raw = exc.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    current = now or datetime.now(tz=UTC)
    return max(0.0, (when - current).total_seconds())


def call_with_retry(
    func: Callable[[], T],
    policy: RetryPolicy,
    *,
    on_retry: Callable[[int, float, BaseException], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
) -> T:
    """Call ``func`` until it succeeds, a non-retryable error occurs, or attempts are exhausted.

    A server-supplied Retry-After wins over the computed delay but is capped at ``max_delay_s``.
    """
    generator = rng or random.Random()
    for attempt in range(policy.max_attempts):
        try:
            return func()
        except Exception as exc:
            if not is_retryable(exc):
                raise
            if attempt == policy.max_attempts - 1:
                raise RetryExhaustedError(
                    f"gave up after {policy.max_attempts} attempts: {type(exc).__name__}: {exc}"
                ) from exc
            hinted = retry_after_seconds(exc)
            delay = min(policy.max_delay_s, hinted) if hinted is not None else policy.backoff(attempt, generator)
            if on_retry is not None:
                on_retry(attempt + 1, delay, exc)
            sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover
