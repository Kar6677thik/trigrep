"""Sparse n-grams: brute-force oracles, the abaaaaaab witness and P-sub (SPEC 4.6)."""

from __future__ import annotations

import hashlib
import itertools
import zlib
from collections.abc import Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st

from trigrep.adapters.memory_index import MemoryIndex
from trigrep.application import search as search_mod
from trigrep.application.search import Outcome, Search, SearchRequest
from trigrep.domain.errors import IncompatibleIndexError
from trigrep.domain.grams.registry import scheme_from_params
from trigrep.domain.grams.sparse import MIN_LEN, SparseScheme, blake2b8
from trigrep.domain.grams.trigram import TrigramScheme

CAPS = (16, 8)
WEIGHTS: dict[str, Callable[[bytes], int]] = {
    "crc32": zlib.crc32,
    "equal": lambda _p: 7,
    "two-valued": lambda p: zlib.crc32(p) % 2,
    "increasing": lambda p: (p[0] << 8) | p[1],
    "decreasing": lambda p: 0xFFFF - ((p[0] << 8) | p[1]),
}


def brute_all(s: bytes, weight: Callable[[bytes], int], cap: int) -> list[tuple[int, int]]:
    """Every eligible interval, straight from the definition."""
    w = [weight(s[i : i + 2]) for i in range(len(s) - 1)]
    out = []
    for a in range(len(s)):
        for b in range(a + MIN_LEN, min(a + cap, len(s)) + 1):
            interior = w[a + 1 : b - 2]
            if all(w[a] > x and w[b - 2] > x for x in interior):
                out.append((a, b))
    return out


def brute_cover(s: bytes, weight: Callable[[bytes], int], cap: int) -> list[bytes]:
    """Maximal eligible intervals: not strictly inside another eligible interval."""
    spans = brute_all(s, weight, cap)
    maximal = [
        (a, b)
        for a, b in spans
        if not any(c <= a and b <= d and (c, d) != (a, b) for c, d in spans)
    ]
    return sorted(s[a:b] for a, b in maximal)


def strings(alphabet: bytes, max_len: int) -> list[bytes]:
    return [
        bytes(chars) for n in range(max_len + 1) for chars in itertools.product(alphabet, repeat=n)
    ]


@pytest.mark.slow
@pytest.mark.parametrize("cap", CAPS)
@pytest.mark.parametrize("name", sorted(WEIGHTS))
def test_build_all_and_cover_equal_brute_force(cap: int, name: str) -> None:
    weight = WEIGHTS[name]
    scheme = SparseScheme(cap, weight)
    for s in strings(b"abc", 9):
        expected = [s[a:b] for a, b in brute_all(s, weight, cap)]
        assert scheme.index_grams(s) == expected, (s, name, cap)
        cover = scheme.query_grams(s)
        if len(s) < MIN_LEN:
            assert cover is None
        else:
            assert cover is not None
            assert sorted(cover) == brute_cover(s, weight, cap), (s, name, cap)


@pytest.mark.parametrize("cap", CAPS)
@pytest.mark.parametrize("name", sorted(WEIGHTS))
def test_s2_every_embedded_substring(cap: int, name: str) -> None:
    scheme = SparseScheme(cap, WEIGHTS[name])
    for s in strings(b"abc", 6):
        indexed = set(scheme.index_grams(s))
        for i in range(len(s)):
            for j in range(i + MIN_LEN, len(s) + 1):
                grams = scheme.query_grams(s[i:j])
                assert grams is not None
                assert set(grams) <= indexed, (s, s[i:j])


@pytest.mark.parametrize("cap", CAPS)
@pytest.mark.parametrize("length", [7, 8, 9, 15, 16, 17, 40])
@given(data=st.data())
def test_long_and_split_utf8_inputs(cap: int, length: int, data: st.DataObject) -> None:
    s = data.draw(st.binary(min_size=length, max_size=length).map(lambda b: b.replace(b"\n", b"x")))
    scheme = SparseScheme(cap)
    assert scheme.index_grams(s) == [s[a:b] for a, b in brute_all(s, zlib.crc32, cap)]
    cover = scheme.query_grams(s)
    assert cover is not None
    assert sorted(cover) == brute_cover(s, zlib.crc32, cap)


def test_repeated_and_tied_pairs() -> None:
    for s in (b"aaaaaaaaaa", b"abababababab", b"abcabcabcabc", "éééé".encode()):
        for cap in CAPS:
            assert SparseScheme(cap).index_grams(s) == [
                s[a:b] for a, b in brute_all(s, zlib.crc32, cap)
            ]
    assert SparseScheme().query_grams(b"ab") is None
    assert SparseScheme().query_grams(b"") is None


