"""In-memory index built the obvious way, used as the oracle for rule S3.

It goes line by line through ``index_grams`` and ``key`` instead of the bulk
``text_keys`` path, so it checks the fast path as well as the disk format.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from trigrep.application.ports import PostingRef
from trigrep.domain.grams.base import GramScheme
from trigrep.domain.manifest import FileEntry


class MemoryIndex:
    """``IndexReader`` over documents held in memory."""

    def __init__(self, scheme: GramScheme, docs: Sequence[tuple[str, bytes]]) -> None:
        self._scheme = scheme
        self._docs = list(docs)
        postings: dict[int, set[int]] = defaultdict(set)
        for doc_id, (_path, text) in enumerate(self._docs):
            for line in text.split(b"\n"):
                for gram in scheme.index_grams(line):
                    postings[scheme.key(gram)].add(doc_id)
        self._postings = {k: sorted(v) for k, v in sorted(postings.items())}
        self._meta = {"backend": scheme.name, "backend_params": dict(scheme.params)}

    @property
    def meta(self) -> Mapping[str, Any]:
        """Backend and parameters."""
        return self._meta

    @property
    def n_files(self) -> int:
        """Number of documents."""
        return len(self._docs)

    def lookup(self, key: int) -> PostingRef | None:
        """``offset`` is unused; ``n_bytes`` is the count, for budget arithmetic."""
        docs = self._postings.get(key)
        if docs is None:
            return None
        return PostingRef(key, 0, len(docs), len(docs))

    def read(self, ref: PostingRef) -> list[int]:
        """The posting list of a key."""
        return list(self._postings[ref.key])

    def file(self, doc_id: int) -> FileEntry:
        """A synthetic file entry."""
        path, text = self._docs[doc_id]
        return FileEntry(path=path, size=len(text), mtime_ns=0, oid=b"\0" * 20)

    def iter_refs(self) -> Iterator[PostingRef]:
        """Every key in order."""
        for key, docs in self._postings.items():
            yield PostingRef(key, 0, len(docs), len(docs))

    def as_dict(self) -> dict[int, list[int]]:
        """All posting lists, for comparisons."""
        return dict(self._postings)
