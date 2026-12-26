from __future__ import annotations

from itertools import accumulate

import pytest
from hypothesis import given
from hypothesis import strategies as st

from trigrep.domain import postings
from trigrep.domain.errors import CorruptIndexError

sorted_ids = st.lists(st.integers(0, 2**32 - 1), unique=True).map(sorted)


def test_golden_vectors() -> None:
    assert postings.encode([]) == b""
    assert postings.encode([0]) == b"\x00"
    assert postings.encode([5, 6, 300]) == b"\x05\x01\xa6\x02"
    assert postings.encode([127, 128]) == b"\x7f\x01"
    assert postings.encode([2**32 - 1]) == b"\xff\xff\xff\xff\x0f"


@given(sorted_ids)
def test_round_trip(ids: list[int]) -> None:
    data = postings.encode(ids)
    assert postings.decode(data, len(ids), 2**32) == ids


def reference_decode(data: bytes, n_docs: int, n_files: int) -> list[int] | None:
    """The byte-by-byte decoder of format v1; ``None`` for any malformed list."""
    ids: list[int] = []
    current, value, width = -1, 0, 0
    for byte in data:
        value |= (byte & 0x7F) << (7 * width)
        width += 1
        if byte & 0x80:
            if width >= 10:
                return None
            continue
        if current >= 0 and value == 0:
            return None
        current = value if current < 0 else current + value
        ids.append(current)
        value = width = 0
    if width or len(ids) != n_docs or (ids and ids[-1] >= n_files):
        return None
    return ids


def decode_or_none(data: bytes, n_docs: int, n_files: int) -> list[int] | None:
    try:
        return postings.decode(data, n_docs, n_files)
    except CorruptIndexError:
        return None


varint_bytes = st.one_of(st.integers(0, 3), st.integers(0x7E, 0x82), st.integers(0, 255))


@given(st.lists(varint_bytes, max_size=40).map(bytes), st.integers(-1, 1))
def test_decode_accepts_and_refuses_what_the_reference_does(data: bytes, off: int) -> None:
    n_docs = max(0, sum(b < 0x80 for b in data) + off)
    for n_files in (100, 2**80):
        assert decode_or_none(data, n_docs, n_files) == reference_decode(data, n_docs, n_files)


@given(st.lists(st.sampled_from([1, 2, 127, 128, 129, 16383, 16384, 2**21]), max_size=300))
def test_decode_mixed_gap_widths(gaps: list[int]) -> None:
    ids = list(accumulate(gaps))
    assert postings.decode(postings.encode(ids), len(ids), 2**40) == ids


@pytest.mark.parametrize("ids", [[1, 1], [3, 2], [-1]])
def test_encode_refuses_non_increasing(ids: list[int]) -> None:
    with pytest.raises(ValueError, match="strictly increasing"):
        postings.encode(ids)


def test_decode_refuses_wrong_count() -> None:
    data = postings.encode([1, 2, 3])
    with pytest.raises(CorruptIndexError, match="holds 3 ids"):
        postings.decode(data, 2, 10)
    with pytest.raises(CorruptIndexError, match="holds 3 ids"):
        postings.decode(data, 4, 10)


def test_decode_refuses_zero_gap_truncation_and_range() -> None:
    with pytest.raises(CorruptIndexError, match="strictly increasing"):
        postings.decode(b"\x01\x00", 2, 10)
    with pytest.raises(CorruptIndexError, match="varint truncated"):
        postings.decode(b"\x81", 1, 10)
    with pytest.raises(CorruptIndexError, match="outside the file table"):
        postings.decode(postings.encode([3, 10]), 2, 10)
    with pytest.raises(CorruptIndexError, match="too long"):
        postings.decode(b"\xff" * 11, 1, 10)


@given(sorted_ids, sorted_ids)
def test_intersect_matches_sets(a: list[int], b: list[int]) -> None:
    assert postings.intersect(a, b) == sorted(set(a) & set(b))


@given(st.lists(st.integers(0, 10**6), min_size=1, max_size=3, unique=True).map(sorted))
def test_intersect_gallop_branch(short: list[int]) -> None:
    long_ = sorted(set(range(0, 10**5, 3)) | {short[0]})
    assert len(long_) >= postings.GALLOP_RATIO * len(short)
    assert postings.intersect(short, long_) == sorted(set(short) & set(long_))


@given(st.lists(sorted_ids, max_size=4))
def test_union_matches_sets(lists: list[list[int]]) -> None:
    expected: set[int] = set().union(*lists) if lists else set()
    assert postings.union(lists) == sorted(expected)
