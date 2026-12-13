"""Correctness gate on corpus-mini: G2 fixtures and G3 drawn patterns (SPEC 5.4).

Every case compares trigrep with the reference command of SPEC 5.2 on output,
exit code and, for exit 2, diagnostics. The tolerance is zero.
"""

from __future__ import annotations

import hashlib

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.conftest import BuiltIndex, reference, trigrep_search
from tests.strategies import JUNK, P, patterns
from trigrep.application.search import Outcome, SearchRequest
from trigrep.bootstrap import search_use_case
from trigrep.settings import Settings


def _flags(fixed: bool, ignore_case: bool) -> list[str]:
    return (["-F"] if fixed else []) + (["-i"] if ignore_case else [])


def _sorted_digest(data: bytes) -> str:
    return hashlib.sha256(b"\n".join(sorted(data.split(b"\n")))).hexdigest()


def assert_same(
    index: BuiltIndex,
    settings: Settings,
    pattern: str,
    *,
    fixed: bool = False,
    ignore_case: bool = False,
) -> Outcome:
    """Ordered and unordered runs equal the reference; return the outcome."""
    flags = _flags(fixed, ignore_case)
    code, out, err = reference(index.root, settings, flags, pattern)
    got = trigrep_search(
        index.root, settings, SearchRequest(pattern, fixed=fixed, ignore_case=ignore_case)
    )
    assert got.result.exit_code == code, (pattern, flags, got.outcome)
    assert got.result.stdout == out, (pattern, flags, got.outcome)
    if code == 2:
        assert got.result.stderr == err, (pattern, flags)
    ucode, uout, _ = reference(index.root, settings, flags, pattern, ordered=False)
    unordered = trigrep_search(
        index.root,
        settings,
        SearchRequest(pattern, fixed=fixed, ignore_case=ignore_case, ordered=False),
    )
    assert unordered.result.exit_code == ucode
    assert _sorted_digest(unordered.result.stdout) == _sorted_digest(uout)
    return got.outcome


def candidates(
    index: BuiltIndex, settings: Settings, request: SearchRequest
) -> tuple[Outcome, list[str], int]:
    """The pre-fallback plan: outcome, candidate paths and manifest size."""
    search, reader = search_use_case(index.root, "trigram", settings, capture=True)
    try:
        plan = search.plan(request)
        paths = [reader.file(i).path for i in plan.candidates or []]
        return plan.outcome, paths, reader.n_files
    finally:
        reader.close()


G2_REGEX = [
    "foo",
    "order foo (one|two)",
    "(alpha|beta) foo",
    "^order",
    "foo$",
    "\\bfoo\\b",
    "needle_\\w+",
    "needle_(in|deep)",
    "na[iï]ve_func",
    "r.sum.",
    "dash fo+",
    "fo{2}",
    "(?:space|hidden|ignored) foo",
    "last line foo$",
    "^$",
    "x{3}",
    "[Ff][Oo][Oo]",
    "\\.txt",
    "[a-c]lpha",
    "(kappa|lambda)+ ",
    "foo|a",
    "ab.cd",
    "",
    "\\d+",
    "e\\s",
    "BAR",
    "deep needle_deep",
    "zzzz|yyyy",
    "(ab){3}",
    "[rbc]at",
]


@pytest.mark.parametrize("pattern", G2_REGEX)
@pytest.mark.parametrize("ignore_case", [False, True])
def test_g2_regex_fixtures(
    mini_index: BuiltIndex, rg_settings: Settings, pattern: str, ignore_case: bool
) -> None:
    assert_same(mini_index, rg_settings, pattern, ignore_case=ignore_case)


@pytest.mark.parametrize(
    ("pattern", "fixed", "target"),
    [
        ("foo", True, "upper.txt"),
        ("[K]at", False, "kelvin.txt"),
        ("sat", True, "longs.txt"),
    ],
)
def test_g2_case_folding_is_planned_and_keeps_the_target(
    mini_index: BuiltIndex, rg_settings: Settings, pattern: str, fixed: bool, target: str
) -> None:
    request = SearchRequest(pattern, fixed=fixed, ignore_case=True)
    outcome, paths, n_files = candidates(mini_index, rg_settings, request)
    assert outcome is Outcome.PLANNED
    assert target in paths
    assert len(paths) < n_files
    assert_same(mini_index, rg_settings, pattern, fixed=fixed, ignore_case=True)


@pytest.mark.parametrize(
    ("pattern", "ignore_case"),
    [
        ("[a-z]", True),
        ("fooͅ", True),
        ("sat", True),
        ("kat", True),
        ("FOO", True),
    ],
)
def test_g2_case_folding_outputs(
    mini_index: BuiltIndex, rg_settings: Settings, pattern: str, ignore_case: bool
) -> None:
    assert_same(mini_index, rg_settings, pattern, ignore_case=ignore_case)


@pytest.mark.parametrize(
    "pattern",
    [
        "needle_in_long_line",
        "order foo (one|two)",
        "dash fo+",
        "deep needle_\\w+",
        "na[iï]ve_func",
        "(?:space|hidden) foo",
    ],
)
def test_p_useful_patterns_are_planned_below_the_manifest(
    mini_index: BuiltIndex, rg_settings: Settings, pattern: str
) -> None:
    outcome, paths, n_files = candidates(mini_index, rg_settings, SearchRequest(pattern))
    assert outcome is Outcome.PLANNED, outcome
    assert 0 < len(paths) < n_files


@pytest.mark.parametrize(
    "pattern",
    [
        "(a)\\1",  # invalid under the default engine: ripgrep's error
        "\\p{L}foo",  # valid, unsupported: scan
        "a\nb",  # literal LF
        "zzz(\\w{1000}){10}",  # planned, no candidates, too big for ripgrep
        "(" * 100 + "a" + ")" * 100,  # excessive nesting
        "zzqqxx_absent",  # key absent from the table
        "a{2,1}",
        "[z-a]",
        *JUNK,
    ],
)
def test_rule_e_errors_and_fallbacks(
    mini_index: BuiltIndex, rg_settings: Settings, pattern: str
) -> None:
    assert_same(mini_index, rg_settings, pattern)


@given(
    pattern=st.one_of(patterns, st.sampled_from(JUNK).map(lambda j: P("lit", j))),
    fixed=st.booleans(),
    ignore_case=st.booleans(),
)
def test_g3_drawn_patterns(
    mini_index: BuiltIndex, rg_settings: Settings, pattern: P, fixed: bool, ignore_case: bool
) -> None:
    rendered = pattern.text if pattern.kind == "lit" and pattern.text in JUNK else pattern.render()
    assert_same(mini_index, rg_settings, rendered, fixed=fixed, ignore_case=ignore_case)
