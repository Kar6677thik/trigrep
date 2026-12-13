"""Streaming content checks for one blob.

A blob is read in pieces and never held whole. Each piece goes through the NUL
check, an incremental UTF-8 decoder and the git blob hash, so the export can
decide inclusion and prove the bytes match the commit in one pass.
"""

from __future__ import annotations

import codecs
import hashlib

from trigrep.domain.manifest import Exclusion, git_blob_oid_prefix


class BlobCheck:
    """Feed a blob's bytes with ``update``; ``finish`` gives the verdict."""

    def __init__(self, size: int) -> None:
        self._size = size
        self._seen = 0
        self._hash = hashlib.sha1(git_blob_oid_prefix(size), usedforsecurity=False)
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
        self._exclusion: Exclusion | None = None

    def update(self, chunk: bytes) -> None:
        """Consume the next piece of the blob."""
        self._seen += len(chunk)
        self._hash.update(chunk)
        if self._exclusion is not None:
            return
        if b"\0" in chunk:
            self._exclusion = Exclusion.BINARY
            return
        try:
            self._decoder.decode(chunk, final=False)
        except UnicodeDecodeError:
            self._exclusion = Exclusion.CONTENT_NOT_UTF8

    def finish(self) -> Exclusion | None:
        """Close the decoder; ``None`` means the blob belongs in the manifest."""
        if self._seen != self._size:
            raise ValueError(f"blob size mismatch: expected {self._size}, read {self._seen}")
        if self._exclusion is None:
            try:
                self._decoder.decode(b"", final=True)
            except UnicodeDecodeError:
                self._exclusion = Exclusion.CONTENT_NOT_UTF8
        return self._exclusion

    @property
    def oid(self) -> bytes:
        """The git blob id of the bytes seen so far."""
        return self._hash.digest()
