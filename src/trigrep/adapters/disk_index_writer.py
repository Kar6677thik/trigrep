"""Parallel, memory-bounded posting build into ``lookup.bin`` and ``postings.bin``.

The parent only queues batch *descriptors* (document ids and paths); workers open
the files themselves, read them in chunks, and flush sorted runs. At most
``workers`` batches are in flight. A final k-way merge writes the index.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path

from trigrep.adapters.fs_tree import long_path
from trigrep.adapters.run_files import merge_pairs, read_run, reduce_runs, write_run
from trigrep.application.ports import PostingStats
from trigrep.domain import postings
from trigrep.domain.grams.base import GramScheme
from trigrep.domain.grams.registry import scheme_from_params
from trigrep.domain.index_format import (
    MAGIC_LOOKUP,
    MAGIC_POSTINGS,
    LookupEntry,
    pack_header,
    pack_lookup,
)

CHUNK_BYTES = 1 << 20
BATCH_BYTES = 8 << 20
FILE_SET_MAX_KEYS = 200_000
RUN_MAX_POSTINGS = 1_000_000
MERGE_FANIN = 64


@dataclass(frozen=True, slots=True)
class BuildCaps:
    """The caps that bound a worker's memory, independent of corpus size."""

    chunk_bytes: int = CHUNK_BYTES
    batch_bytes: int = BATCH_BYTES
    file_set_max_keys: int = FILE_SET_MAX_KEYS
    run_max_postings: int = RUN_MAX_POSTINGS
    merge_fanin: int = MERGE_FANIN


@dataclass(frozen=True, slots=True)
class _Batch:
    seq: int
    docs: tuple[tuple[int, str], ...]


def make_batches(docs: Sequence[tuple[int, str, int]], batch_bytes: int) -> list[_Batch]:
    """Contiguous batches of at most ``batch_bytes``; a larger file is a batch alone."""
    batches: list[_Batch] = []
    current: list[tuple[int, str]] = []
    size = 0
    for doc_id, path, nbytes in docs:
        if current and size + nbytes > batch_bytes:
            batches.append(_Batch(len(batches), tuple(current)))
            current, size = [], 0
        current.append((doc_id, path))
        size += nbytes
    if current:
        batches.append(_Batch(len(batches), tuple(current)))
    return batches


def extract_batch(
    tree_root: str,
    backend: str,
    params: Mapping[str, object],
    batch: _Batch,
    runs_dir: str,
    caps: BuildCaps,
) -> list[str]:
    """Worker: extract keys for one batch and write sorted runs. Returns run paths."""
    scheme = scheme_from_params(backend, params)
    overlap = scheme.overlap
    buffer: list[tuple[int, int]] = []
    runs: list[str] = []

    def flush() -> None:
        if not buffer:
            return
        buffer.sort()
        path = Path(runs_dir) / f"b{batch.seq:07d}-{len(runs):04d}.run"
        write_run(path, buffer)
        runs.append(str(path))
        buffer.clear()

    for doc_id, rel in batch.docs:
        native = os.path.join(tree_root, *rel.split("/"))
        keys: set[int] = set()
        tail = b""
        with open(long_path(Path(native)), "rb") as fh:
            while chunk := fh.read(caps.chunk_bytes):
                data = tail + chunk
                keys |= scheme.text_keys(data)
                tail = data[-overlap:] if overlap else b""
                if len(keys) >= caps.file_set_max_keys:
                    buffer.extend((k, doc_id) for k in keys)
                    keys.clear()
                    if len(buffer) >= caps.run_max_postings:
                        flush()
        buffer.extend((k, doc_id) for k in keys)
        if len(buffer) >= caps.run_max_postings:
            flush()
    flush()
    return runs


class DiskPostingBuilder:
    """``PostingBuilder`` writing the on-disk format with worker processes."""

    def __init__(self, tree_root: Path, workers: int, caps: BuildCaps | None = None) -> None:
        self._tree_root = tree_root
        self._workers = workers
        self._caps = caps or BuildCaps()

    def build(
        self, scheme: GramScheme, docs: Sequence[tuple[int, str]], out_dir: Path
    ) -> PostingStats:
        """Index every document into ``out_dir``."""
        runs_dir = out_dir / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)
        sized = [
            (doc_id, path, os.stat(long_path(self._tree_root.joinpath(*path.split("/")))).st_size)
            for doc_id, path in docs
        ]
        batches = make_batches(sized, self._caps.batch_bytes)
        run_paths = [Path(p) for p in self._extract(scheme, batches, runs_dir)]
        run_sizes = [p.stat().st_size for p in run_paths]
        final_runs, passes = reduce_runs(run_paths, runs_dir, self._caps.merge_fanin)
        n_keys, n_postings = write_index(merge_pairs(read_run(p) for p in final_runs), out_dir)
        shutil.rmtree(runs_dir)
        return PostingStats(
            n_keys=n_keys,
            n_postings=n_postings,
            n_runs=len(run_paths),
            merge_passes=passes + 1,
            peak_run_bytes=max(run_sizes, default=0),
            total_run_bytes=sum(run_sizes),
        )

    def _extract(self, scheme: GramScheme, batches: list[_Batch], runs_dir: Path) -> list[str]:
        args = (str(self._tree_root), scheme.name, dict(scheme.params))
        if self._workers <= 1:
            out: list[str] = []
            for batch in batches:
                out.extend(extract_batch(*args, batch, str(runs_dir), self._caps))
            return out
        results: dict[int, list[str]] = {}
        pending: set[Future[list[str]]] = set()
        seq_of: dict[Future[list[str]], int] = {}
        queue = iter(batches)
        with ProcessPoolExecutor(max_workers=self._workers) as pool:
            for batch in _take(queue, self._workers):
                fut = pool.submit(extract_batch, *args, batch, str(runs_dir), self._caps)
                pending.add(fut)
                seq_of[fut] = batch.seq
            while pending:
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                for fut in done:
                    results[seq_of.pop(fut)] = fut.result()
                    for batch in _take(queue, 1):
                        nxt = pool.submit(extract_batch, *args, batch, str(runs_dir), self._caps)
                        pending.add(nxt)
                        seq_of[nxt] = batch.seq
        return [p for seq in sorted(results) for p in results[seq]]


def _take(it: Iterator[_Batch], n: int) -> list[_Batch]:
    out: list[_Batch] = []
    for _ in range(n):
        try:
            out.append(next(it))
        except StopIteration:
            break
    return out


def write_index(pairs: Iterator[tuple[int, int]], out_dir: Path) -> tuple[int, int]:
    """Group a sorted, de-duplicated pair stream by key and write the two files."""
    n_keys = 0
    n_postings = 0
    with (
        open(out_dir / "lookup.bin", "wb") as lookup,
        open(out_dir / "postings.bin", "wb") as post,
    ):
        lookup.write(pack_header(MAGIC_LOOKUP))
        post.write(pack_header(MAGIC_POSTINGS))
        offset = len(pack_header(MAGIC_POSTINGS))
        current_key: int | None = None
        docs: list[int] = []

        def emit() -> None:
            nonlocal offset, n_keys, n_postings
            assert current_key is not None  # noqa: S101 - only called with a key
            data = postings.encode(docs)
            post.write(data)
            lookup.write(pack_lookup(LookupEntry(current_key, offset, len(docs), len(data))))
            offset += len(data)
            n_keys += 1
            n_postings += len(docs)

        for key, doc in pairs:
            if key != current_key:
                if current_key is not None:
                    emit()
                current_key = key
                docs = []
            docs.append(doc)
        if current_key is not None:
            emit()
    return n_keys, n_postings
