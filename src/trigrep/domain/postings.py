"""Posting-list codec (``dv1``) and set operations.

A list is the first document id followed by the gaps to each next id, every value
an unsigned LEB128 varint. Decoding validates the list completely, because a
malformed list that still decodes could silently drop a candidate.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Sequence
from itertools import accumulate

from trigrep.domain.errors import CorruptIndexError

CODEC_ID = "dv1"
GALLOP_RATIO = 32
_SEVEN_BITS = 0x7F
_CONTINUE = 0x80
_MAX_VARINT_BYTES = 10
_CONTINUE_BYTES = bytes(range(_CONTINUE, 256))
_LONG_VARINT = re.compile(rb"[\x80-\xff]+[\x00-\x7f]")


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

    Most gaps fit in one byte, so runs of those are copied whole and Python code
    runs only for the longer varints.

    Raises:
        CorruptIndexError: the list does not hold exactly ``n_docs`` strictly
            increasing ids below ``n_files`` that consume exactly ``data``.
    """
    unfinished = len(data) - len(data.rstrip(_CONTINUE_BYTES))
    if unfinished:
        fault = "too long" if unfinished >= _MAX_VARINT_BYTES else "truncated"
        raise CorruptIndexError(f"corrupt index: varint {fault}")
    if data.isascii():
        gaps = list(data)  # every varint is a single byte
    else:
        gaps = []
        end = 0
        for match in _LONG_VARINT.finditer(data):
            start = match.start()
            gaps.extend(data[end:start])
            end = match.end()
            if end - start > _MAX_VARINT_BYTES:
                raise CorruptIndexError("corrupt index: varint too long")
            value = 0
            for byte in reversed(data[start:end]):
                value = value << 7 | byte & _SEVEN_BITS
            gaps.append(value)
        gaps.extend(data[end:])
    if 0 in gaps and 0 in gaps[1:]:  # only the first value may be zero
        raise CorruptIndexError("corrupt index: posting list not strictly increasing")
    ids = list(accumulate(gaps))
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
