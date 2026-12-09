from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from codemate.slots import CpuSlots


def test_hold_never_exceeds_total():
    slots, lock, active, peak = CpuSlots(3), threading.Lock(), [0], [0]

    def work(n):
        with slots.hold(n):
            with lock:
                active[0] += min(n, 3)
                peak[0] = max(peak[0], active[0])
            time.sleep(0.02)
            with lock:
                active[0] -= min(n, 3)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(work, [1, 2, 2, 1, 3, 1, 2, 1, 5]))
    assert peak[0] <= 3


def test_hold_caps_a_request_at_total():
    with CpuSlots(2).hold(5) as worker:  # returns instead of deadlocking
        assert worker == 1


def test_workers_are_unique_among_concurrent_holders():
    slots, seen, barrier = CpuSlots(4), [], threading.Barrier(4)

    def work(_):
        with slots.hold(1) as worker:
            seen.append(worker)
            barrier.wait(timeout=5)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(work, range(4)))
    assert sorted(seen) == [1, 2, 3, 4]


def test_a_released_worker_number_is_reused():
    slots = CpuSlots(2)
    with slots.hold() as first:
        pass
    with slots.hold() as second:
        pass
    assert first == second == 1
