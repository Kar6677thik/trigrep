from __future__ import annotations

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
    with pytest.raises(CorruptIndexError, match="truncated"):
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
