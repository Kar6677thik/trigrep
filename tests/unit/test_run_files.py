"""Run files: round trip, merge with duplicate removal, and streaming writes."""

from __future__ import annotations

import tracemalloc
from collections.abc import Iterator
from pathlib import Path

from trigrep.adapters.run_files import RUN_RECORD, merge_pairs, read_run, reduce_runs, write_run

PAIRS = 1_000_000
STREAMING_PEAK_BYTES = 16 << 20  # far below the ~60 MiB that holding 1M records would take


def _pairs(n: int, step: int = 1) -> Iterator[tuple[int, int]]:
    for i in range(0, n * step, step):
        yield i, i % 7


def test_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "a.run"
    pairs = list(_pairs(70_000))
    assert write_run(path, iter(pairs)) == RUN_RECORD.size * len(pairs)
    assert list(read_run(path)) == pairs
    assert write_run(tmp_path / "empty.run", iter(())) == 0
    assert list(read_run(tmp_path / "empty.run")) == []


def test_write_run_streams(tmp_path: Path) -> None:
    """A merge pass passes a generator over tens of millions of pairs: it must not be held."""
    tracemalloc.start()
    try:
        write_run(tmp_path / "big.run", _pairs(PAIRS))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < STREAMING_PEAK_BYTES
    assert (tmp_path / "big.run").stat().st_size == RUN_RECORD.size * PAIRS


def test_reduce_runs_merges_and_removes_duplicates(tmp_path: Path) -> None:
    paths = []
    for r in range(5):
        path = tmp_path / f"r{r}.run"
        write_run(path, ((k, d) for k in range(r, 50, 2) for d in (0, 1)))
        paths.append(path)
    final, passes = reduce_runs(paths, tmp_path, fanin=2)
    assert passes == 2
    assert len(final) <= 2
    merged = list(merge_pairs(read_run(p) for p in final))
    assert merged == sorted({(k, d) for r in range(5) for k in range(r, 50, 2) for d in (0, 1)})
