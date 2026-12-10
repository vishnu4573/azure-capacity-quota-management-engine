"""Bounded exponential backoff with full jitter (binding rule 12, same formula as design §7.4)."""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from gap17_sandbox.config import RetrySettings


@dataclass(frozen=True)
class Backoff:
    settings: RetrySettings
    uniform: Callable[[float, float], float] = random.uniform

    def delay(self, attempt: int, retry_after: float | None = None) -> float:
        """Seconds to wait before retry ``attempt`` (0-based).

        Full jitter: ``uniform(0, min(max_backoff, base * 2**attempt))``. A server ``Retry-After`` wins but is
        capped at ``max_backoff_seconds`` so a bad header can never stall the suite.
        """
        cap = self.settings.max_backoff_seconds
        if retry_after is not None and retry_after >= 0:
            return min(retry_after, cap)
        return self.uniform(0.0, min(cap, self.settings.base_seconds * (2**attempt)))


def parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    """``Retry-After`` as seconds (delta-seconds or HTTP-date); ``None`` when absent or malformed."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - (now or datetime.now(UTC))).total_seconds())
