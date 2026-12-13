"""Soundness rules S1 and S4, and an in-memory P-end (SPEC 4.6).

S1: if a line contains a match of the pattern, the line satisfies its literal
query. Checked on lines built to match (so the implication is not vacuous) and
exhaustively on short strings over {a, b} with Python ``re`` as a secondary
oracle on the ASCII, case-sensitive subset.

S4 and recall: for every backend configuration, whatever the dense-skip setting
or key collisions, the candidate set of a planned query contains every file with
a matching line.
"""

from __future__ import annotations

import itertools
import random
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.strategies import ALPHABET, P, case_variant, patterns
from trigrep.adapters.memory_index import MemoryIndex
from trigrep.application import search as search_mod
from trigrep.application.ports import FileStat
from trigrep.application.search import Outcome, Search, SearchRequest
from trigrep.domain import query as q
from trigrep.domain.grams.base import GramScheme
from trigrep.domain.grams.sparse import SparseScheme
from trigrep.domain.grams.trigram import TrigramScheme
from trigrep.domain.planner import BudgetExceeded, Unsupported, plan_literals


def _plan_or_none(pattern: str, *, ignore_case: bool) -> q.Query | None:
    try:
        return plan_literals(pattern, fixed=False, ignore_case=ignore_case)
    except (Unsupported, BudgetExceeded):
        return None


@given(patterns, st.booleans(), st.integers(0, 2**32), st.text(ALPHABET, max_size=4))
def test_s1_lines_built_to_match_satisfy_the_query(
    pattern: P, ignore_case: bool, seed: int, context: str
) -> None:
    query = _plan_or_none(pattern.render(), ignore_case=ignore_case)
    if query is None:
        return
    rng = random.Random(seed)
    for _ in range(5):
        match = pattern.sample(rng)
        if ignore_case:
            match = case_variant(match, rng)
        line = context + match + context[::-1]
        assert q.holds(query, line.encode()), (pattern.render(), line)


_ATOMS = [
    "a",
    "b",
    "ab",
    "[ab]",
    ".",
    "(?:ab|ba)",
    "a*",
    "b+",
    "(?:a|b)?",
    "a{2}",
    "(?:ab){1,2}",
    "^",
    "$",
    "\\b",
    "(?:aa|b)",
    "[a]",
]


def _fixed_patterns() -> list[str]:
    combos = itertools.chain(
        itertools.product(_ATOMS, repeat=2), itertools.product(_ATOMS[:10], repeat=3)
    )
    return [*sorted({"".join(c) for c in combos})[:200], "aab|bba", "(?:a|ab)(?:b|ba)"]


def _strings() -> Iterator[str]:
    for n in range(7):
        for chars in itertools.product("ab", repeat=n):
            yield "".join(chars)


STRINGS = list(_strings())


@pytest.mark.parametrize("pattern", _fixed_patterns())
def test_s1_exhaustive_short_strings(pattern: str) -> None:
    for ignore_case, re_flags in ((False, 0), (True, re.IGNORECASE)):
        query = _plan_or_none(pattern, ignore_case=ignore_case)
        assert query is not None
        compiled = re.compile(pattern, re_flags)
        for s in STRINGS:
            for line in (s, s.upper()):
                if compiled.search(line):
                    assert q.holds(query, line.encode()), (pattern, line, ignore_case)


@dataclass
class _NoTree:
    def stat(self, path: str) -> FileStat:  # pragma: no cover - plan() never stats
        raise AssertionError(path)


class _Colliding:
    """Every key of ``inner`` folded into 7 buckets: collisions may only widen candidate sets."""

    def __init__(self, inner: GramScheme) -> None:
        self._inner = inner
        self.name = inner.name
        self.params = inner.params
        self.overlap = inner.overlap

    def index_grams(self, line: bytes) -> Iterable[bytes]:
        return self._inner.index_grams(line)

    def query_grams(self, literal: bytes) -> Sequence[bytes] | None:
        return self._inner.query_grams(literal)

    def key(self, gram: bytes) -> int:
        return self._inner.key(gram) % 7

    def text_keys(self, text: bytes) -> set[int]:
        return {k % 7 for k in self._inner.text_keys(text)}


SCHEMES: dict[str, GramScheme] = {
    "trigram": TrigramScheme(),
    "sparse-16": SparseScheme(16),
    "sparse-8": SparseScheme(8),
}


def _truth(pattern: str, docs: list[tuple[str, bytes]]) -> set[int]:
    compiled = re.compile(pattern)
    return {
        i
        for i, (_, body) in enumerate(docs)
        if any(compiled.search(line) for line in body.decode().split("\n"))
    }


docs_strategy = st.lists(
    st.lists(st.text([*ALPHABET, "o", "f", "r", "d", "e", " "], max_size=12), max_size=4),
    min_size=1,
    max_size=8,
)


@pytest.mark.parametrize("dense", [0.0, 0.3, 0.5, 1.0])
@pytest.mark.parametrize("colliding", [False, True])
@pytest.mark.parametrize("backend", sorted(SCHEMES))
@given(pattern=patterns, lines=docs_strategy, seed=st.integers(0, 2**32))
def test_candidates_contain_every_matching_file(
    dense: float,
    colliding: bool,
    backend: str,
    pattern: P,
    lines: list[list[str]],
    seed: int,
) -> None:
    rng = random.Random(seed)
    lines[0].append("x" + pattern.sample(rng) + "y")  # at least one file should match
    docs = [(f"f{i}.txt", "\n".join(ls).encode()) for i, ls in enumerate(lines)]
    scheme: GramScheme = _Colliding(SCHEMES[backend]) if colliding else SCHEMES[backend]
    reader = MemoryIndex(scheme, docs)
    search = Search(reader, engine=None, scheme=scheme, tree=_NoTree())  # type: ignore[arg-type]
    rendered = pattern.render()
    saved = search_mod.DENSE_SKIP_FRACTION
    search_mod.DENSE_SKIP_FRACTION = dense
    try:
        plan = search.plan(SearchRequest(rendered))
    finally:
        search_mod.DENSE_SKIP_FRACTION = saved
    if plan.outcome in (Outcome.PLANNED, Outcome.NO_CANDIDATES, Outcome.SCAN_THRESHOLD):
        if plan.candidates is None:
            return
        try:
            truth = _truth(rendered, docs)
        except re.error:
            return
        assert truth <= set(plan.candidates), (rendered, docs)
