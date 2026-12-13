"""Ports: the small interfaces the use cases depend on.

Concrete implementations live in ``trigrep.adapters`` and are wired together only
in ``trigrep.bootstrap``.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from trigrep.domain.grams.base import GramScheme
from trigrep.domain.manifest import FileEntry, TreeEntry
from trigrep.domain.snapshot import CommitId


@dataclass(frozen=True, slots=True)
class Blob:
    """A blob streamed from the object database in pieces."""

    oid: bytes
    size: int
    chunks: Iterator[bytes]


@dataclass(frozen=True, slots=True)
class FileStat:
    """Size and modification time of an exported file."""

    size: int
    mtime_ns: int


class SnapshotSource(Protocol):
    """Reads one commit's tree and blobs without a checkout."""

    def resolve(self, rev: str) -> CommitId:
        """Resolve a revision to a full commit id."""
        ...

    def list_tree(self, commit: CommitId) -> list[TreeEntry]:
        """Every entry of the commit's tree, recursively."""
        ...

    def iter_blobs(self, oids: Sequence[bytes]) -> Iterator[Blob]:
        """Stream the given blobs in order; each must be consumed before the next."""
        ...


class TreeFileWriter(Protocol):
    """A file being written into the export."""

    def write(self, chunk: bytes) -> None:
        """Append bytes."""
        ...

    def commit(self) -> FileStat:
        """Move the finished file into place, read-only, and return its stat."""
        ...

    def discard(self) -> None:
        """Remove the partial file."""
        ...


@dataclass(frozen=True, slots=True)
class TreeWalk:
    """What is actually present under ``tree/``."""

    files: frozenset[str]
    dirs: frozenset[str]
    other: frozenset[str] = field(default_factory=frozenset)  # links, junctions, devices


class TreeStore(Protocol):
    """The exported, read-only snapshot tree."""

    @property
    def root(self) -> Path:
        """Directory ripgrep runs in."""
        ...

    def create(self, path: str) -> TreeFileWriter:
        """Start writing the file at the manifest path ``path``."""
        ...

    def stat(self, path: str) -> FileStat:
        """Size and mtime of an exported file."""
        ...

    def read_chunks(self, path: str, chunk_bytes: int) -> Iterator[bytes]:
        """Read an exported file in pieces."""
        ...

    def walk(self) -> TreeWalk:
        """Every entry under the tree, without following links."""
        ...

    def finalize(self) -> None:
        """Make the directories read-only once the export is complete."""
        ...


class SnapshotStore(Protocol):
    """A snapshot directory: tables, the export and one subdirectory per backend."""

    @property
    def root(self) -> Path:
        """The snapshot directory."""
        ...

    def tree(self) -> TreeStore:
        """The exported tree."""
        ...

    def has_snapshot(self) -> bool:
        """Whether an export has completed here."""
        ...

    def backend_dir(self, backend: str) -> Path:
        """Directory of one backend's index files."""
        ...

    def read(self, name: str) -> bytes:
        """Whole contents of a file relative to the root."""
        ...

    def write(self, name: str, data: bytes) -> None:
        """Write a file relative to the root."""
        ...

    def digest(self, name: str) -> dict[str, object]:
        """``{"sha256": ..., "len": ...}`` of a file relative to the root."""
        ...

    def check_no_links(self, backend: str) -> None:
        """Refuse links among the directory's own entries."""
        ...

    def remove_backend(self, backend: str) -> None:
        """Delete one backend's files."""
        ...

    def remove_all(self) -> None:
        """Delete the whole directory."""
        ...


@dataclass(frozen=True, slots=True)
class PostingStats:
    """Counts reported by a posting build."""

    n_keys: int
    n_postings: int
    n_runs: int
    merge_passes: int
    peak_run_bytes: int
    total_run_bytes: int


class PostingBuilder(Protocol):
    """Extracts gram keys from the export and writes ``lookup.bin``/``postings.bin``."""

    def build(
        self, scheme: GramScheme, docs: Sequence[tuple[int, str]], out_dir: Path
    ) -> PostingStats:
        """Index every ``(doc_id, path)`` into ``out_dir``."""
        ...


@dataclass(frozen=True, slots=True)
class PostingRef:
    """Where one key's posting list lives."""

    key: int
    offset: int
    n_docs: int
    n_bytes: int


class IndexReader(Protocol):
    """Read access to one backend's index of one snapshot."""

    @property
    def meta(self) -> Mapping[str, Any]:
        """Parsed ``meta.json`` of the backend."""
        ...

    @property
    def n_files(self) -> int:
        """Number of documents."""
        ...

    def lookup(self, key: int) -> PostingRef | None:
        """Find a key; ``None`` means an empty posting list."""
        ...

    def read(self, ref: PostingRef) -> list[int]:
        """Decode and validate one posting list."""
        ...

    def file(self, doc_id: int) -> FileEntry:
        """The file-table row of a document."""
        ...

    def iter_refs(self) -> Iterator[PostingRef]:
        """Every lookup entry, in key order (used by verification)."""
        ...


@dataclass(frozen=True, slots=True)
class EngineResult:
    """What one ripgrep run produced. Output is empty when it was streamed through."""

    exit_code: int
    stdout: bytes = b""
    stderr: bytes = b""


class SearchEngine(Protocol):
    """The pinned ripgrep, run in the exported tree (SPEC section 5.2)."""

    def scan_all(self, flags: Sequence[str], pattern: str, *, ordered: bool) -> EngineResult:
        """Reference (ordered) or baseline (unordered) run over ``.``."""
        ...

    def scan_files(
        self, flags: Sequence[str], pattern: str, paths: Sequence[str], *, ordered: bool
    ) -> EngineResult:
        """Verify a non-empty candidate list given through ``--in0=-``."""
        ...

    def validate(self, flags: Sequence[str], pattern: str) -> EngineResult:
        """Compile-check the pattern over an empty input stream."""
        ...
