"""A guard against timing on a clock that moves in coarse steps.

A virtual machine's clock can fall back to steps of 20 ms, sometimes for a few
seconds at a time. Every duration read from it is then a multiple of the step.
"""

from __future__ import annotations

import time
from collections.abc import Callable

PROBE_NS = 200_000_000
MAX_READS = 2_000_000
MAX_MEAN_STEP_NS = 100_000


class CoarseClockError(RuntimeError):
    """The clock is too coarse to time anything."""


def require_fine_clock(clock: Callable[[], int] = time.perf_counter_ns) -> None:
    """Raise unless ``clock`` advances in steps of well under a millisecond."""
    start = prev = clock()
    steps = reads = 0
    while reads < MAX_READS and prev - start < PROBE_NS:
        now = clock()
        reads += 1
        if now != prev:
            steps += 1
            prev = now
    if steps == 0 or (prev - start) / steps > MAX_MEAN_STEP_NS:
        msg = f"coarse clock: {steps} steps in {reads} reads"
        raise CoarseClockError(msg)
