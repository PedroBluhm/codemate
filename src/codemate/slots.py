"""One CPU budget shared by every test process in a run, and the worker numbers they get."""
from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager


class CpuSlots:
    """``total`` slots; ``hold(n)`` blocks until ``n`` are free (capped at ``total``)."""

    def __init__(self, total: int) -> None:
        if total < 1:
            raise ValueError("total must be at least 1")
        self._total = total
        self._free = total
        self._workers: set[int] = set()
        self._cond = threading.Condition()

    @property
    def total(self) -> int:
        return self._total

    @contextmanager
    def hold(self, n: int = 1) -> Iterator[int]:
        need = max(1, min(n, self._total))
        with self._cond:
            while self._free < need:
                self._cond.wait()
            self._free -= need
            worker = 1
            while worker in self._workers:
                worker += 1
            self._workers.add(worker)
        try:
            yield worker
        finally:
            with self._cond:
                self._free += need
                self._workers.discard(worker)
                self._cond.notify_all()
