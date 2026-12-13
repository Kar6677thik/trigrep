"""Sorted runs of ``(key, doc_id)`` pairs and their k-way merge (SPEC 4.4).

A run is a flat file of 12-byte little-endian records ``(u64 key, u32 doc)``
sorted by ``(key, doc)``. Runs may contain the same pair more than once (a file
whose key set spilled mid-file), so the merge removes duplicates. Runs are not
assumed to cover disjoint document ranges.
"""

from __future__ import annotations

import heapq
import struct
from collections.abc import Iterable, Iterator
from pathlib import Path

RUN_RECORD = struct.Struct("<QI")
_READ_BLOCK = 1 << 16  # records per read


def write_run(path: Path, pairs: Iterable[tuple[int, int]]) -> int:
    """Write already-sorted pairs in blocks; returns the byte size.

    Streaming matters: a merge pass hands this a generator over tens of millions
    of pairs, which must never be held in memory at once.
    """
    pack = RUN_RECORD.pack
    block: list[bytes] = []
    size = 0
    with open(path, "wb") as fh:
        for key, doc in pairs:
            block.append(pack(key, doc))
            if len(block) >= _READ_BLOCK:
                size += fh.write(b"".join(block))
                block.clear()
        size += fh.write(b"".join(block))
    return size


def read_run(path: Path) -> Iterator[tuple[int, int]]:
    """Stream a run's pairs in order."""
    block = RUN_RECORD.size * _READ_BLOCK
    with open(path, "rb") as fh:
        while data := fh.read(block):
            yield from RUN_RECORD.iter_unpack(data)


def merge_pairs(runs: Iterable[Iterator[tuple[int, int]]]) -> Iterator[tuple[int, int]]:
    """Merge sorted pair streams, dropping duplicates."""
    last: tuple[int, int] | None = None
    for pair in heapq.merge(*runs):
        if pair != last:
            yield pair
            last = pair


def reduce_runs(paths: list[Path], work_dir: Path, fanin: int) -> tuple[list[Path], int]:
    """Merge groups of ``fanin`` runs until at most ``fanin`` remain.

    Returns the remaining runs and the number of intermediate passes made.
    """
    passes = 0
    current = list(paths)
    while len(current) > fanin:
        passes += 1
        merged: list[Path] = []
        for i in range(0, len(current), fanin):
            group = current[i : i + fanin]
            out = work_dir / f"pass{passes}-{i // fanin}.run"
            write_run(out, merge_pairs(read_run(p) for p in group))
            for p in group:
                p.unlink()
            merged.append(out)
        current = merged
    return current, passes
