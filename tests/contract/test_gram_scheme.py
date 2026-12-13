"""Contract every ``GramScheme`` must pass (Liskov; rule S2 and the bulk-key equivalence)."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from trigrep.domain.errors import IncompatibleIndexError
from trigrep.domain.grams.base import GramScheme
from trigrep.domain.grams.registry import scheme_from_params
from trigrep.domain.grams.sparse import SparseScheme
from trigrep.domain.grams.trigram import TrigramScheme

SCHEMES: list[GramScheme] = [TrigramScheme(), SparseScheme(16), SparseScheme(8)]
small_bytes = st.binary(max_size=40) | st.text(alphabet="ab\néK", max_size=30).map(str.encode)


@pytest.fixture(params=SCHEMES, ids=lambda s: f"{s.name}-{dict(s.params).get('max_len', 3)}")
def scheme(request: pytest.FixtureRequest) -> GramScheme:
    s: GramScheme = request.param
    return s


@given(literal=st.binary(max_size=12), before=st.binary(max_size=8), after=st.binary(max_size=8))
def test_s2_query_grams_are_indexed(literal: bytes, before: bytes, after: bytes) -> None:
    for scheme in SCHEMES:
        line = (before + literal + after).replace(b"\n", b"")
        lit = literal.replace(b"\n", b"")
        grams = scheme.query_grams(lit)
        if grams is None:
            continue
        indexed = set(scheme.index_grams(line))
        assert set(grams) <= indexed


@given(text=small_bytes)
def test_text_keys_equal_per_line_keys(text: bytes) -> None:
    for scheme in SCHEMES:
        expected = {scheme.key(g) for line in text.split(b"\n") for g in scheme.index_grams(line)}
        assert scheme.text_keys(text) == expected


@given(text=small_bytes, cut=st.integers(0, 40))
def test_chunk_carry_over_preserves_keys(text: bytes, cut: int) -> None:
    for scheme in SCHEMES:
        cut_at = min(cut, len(text))
        first, second = text[:cut_at], text[cut_at:]
        tail = first[-scheme.overlap :] if scheme.overlap else b""
        assert scheme.text_keys(first) | scheme.text_keys(tail + second) == scheme.text_keys(text)


def test_short_literal_is_unconstrained(scheme: GramScheme) -> None:
    assert scheme.query_grams(b"") is None
    assert scheme.query_grams(b"ab") is None


def test_round_trip_through_registry(scheme: GramScheme) -> None:
    rebuilt = scheme_from_params(scheme.name, dict(scheme.params))
    assert rebuilt.params == scheme.params


def test_registry_refuses_other_params(scheme: GramScheme) -> None:
    with pytest.raises(IncompatibleIndexError):
        scheme_from_params(scheme.name, {**scheme.params, "extra": 1})
    with pytest.raises(IncompatibleIndexError):
        scheme_from_params("nonsense", {})


def test_trigram_key_golden() -> None:
    t = TrigramScheme()
    assert t.key(b"abc") == 0x616263
    assert t.key(b"\x00\x00\x01") == 1
    assert t.key(b"\xff\xff\xff") == 0xFFFFFF
    with pytest.raises(ValueError, match="3 bytes"):
        t.key(b"ab")
