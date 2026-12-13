"""Hypothesis strategies: regex patterns from the planner's grammar, with samplers.

Each drawn pattern is a small tree that can render itself as ripgrep syntax and
sample a string from its language (zero-width assertions sample as empty, which
gives a string of the assertion-free superset; the literal analysis treats
assertions as empty, so its implication must still hold for such strings).
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from hypothesis import strategies as st

KELVIN = "K"
LONG_S = "ſ"
YPOGEGRAMMENI = "ͅ"
ALPHABET = ["a", "b", "c", "A", "K", "k", "s", "S", "_", "é", KELVIN, LONG_S, YPOGEGRAMMENI, "一"]
WORDS = ["foo", "order", "alpha", "needle", "kappa", "sigma", "omega", "FOO", "at", "dash"]
_META = set("\\.+*?()|[]{}^$")


def _esc(ch: str) -> str:
    return "\\" + ch if ch in _META else ch


@dataclass(frozen=True)
class P:
    """A drawn pattern node."""

    kind: str
    text: str = ""
    kids: tuple[P, ...] = ()
    lo: int = 0
    hi: int | None = None

    def render(self) -> str:  # noqa: PLR0911, PLR0912
        if self.kind == "lit":
            return "".join(_esc(c) for c in self.text)
        if self.kind == "cls":
            body = "".join("\\" + c if c in "\\]^-[&~" else c for c in self.text)
            return f"[{body}]"
        if self.kind == "ncls":
            return f"[^{self.text}]"
        if self.kind in ("dot", "perl", "anchor"):
            return self.text
        if self.kind == "cat":
            return "".join(k.render() for k in self.kids)
        if self.kind == "alt":
            return "(?:" + "|".join(k.render() for k in self.kids) + ")"
        if self.kind == "grp":
            return "(" + self.kids[0].render() + ")"
        inner = self.kids[0].render()
        kid = self.kids[0]
        if kid.kind in ("cat", "rep") or (kid.kind == "lit" and len(kid.text) != 1):
            inner = f"(?:{inner})"
        if (self.lo, self.hi) == (0, None):
            q = "*"
        elif (self.lo, self.hi) == (1, None):
            q = "+"
        elif (self.lo, self.hi) == (0, 1):
            q = "?"
        elif self.hi is None:
            q = f"{{{self.lo},}}"
        elif self.hi == self.lo:
            q = f"{{{self.lo}}}"
        else:
            q = f"{{{self.lo},{self.hi}}}"
        return inner + q

    def sample(self, rng: random.Random) -> str:  # noqa: PLR0911
        if self.kind == "lit":
            return self.text
        if self.kind == "cls":
            return rng.choice(self.text)
        if self.kind == "ncls":
            options = [c for c in ALPHABET if c not in self.text] or ["z"]
            return rng.choice(options)
        if self.kind == "dot":
            return rng.choice(ALPHABET)
        if self.kind == "perl":
            return {"\\w": "x", "\\d": "7", "\\s": " "}[self.text]
        if self.kind == "anchor":
            return ""
        if self.kind == "cat":
            return "".join(k.sample(rng) for k in self.kids)
        if self.kind == "alt":
            return rng.choice(self.kids).sample(rng)
        if self.kind == "grp":
            return self.kids[0].sample(rng)
        hi = self.hi if self.hi is not None else self.lo + 3
        return "".join(self.kids[0].sample(rng) for _ in range(rng.randint(self.lo, hi)))


def _leaf() -> st.SearchStrategy[P]:
    return st.one_of(
        st.sampled_from(ALPHABET).map(lambda c: P("lit", c)),
        st.sampled_from(WORDS).map(lambda w: P("lit", w)),
        st.lists(st.sampled_from(ALPHABET), min_size=1, max_size=3, unique=True).map(
            lambda cs: P("cls", "".join(cs))
        ),
        st.sampled_from(["a", "ab", "k"]).map(lambda cs: P("ncls", cs)),
        st.just(P("dot", ".")),
        st.sampled_from(["\\w", "\\d", "\\s"]).map(lambda t: P("perl", t)),
        st.sampled_from(["^", "$", "\\b", "\\B"]).map(lambda t: P("anchor", t)),
    )


def _extend(children: st.SearchStrategy[P]) -> st.SearchStrategy[P]:
    reps = st.sampled_from([(0, None), (1, None), (0, 1), (2, 2), (1, 3), (2, None), (0, 2)])
    return st.one_of(
        st.lists(children, min_size=2, max_size=4).map(lambda ks: P("cat", kids=tuple(ks))),
        st.lists(children, min_size=2, max_size=3).map(lambda ks: P("alt", kids=tuple(ks))),
        children.map(lambda k: P("grp", kids=(k,))),
        st.tuples(children.filter(lambda k: k.kind != "anchor"), reps).map(
            lambda t: P("rep", kids=(t[0],), lo=t[1][0], hi=t[1][1])
        ),
    )


patterns: st.SearchStrategy[P] = st.recursive(_leaf(), _extend, max_leaves=8)


def case_variant(text: str, rng: random.Random) -> str:
    """A string ripgrep's ``-i`` treats as equal to ``text`` (ASCII rules only)."""
    out = []
    for ch in text:
        options = [ch]
        if ch.isascii() and ch.isalpha():
            options += [ch.swapcase()]
            if ch in "kK":
                options.append(KELVIN)
            if ch in "sS":
                options.append(LONG_S)
        out.append(rng.choice(options))
    return "".join(out)


JUNK = [
    "(?i)abc",
    "\\p{L}foo",
    "a{2,1}",
    "[[:alpha:]]x",
    "(foo",
    "(a)\\1",
    "foo)",
    "x{1001}",
    "[z-a]",
    "\\<foo",
    "(?P<n>foo)",
    "a**",
    "[]a]",
    "\\x41bc",
    "zzz(\\w{1000}){10}",
    "*foo",
]
