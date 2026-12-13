"""Parser, query algebra and stage-1 analysis: the named cases of SPEC 4.5."""

from __future__ import annotations

import pytest

from trigrep.domain import query as q
from trigrep.domain.grams.trigram import TrigramScheme
from trigrep.domain.planner import gram_query, plan_literals
from trigrep.domain.regex import literals
from trigrep.domain.regex.ast import CLASS_MAX, WIDE, Cls, Concat, Lit
from trigrep.domain.regex.parser import (
    AST_MAX_DEPTH,
    PATTERN_MAX_BYTES,
    BudgetExceeded,
    Unsupported,
    parse,
)


def L(s: str) -> q.Query:  # noqa: N802
    return q.lit(s.encode())


def plan(pattern: str, *, fixed: bool = False, ignore_case: bool = False) -> q.Query:
    return plan_literals(pattern, fixed=fixed, ignore_case=ignore_case)


# --- algebra ---------------------------------------------------------------


def test_algebra_identities() -> None:
    a, b = L("abc"), L("xyz")
    assert q.lit(b"") is q.ALL
    assert q.and_() is q.ALL
    assert q.and_(a, q.ALL) == a
    assert q.or_([a, q.ALL]) is q.ALL
    assert q.and_(a, q.and_(a, b)) == q.And((a, b))
    assert q.or_([a, q.or_([b, a])]) == q.Or((a, b))
    with pytest.raises(ValueError, match="at least one"):
        q.or_([])


# --- parser ----------------------------------------------------------------


@pytest.mark.parametrize(
    "pattern",
    [
        "foo",
        "a|b",
        "(a)(?:b)",
        "[abc]",
        "[^a]",
        "[a-c]",
        "[\\.\\-]",
        "\\d\\w\\s\\D\\W\\S.",
        "a*b+c?d{2}e{2,}f{2,5}",
        "a*?b+?c??d{2}?",
        "^foo$",
        "\\bfoo\\B",
        "\\.\\(\\)\\\\\\t",
        "é一",
        "",
        "foo|",
        "()",
    ],
)
def test_parser_accepts_subset(pattern: str) -> None:
    parse(pattern)


@pytest.mark.parametrize(
    "pattern",
    [
        "(?i)foo",
        "(?P<n>x)",
        "\\p{L}",
        "\\x41",
        "\\u0041",
        "(a)\\1",
        "(?=a)",
        "[[:alpha:]]",
        "[a&&b]",
        "[a-]",
        "[-a]",
        "[]a]",
        "[a~b]",
        "a{2,1}",
        "a{1001}",
        "a{",
        "a**",
        "a{2}{3}",
        "^*",
        "\\b+",
        "(foo",
        "foo)",
        "*a",
        "{1}",
        "a]",
        "a}",
        "\\<foo",
        "\\Afoo",
        "a\nb",
        "\\n",
        "\ud800",
        "[z-a]",
    ],
)
def test_parser_refuses_everything_else(pattern: str) -> None:
    with pytest.raises(Unsupported):
        parse(pattern)


def test_class_expansion_and_cap() -> None:
    assert parse("[a-h]") == Cls(frozenset(range(ord("a"), ord("h") + 1)))
    assert len("abcdefgh") == CLASS_MAX
    assert parse("[a-i]") == WIDE
    assert parse("[\\d]") == WIDE


