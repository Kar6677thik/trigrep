"""Posting-list codec (``dv1``) and set operations.

A list is the first document id followed by the gaps to each next id, every value
an unsigned LEB128 varint. Decoding validates the list completely, because a
malformed list that still decodes could silently drop a candidate.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence

from trigrep.domain.errors import CorruptIndexError

CODEC_ID = "dv1"
GALLOP_RATIO = 32
_SEVEN_BITS = 0x7F
_CONTINUE = 0x80
_MAX_VARINT_BYTES = 10


def encode(doc_ids: Sequence[int]) -> bytes:
    """Encode strictly increasing, non-negative ids."""
    out = bytearray()
    previous = -1
    for doc in doc_ids:
        if doc <= previous:
            raise ValueError("document ids must be strictly increasing and non-negative")
        value = doc if previous < 0 else doc - previous
        previous = doc
        while value > _SEVEN_BITS:
            out.append((value & _SEVEN_BITS) | _CONTINUE)
            value >>= 7
        out.append(value)
    return bytes(out)


def decode(data: bytes, n_docs: int, n_files: int) -> list[int]:
    """Decode exactly ``n_docs`` ids from ``data`` and validate them.

    Raises:
        CorruptIndexError: the list does not hold exactly ``n_docs`` strictly
            increasing ids below ``n_files`` that consume exactly ``data``.
    """
    ids: list[int] = []
    current = -1
    value = 0
    shift = 0
    width = 0
    for byte in data:
        value |= (byte & _SEVEN_BITS) << shift
        width += 1
        if byte & _CONTINUE:
            shift += 7
            if width >= _MAX_VARINT_BYTES:
                raise CorruptIndexError("corrupt index: varint too long")
            continue
        if current < 0:
            current = value
        else:
            if value == 0:
                raise CorruptIndexError("corrupt index: posting list not strictly increasing")
            current += value
        ids.append(current)
        value = 0
        shift = 0
        width = 0
    if width:
        raise CorruptIndexError("corrupt index: truncated varint")
    if len(ids) != n_docs:
        raise CorruptIndexError(
            f"corrupt index: posting list holds {len(ids)} ids, lookup says {n_docs}"
        )
    if ids and ids[-1] >= n_files:
        raise CorruptIndexError("corrupt index: document id outside the file table")
    return ids


def intersect(a: Sequence[int], b: Sequence[int]) -> list[int]:
    """Intersect two sorted lists.

    When one list is at least ``GALLOP_RATIO`` times longer, each element of the
    short list is located in the long one by binary search, O(m log n); otherwise
    a C-level set intersection is used.
    """
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if not short:
        return []
    if len(long_) >= GALLOP_RATIO * len(short):
        out: list[int] = []
        lo = 0
        for doc in short:
            lo = bisect_left(long_, doc, lo)
            if lo == len(long_):
                break
            if long_[lo] == doc:
                out.append(doc)
        return out
    return sorted(set(short).intersection(long_))


def union(lists: Sequence[Sequence[int]]) -> list[int]:
    """Sorted union of several sorted lists."""
    merged: set[int] = set()
    for docs in lists:
        merged.update(docs)
    return sorted(merged)
