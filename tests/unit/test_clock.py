"""The guard against timing on a coarse clock."""

from __future__ import annotations

import itertools

import pytest
from bench.clock import CoarseClockError, require_fine_clock


def test_fine_clock_passes() -> None:
    ticks = itertools.count(0, 150)
    require_fine_clock(lambda: next(ticks))


@pytest.mark.parametrize("reads_per_step", [1000, 10**9])
def test_coarse_or_stuck_clock_is_refused(reads_per_step: int) -> None:
    reads = itertools.count()
    with pytest.raises(CoarseClockError):
        require_fine_clock(lambda: next(reads) // reads_per_step * 20_000_000)
