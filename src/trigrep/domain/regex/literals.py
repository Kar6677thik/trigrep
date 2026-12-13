"""Stage 1 of planning: regex AST to a literal query (SPEC 4.5, after Cox 2012).

For each node we compute ``exact`` (every complete string the node can match, or
unknown), ``prefix`` and ``suffix`` (sets such that every match starts / ends
with a member; ``b""`` means no information) and ``query`` (a formula any line
containing a match satisfies).

The rule revision 1 of the spec got wrong: an exact set is never shortened.
When it would exceed a cap the node becomes unknown, and only the prefix and
suffix sets, which may be shortened soundly, carry the information on.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from trigrep.domain import query as q
from trigrep.domain.regex.ast import (
    CLASS_MAX,
    WIDE,
    Alt,
    Cls,
    Concat,
    Empty,
    Lit,
    Node,
    Repeat,
)
from trigrep.domain.regex.parser import BudgetExceeded

SET_MAX = 64
EXACT_MAX_LEN = 64
AFFIX_MAX_LEN = 32
REPEAT_EXPAND_MAX = 4
PLAN_MAX_NODES = 8192
QUERY_MAX_LITERALS = 1024
QUERY_MAX_LITERAL_BYTES = 65_536

KELVIN = 0x212A
LONG_S = 0x17F
_ASCII = 0x80

Strings = frozenset[bytes]
_NOTHING: Strings = frozenset({b""})


@dataclass(frozen=True, slots=True)
class Info:
    """The analysis of one node."""

    exact: Strings | None
    prefix: Strings
    suffix: Strings
    query: q.Query


_UNKNOWN = Info(None, _NOTHING, _NOTHING, q.ALL)


def _enc(cp: int) -> bytes:
    return chr(cp).encode("utf-8")


def _exact(strings: Iterable[bytes]) -> Info:
    s = frozenset(strings)
    return Info(s, s, s, q.ALL)  # prefix/suffix/query are derived from exact on use


def _shrink(strings: Strings, *, suffix: bool) -> Strings:
    """Cut every string to its first (last) k bytes for the largest k that fits."""
    for k in range(AFFIX_MAX_LEN, -1, -1):
        if k == 0:
            return _NOTHING
        cut = frozenset(s[-k:] if suffix else s[:k] for s in strings)
        if len(cut) <= SET_MAX:
            return cut
    return _NOTHING  # pragma: no cover - the loop always returns


def _p(info: Info) -> Strings:
    return _shrink(info.exact, suffix=False) if info.exact is not None else info.prefix


def _s(info: Info) -> Strings:
    return _shrink(info.exact, suffix=True) if info.exact is not None else info.suffix


def _q(info: Info) -> q.Query:
    if info.exact is not None:
        return q.or_(q.lit(s) for s in sorted(info.exact))
    return info.query


def _fits(strings: Strings) -> bool:
    return len(strings) <= SET_MAX and all(len(s) <= EXACT_MAX_LEN for s in strings)


def _alt(a: Info, b: Info) -> Info:
    if a.exact is not None and b.exact is not None:
        union = a.exact | b.exact
        if len(union) <= SET_MAX:
            return _exact(union)
    return Info(
        None,
        _shrink(_p(a) | _p(b), suffix=False),
        _shrink(_s(a) | _s(b), suffix=True),
        q.or_((_q(a), _q(b))),
    )


def _boundary(left: Strings, right: Strings) -> q.Query:
    """A suffix of the left match followed by a prefix of the right match."""
    for k in range(AFFIX_MAX_LEN, 0, -1):
        sa = frozenset(s[-k:] for s in left)
        pb = frozenset(p[:k] for p in right)
        if len(sa) * len(pb) <= SET_MAX:
            return q.or_(q.lit(s + p) for s in sorted(sa) for p in sorted(pb))
    return q.ALL


def _concat(a: Info, b: Info) -> Info:
    if a.exact is not None and b.exact is not None:
        longest = max(map(len, a.exact)) + max(map(len, b.exact))
        if len(a.exact) * len(b.exact) <= SET_MAX and longest <= EXACT_MAX_LEN:
            return _exact(x + y for x in a.exact for y in b.exact)
    pa, sb = _p(a), _s(b)
    if a.exact is not None:
        pb = _p(b)
        prefix = (
            frozenset(x + y for x in a.exact for y in pb)
            if len(a.exact) * len(pb) <= SET_MAX
            else a.exact
        )
        pa = _shrink(prefix, suffix=False)
    if b.exact is not None:
        sa = _s(a)
        suffix = (
            frozenset(x + y for x in sa for y in b.exact)
            if len(sa) * len(b.exact) <= SET_MAX
            else b.exact
        )
        sb = _shrink(suffix, suffix=True)
    return Info(None, pa, sb, q.and_(_q(a), _q(b), _boundary(_s(a), _p(b))))


def _repeat(node: Repeat) -> Info:
    inner = analyse_node(node.node)
    if node.lo == 0:
        if node.hi == 1 and inner.exact is not None and _fits(inner.exact | _NOTHING):
            return _exact(inner.exact | _NOTHING)
        return _UNKNOWN
    k = min(node.lo, REPEAT_EXPAND_MAX)
    copies = inner
    for _ in range(k - 1):
        copies = _concat(copies, inner)
    if node.hi == node.lo and node.lo <= REPEAT_EXPAND_MAX:
        return copies
    # e{n,m} with n >= 1 is treated as e^k e*: every match starts and ends with
    # k consecutive matches of e and contains them, so these are sound.
    return Info(None, _p(copies), _s(copies), _q(copies))


def analyse_node(node: Node) -> Info:  # noqa: PLR0911
    """The exact/prefix/suffix/query analysis of one node."""
    if isinstance(node, Lit):
        return _exact([_enc(node.cp)])
    if isinstance(node, Empty):
        return _exact([b""])
    if isinstance(node, Cls):
        if node.members is None:
            return _UNKNOWN
        return _exact(_enc(cp) for cp in node.members)
    if isinstance(node, Alt):
        info = analyse_node(node.items[0])
        for item in node.items[1:]:
            info = _alt(info, analyse_node(item))
        return info
    if isinstance(node, Concat):
        info = analyse_node(node.items[0])
        for item in node.items[1:]:
            info = _concat(info, analyse_node(item))
        return info
    return _repeat(node)


def expanded_size(node: Node) -> int:
    """AST size after the repetition rewrite, computed without expanding."""
    if isinstance(node, Concat | Alt):
        return 1 + sum(expanded_size(n) for n in node.items)
    if isinstance(node, Repeat):
        return 1 + min(node.lo, REPEAT_EXPAND_MAX) * expanded_size(node.node)
    return 1


def fold_case(node: Node) -> Node:  # noqa: PLR0911
    """The ``-i`` rewrite (SPEC 4.5): ASCII letters widen to their case variants.

    Every non-ASCII scalar becomes wide, so no Unicode folding rule can drop a
    match. K and S also gain U+212A and U+017F, the only non-ASCII scalars whose
    simple case folding is an ASCII letter.
    """
    if isinstance(node, Lit):
        if node.cp >= _ASCII:
            return WIDE
        variants = _variants(node.cp)
        return node if len(variants) == 1 else Cls(variants)
    if isinstance(node, Cls):
        if node.members is None or any(cp >= _ASCII for cp in node.members):
            return WIDE
        closed = frozenset(v for cp in node.members for v in _variants(cp))
        return WIDE if len(closed) > CLASS_MAX else Cls(closed)
    if isinstance(node, Concat):
        return Concat(tuple(fold_case(n) for n in node.items))
    if isinstance(node, Alt):
        return Alt(tuple(fold_case(n) for n in node.items))
    if isinstance(node, Repeat):
        return Repeat(fold_case(node.node), node.lo, node.hi)
    return node


def _variants(cp: int) -> frozenset[int]:
    ch = chr(cp)
    if not ("a" <= ch <= "z" or "A" <= ch <= "Z"):
        return frozenset({cp})
    out = {ord(ch.lower()), ord(ch.upper())}
    if ch in "kK":
        out.add(KELVIN)
    if ch in "sS":
        out.add(LONG_S)
    return frozenset(out)


def literal_query(node: Node) -> q.Query:
    """The root rule: what any line containing a match must contain."""
    if expanded_size(node) > PLAN_MAX_NODES:
        raise BudgetExceeded("plan too large after repetition rewrite")
    info = analyse_node(node)
    if info.exact is not None:
        result = _q(info)
    else:
        result = q.and_(
            info.query,
            q.or_(q.lit(p) for p in sorted(info.prefix)),
            q.or_(q.lit(s) for s in sorted(info.suffix)),
        )
    lits = [leaf for leaf in q.leaves(result) if isinstance(leaf, q.Lit)]
    if len(lits) > QUERY_MAX_LITERALS or sum(len(x.text) for x in lits) > QUERY_MAX_LITERAL_BYTES:
        raise BudgetExceeded("too many literals")
    return result
