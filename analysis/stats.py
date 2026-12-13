"""Small statistics used by the report (SPEC 6.7, 6.8): quantiles, paired summaries, break-even."""

from __future__ import annotations

import math
import random
import statistics
from collections.abc import Sequence
from dataclasses import dataclass

BOOTSTRAP_RESAMPLES = 10_000
BOOTSTRAP_SEED = 1729
INTERVAL = (0.025, 0.975)


def quantile(values: Sequence[float], q: float) -> float:
    """Linear-interpolation quantile (the inclusive method), ``0 <= q <= 1``."""
    if not values:
        msg = "quantile of no values"
        raise ValueError(msg)
    ordered = sorted(values)
    pos = q * (len(ordered) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


@dataclass(frozen=True)
class Percentiles:
    """p50, p95 and p99 of one cell, with its sample count."""

    n: int
    p50: float
    p95: float
    p99: float

    @classmethod
    def of(cls, values: Sequence[float]) -> Percentiles:
        """Percentiles of ``values``."""
        return cls(
            len(values), quantile(values, 0.5), quantile(values, 0.95), quantile(values, 0.99)
        )


def paired(baseline: dict[str, float], system: dict[str, float]) -> dict[str, float | int]:
    """Per-query comparison over the queries both have (SPEC 6.7).

    ``baseline`` and ``system`` map a query id to that system's median time.
    """
    ids = sorted(baseline.keys() & system.keys())
    ratios = [system[i] / baseline[i] for i in ids]
    diffs = [system[i] - baseline[i] for i in ids]
    return {
        "queries": len(ids),
        "median_ratio": statistics.median(ratios),
        "median_diff": statistics.median(diffs),
        "baseline_faster": sum(1 for i in ids if baseline[i] < system[i]),
    }


def mean_saving_interval(
    savings: Sequence[float], seed: int = BOOTSTRAP_SEED, resamples: int = BOOTSTRAP_RESAMPLES
) -> tuple[float, float, float]:
    """Mean per-query saving and its paired-bootstrap 95% interval over queries."""
    n = len(savings)
    mean = sum(savings) / n
    rng = random.Random(seed)
    means = sorted(sum(rng.choices(savings, k=n)) / n for _ in range(resamples))
    return mean, quantile(means, INTERVAL[0]), quantile(means, INTERVAL[1])


def break_even(fixed_s: float, saving_s: float) -> int | None:
    """``N* = ceil(F / d)`` queries if ``d > 0``; ``None`` (never) otherwise (SPEC 6.8)."""
    if saving_s <= 0:
        return None
    return math.ceil(fixed_s / saving_s)


def break_even_range(
    fixed: Sequence[float], saving: tuple[float, float, float]
) -> dict[str, int | str | None]:
    """``N*`` at the median build cost and mean saving, and its range (SPEC 6.8).

    The low end pairs the cheapest build with the upper saving bound, the high end
    the dearest build with the lower bound; the high end is unbounded when the
    saving interval reaches zero. ``None`` means never.
    """
    mean, lo, hi = saving
    point = break_even(statistics.median(fixed), mean)
    low = break_even(min(fixed), hi)
    high: int | str | None = "unbounded" if lo <= 0 else break_even(max(fixed), lo)
    return {"point": point, "low": low, "high": high}
