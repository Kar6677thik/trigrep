"""Read one backend's index: ``lookup.bin`` is memory-mapped, posting lists are read.

Every open and every read runs the structural checks of SPEC 4.2, so a damaged
file fails loudly with ``corrupt index`` instead of silently dropping candidates.
"""

from __future__ import annotations

import json
import mmap
import struct
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from trigrep.adapters.snapshot_dir import (
    FILES_BIN,
    LOOKUP_BIN,
    META_JSON,
    PATHS_BIN,
    POSTINGS_BIN,
    SnapshotDir,
)
from trigrep.application.ports import PostingRef
from trigrep.domain import postings
from trigrep.domain.errors import CorruptIndexError
from trigrep.domain.index_format import (
    FILE_RECORD,
    HEADER_SIZE,
    LOOKUP_RECORD,
    MAGIC_FILES,
    MAGIC_LOOKUP,
    MAGIC_PATHS,
    MAGIC_POSTINGS,
    check_header,
    check_lookup_entry,
    check_path_slice,
    unpack_file_record,
    unpack_lookup,
)
from trigrep.domain.manifest import FileEntry

_KEY = struct.Struct("<Q")


class MmapIndexReader:
    """``IndexReader`` over a snapshot directory and one backend."""

    def __init__(self, snapshot: SnapshotDir, backend: str) -> None:
        self._files = snapshot.read(FILES_BIN)
        check_header(self._files, MAGIC_FILES, FILE_RECORD.size)
        self._paths = snapshot.read(PATHS_BIN)
        check_header(self._paths, MAGIC_PATHS)
        self._n_files = (len(self._files) - HEADER_SIZE) // FILE_RECORD.size
        bdir = snapshot.backend_dir(backend)
        try:
            self._meta: dict[str, Any] = json.loads((bdir / META_JSON).read_bytes())
        except FileNotFoundError as exc:
            raise CorruptIndexError(
                f"corrupt index: no {backend} index in {snapshot.root}"
            ) from exc
        except json.JSONDecodeError as exc:
            raise CorruptIndexError("corrupt index: meta.json is not JSON") from exc
        try:
            self._lookup_fh = open(bdir / LOOKUP_BIN, "rb")  # noqa: SIM115 - closed in close()
        except FileNotFoundError as exc:
            raise CorruptIndexError("corrupt index: missing lookup.bin") from exc
        if self._lookup_fh.seek(0, 2) < HEADER_SIZE:
            self._lookup_fh.close()
            raise CorruptIndexError("corrupt index: lookup.bin shorter than its header")
        self._lookup = mmap.mmap(self._lookup_fh.fileno(), 0, access=mmap.ACCESS_READ)
        check_header(self._lookup, MAGIC_LOOKUP, LOOKUP_RECORD.size)
        self._n_entries = (len(self._lookup) - HEADER_SIZE) // LOOKUP_RECORD.size
        try:
            self._post = open(bdir / POSTINGS_BIN, "rb")  # noqa: SIM115 - closed in close()
        except FileNotFoundError as exc:
            self.close_lookup()
            raise CorruptIndexError("corrupt index: missing postings.bin") from exc
        self._post_len = self._post.seek(0, 2)
        self._post.seek(0)
        check_header(self._post.read(HEADER_SIZE), MAGIC_POSTINGS)

    def close_lookup(self) -> None:
        """Release the mapping."""
        self._lookup.close()
        self._lookup_fh.close()

    def close(self) -> None:
        """Release the mapping and file handles."""
        self.close_lookup()
        self._post.close()

    def __enter__(self) -> MmapIndexReader:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def meta(self) -> Mapping[str, Any]:
        """Parsed ``meta.json``."""
        return self._meta

    @property
    def n_files(self) -> int:
        """Number of documents."""
        return self._n_files

    def lookup(self, key: int) -> PostingRef | None:
        """Binary search over the mapped key table."""
        lo, hi = 0, self._n_entries
        data = self._lookup
        size = LOOKUP_RECORD.size
        while lo < hi:
            mid = (lo + hi) // 2
            (found,) = _KEY.unpack_from(data, HEADER_SIZE + mid * size)
            if found < key:
                lo = mid + 1
            elif found > key:
                hi = mid
            else:
                entry = unpack_lookup(data, mid)
                check_lookup_entry(entry, self._post_len, self._n_files)
                return PostingRef(entry.key, entry.offset, entry.n_docs, entry.n_bytes)
        return None

    def read(self, ref: PostingRef) -> list[int]:
        """One positional read of the list, then a full validation."""
        self._post.seek(ref.offset)
        data = self._post.read(ref.n_bytes)
        if len(data) != ref.n_bytes:
            raise CorruptIndexError("corrupt index: posting list truncated")
        return postings.decode(data, ref.n_docs, self._n_files)

    def file(self, doc_id: int) -> FileEntry:
        """The file-table row of a document."""
        if not 0 <= doc_id < self._n_files:
            raise CorruptIndexError("corrupt index: document id outside the file table")
        rec = unpack_file_record(self._files, doc_id)
        check_path_slice(rec, len(self._paths))
        try:
            path = self._paths[rec.path_off : rec.path_off + rec.path_len].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CorruptIndexError("corrupt index: path is not UTF-8") from exc
        return FileEntry(path=path, size=rec.size, mtime_ns=rec.mtime_ns, oid=rec.oid)

    def iter_refs(self) -> Iterator[PostingRef]:
        """Every lookup entry in order, checking that keys strictly increase."""
        previous = -1
        for i in range(self._n_entries):
            entry = unpack_lookup(self._lookup, i)
            if entry.key <= previous:
                raise CorruptIndexError("corrupt index: lookup keys not strictly increasing")
            previous = entry.key
            check_lookup_entry(entry, self._post_len, self._n_files)
            yield PostingRef(entry.key, entry.offset, entry.n_docs, entry.n_bytes)


def open_reader(root: Path, backend: str) -> MmapIndexReader:
    """Open a backend of the snapshot directory at ``root``."""
    return MmapIndexReader(SnapshotDir(root), backend)