@given(st.binary(max_size=200))
def test_postings_per_line_are_at_most_twice_its_length(s: bytes) -> None:
    for cap in CAPS:
        assert len(SparseScheme(cap).index_grams(s)) <= 2 * len(s)


def test_key_golden() -> None:
    assert hashlib.blake2b(b"abc", digest_size=8).hexdigest() == GOLDEN_ABC
    assert blake2b8(b"abc") == int.from_bytes(bytes.fromhex(GOLDEN_ABC), "little")


GOLDEN_ABC = "d8bb14d833d59559"  # blake2b(b"abc", digest_size=8)


def test_abaaaaaab_witness() -> None:
    """Maximality depends on max_len: a reader that assumed 16 on an index built at 8
    would look up a key the index never stored."""
    ab, ba, aa = zlib.crc32(b"ab"), zlib.crc32(b"ba"), zlib.crc32(b"aa")
    assert ab > ba
    assert ab > aa
    literal = b"abaaaaaab"
    assert SparseScheme(16).query_grams(literal) == [literal]
    assert literal not in SparseScheme(8).index_grams(literal)
    saved = search_mod.SCAN_FRACTION
    search_mod.SCAN_FRACTION = 1.0
    try:
        _witness_lookups(literal)
    finally:
        search_mod.SCAN_FRACTION = saved


def _witness_lookups(literal: bytes) -> None:
    for cap in CAPS:
        scheme = SparseScheme(cap)
        docs = [("hit.txt", b"xx" + literal + b"yy\n"), ("other.txt", b"xyz\n")]
        reader = MemoryIndex(scheme, docs)
        stored = scheme_from_params("sparse", dict(reader.meta["backend_params"]))
        search = Search(reader, engine=None, scheme=stored, tree=None)  # type: ignore[arg-type]
        plan = search.plan(SearchRequest(literal.decode(), fixed=True))
        assert plan.outcome is Outcome.PLANNED
        assert plan.candidates == [0]


@pytest.mark.parametrize(("built", "asked"), [(8, 16), (16, 8)])
def test_cross_configuration_is_refused(built: int, asked: int) -> None:
    reader = MemoryIndex(SparseScheme(built), [("a.txt", b"abaaaaaab\n")])
    with pytest.raises(IncompatibleIndexError):
        Search(reader, engine=None, scheme=SparseScheme(asked), tree=None)  # type: ignore[arg-type]
    with pytest.raises(IncompatibleIndexError):
        Search(reader, engine=None, scheme=TrigramScheme(), tree=None)  # type: ignore[arg-type]
    with pytest.raises(IncompatibleIndexError):
        scheme_from_params("sparse", {**SparseScheme(built).params, "max_len": 12})


def _plan(reader: MemoryIndex, scheme: SparseScheme | TrigramScheme, literal: bytes) -> set[int]:
    search = Search(reader, engine=None, scheme=scheme, tree=None)  # type: ignore[arg-type]
    plan = search.plan(SearchRequest(literal.decode("utf-8"), fixed=True))
    assert plan.outcome in (Outcome.PLANNED, Outcome.NO_CANDIDATES, Outcome.SCAN_THRESHOLD)
    assert plan.candidates is not None
    return set(plan.candidates)


@given(
    lines=st.lists(st.text("abcdé xyz", min_size=3, max_size=30), min_size=1, max_size=8),
    pick=st.integers(0, 7),
    start=st.integers(0, 10),
    size=st.integers(3, 12),
)
def test_p_sub_sparse_candidates_are_within_trigram_candidates(
    lines: list[str], pick: int, start: int, size: int
) -> None:
    docs = [(f"f{i}.txt", (ln + "\n").encode()) for i, ln in enumerate(lines)]
    source = docs[pick % len(docs)][1].rstrip(b"\n")
    literal = source[start : start + size]
    if len(literal) < MIN_LEN:
        return
    try:
        literal.decode("utf-8")
    except UnicodeDecodeError:
        return
    saved = search_mod.DENSE_SKIP_FRACTION, search_mod.SCAN_FRACTION
    search_mod.DENSE_SKIP_FRACTION, search_mod.SCAN_FRACTION = 1.0, 1.0  # no shortcuts
    try:
        tri = TrigramScheme()
        tri_c = _plan(MemoryIndex(tri, docs), tri, literal)
        for cap in CAPS:
            sp = SparseScheme(cap)
            sparse_c = _plan(MemoryIndex(sp, docs), sp, literal)
            assert sparse_c <= tri_c
    finally:
        search_mod.DENSE_SKIP_FRACTION, search_mod.SCAN_FRACTION = saved