def test_budgets() -> None:
    parse("é" * (PATTERN_MAX_BYTES // 2))  # 4096 bytes, 2049 nodes
    with pytest.raises(BudgetExceeded):
        parse("é" * (PATTERN_MAX_BYTES // 2) + "a")
    with pytest.raises(BudgetExceeded):
        parse("a" * PATTERN_MAX_BYTES)  # within the byte budget, one node over AST_MAX_NODES
    parse("(" * AST_MAX_DEPTH + "a" + ")" * AST_MAX_DEPTH)
    with pytest.raises(BudgetExceeded):
        parse("(" * (AST_MAX_DEPTH + 1) + "a" + ")" * (AST_MAX_DEPTH + 1))
    plan("(((((a{4}){4}){4}){4}){4}){4}")  # 5461 nodes after the rewrite
    with pytest.raises(BudgetExceeded):
        plan("((((((a{4}){4}){4}){4}){4}){4}){4}")  # 21845 > PLAN_MAX_NODES


# --- stage 1: named cases ---------------------------------------------------


def test_alternation() -> None:
    assert plan("(pika|rai)chu") == q.Or((L("pikachu"), L("raichu")))
    assert plan("foo|a") == q.Or((L("a"), L("foo")))
    assert gram_query(plan("foo|a"), TrigramScheme()) is q.ALL
    assert plan("foo|") is q.ALL


def test_classes_and_wide() -> None:
    assert plan("[rbc]at") == q.Or((L("bat"), L("cat"), L("rat")))
    got = plan("duck\\sand\\srun")
    assert {L("duck"), L("and"), L("run")} <= set(q.leaves(got))
    ab_cd = plan("ab.cd")
    assert L("abcd") not in q.leaves(ab_cd)
    assert gram_query(ab_cd, TrigramScheme()) is q.ALL


def test_repetition() -> None:
    assert L("abc") in q.leaves(plan("(ab)+c"))
    assert plan("x*") is q.ALL
    assert plan("x{0,2}") is q.ALL
    assert gram_query(plan("\\d{3}"), TrigramScheme()) is q.ALL
    assert plan("(ab){3}") == L("ababab")


def test_exact_set_is_never_shortened() -> None:
    """The revision-1 counter-example: shortened exact strings rejected aaaaaacZ."""
    query = plan("[ab][ab][ab][ab][ab][ab][cd]Z")
    assert q.holds(query, b"aaaaaacZ")
    assert q.holds(query, b"xxbababadZyy")


def test_fixed_string_goes_through_the_same_pipeline() -> None:
    assert plan("a.b", fixed=True) == L("a.b")
    assert plan("", fixed=True) is q.ALL
    folded = plan("foo", fixed=True, ignore_case=True)
    assert q.holds(folded, b"xFoOx")
    assert not q.holds(folded, b"fo")


def test_set_caps_at_value_and_beyond() -> None:
    eight = "[ab]" * 6  # 64 exact strings: at SET_MAX
    assert literals.SET_MAX == 2**6
    assert isinstance(plan(eight), q.Or)
    assert len(plan(eight).items) == literals.SET_MAX  # type: ignore[union-attr]
    nine = "[ab]" * 7  # 128: unknown, but still sound
    assert q.holds(plan(nine), b"abababa")
    long_exact = "a" * literals.EXACT_MAX_LEN
    assert plan(long_exact) == L(long_exact)
    assert q.holds(plan(long_exact + "b"), ("a" * 64 + "b").encode())


# --- -i rewrite --------------------------------------------------------------


def test_fold_case_rules() -> None:
    fold = literals.fold_case
    assert fold(Lit(ord("k"))) == Cls(frozenset({ord("k"), ord("K"), literals.KELVIN}))
    assert fold(Lit(ord("S"))) == Cls(frozenset({ord("s"), ord("S"), literals.LONG_S}))
    assert fold(Lit(ord("1"))) == Lit(ord("1"))
    assert fold(Lit(0x345)) == WIDE
    assert fold(Lit(ord("é"))) == WIDE
    assert fold(Cls(frozenset({ord("K")}))) == Cls(frozenset({ord("k"), ord("K"), literals.KELVIN}))
    assert fold(Cls(frozenset({ord("a"), ord("é")}))) == WIDE
    assert fold(parse("[a-e]")) == WIDE  # 10 members after closing
    assert fold(Concat((Lit(ord("a")), Lit(ord("b"))))) != WIDE


def test_ignore_case_queries_hold_on_folded_lines() -> None:
    kat = plan("[K]at", ignore_case=True)
    assert q.holds(kat, "Kat".encode())
    sat = plan("sat", fixed=True, ignore_case=True)
    assert q.holds(sat, "ſat".encode())
    iota = plan("fooͅ", ignore_case=True)
    assert q.holds(iota, "fooι".encode())
    assert gram_query(plan("[a-z]", ignore_case=True), TrigramScheme()) is q.ALL
