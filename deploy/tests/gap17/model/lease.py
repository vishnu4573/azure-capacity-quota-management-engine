"""Per-CRG lease (W0, design §7.4, INV-4).

Models the ``coordination.k8s.io/v1`` Lease in ``acrme-system``: at most one holder per CRG. TTL/renewal is the
real controller's concern; the model only enforces exclusivity.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager


class LeaseUnavailableError(RuntimeError):
    """Another holder owns the CRG lease."""


class LeaseNotHeldError(RuntimeError):
    """A CRG write was attempted without holding the lease (INV-4)."""


def _key(crg_id: str) -> str:
    return crg_id.strip().lower()


class CrgLeaseRegistry:
    """Thread-safe map of CRG ID -> holder identity."""

    def __init__(self) -> None:
        self._holders: dict[str, str] = {}
        self._mutex = threading.Lock()

    def try_acquire(self, crg_id: str, holder: str) -> bool:
        """Non-reentrant: fails while ANY operation holds the CRG, including another worker of the same holder.

        Found by the INV-4 concurrency test: a holder-reentrant lease lets two kopf handler workers in one pod
        (same holder identity) mutate the same CRG at once. The real controller therefore needs an in-process
        per-CRG lock in addition to the coordination.k8s.io Lease.
        """
        with self._mutex:
            if _key(crg_id) in self._holders:
                return False
            self._holders[_key(crg_id)] = holder
            return True

    def release(self, crg_id: str, holder: str) -> None:
        with self._mutex:
            if self._holders.get(_key(crg_id)) == holder:
                del self._holders[_key(crg_id)]

    def holds(self, crg_id: str, holder: str) -> bool:
        with self._mutex:
            return self._holders.get(_key(crg_id)) == holder

    @contextmanager
    def hold(self, crg_id: str, holder: str) -> Iterator[None]:
        """Acquire for the duration of the block; raise if another holder owns it."""
        if not self.try_acquire(crg_id, holder):
            raise LeaseUnavailableError(f"lease for {crg_id} is held by another writer")
        try:
            yield
        finally:
            self.release(crg_id, holder)
