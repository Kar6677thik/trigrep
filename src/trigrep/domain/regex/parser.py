"""Strict parser for the planner's regex subset (SPEC 2.3).

The rule is: any doubt means no plan. Anything this parser does not recognise
raises :class:`Unsupported`, and the query goes to ripgrep unchanged, so an
invalid pattern still gets ripgrep's own error. Budgets (SPEC 4.5) raise
:class:`BudgetExceeded` before anything large is built.
"""

from __future__ import annotations

from trigrep.domain.regex.ast import (
    CLASS_MAX,
    EMPTY,
    WIDE,
    Alt,
    Cls,
    Concat,
    Lit,
    Node,
    Repeat,
    depth,
    node_count,
)

PATTERN_MAX_BYTES = 4096
AST_MAX_DEPTH = 64
AST_MAX_NODES = 4096
REPEAT_MAX = 1000

_META = frozenset("\\.+*?()|[]{}^$")
# Escaped ASCII punctuation that always means the literal character. Letters,
# digits, '<' and '>' (word-boundary escapes in ripgrep 16) are not in here.
_ESCAPABLE = frozenset("\\.+*?()|[]{}^$-/#&~\"'!%,:;=@`")
_PERL = frozenset("dwsDWS")
_CLASS_PERL = frozenset("dws")
_QUANT = frozenset("*+?{")


class Unsupported(Exception):  # noqa: N818 - a signal, not an error
    """The pattern is outside the subset; scan with ripgrep."""


class BudgetExceeded(Exception):  # noqa: N818 - a signal, not an error
    """A parser or planner budget was exhausted; scan with ripgrep."""


def parse(pattern: str) -> Node:
    """Parse a regex in the subset."""
    try:
        size = len(pattern.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise Unsupported("pattern is not valid UTF-8") from exc
    if size > PATTERN_MAX_BYTES:
        raise BudgetExceeded("pattern too long")
    if "\n" in pattern:
        raise Unsupported("pattern contains LF")
    parser = _Parser(pattern)
    node = parser.alternation(0)
    if parser.pos != len(pattern):
        raise Unsupported(f"unexpected {pattern[parser.pos]!r}")
    _check_budget(node)
    return node


def parse_fixed(pattern: str) -> Node:
    """The AST of a ``-F`` pattern: a plain concatenation of scalars."""
    try:
        size = len(pattern.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise Unsupported("pattern is not valid UTF-8") from exc
    if size > PATTERN_MAX_BYTES:
        raise BudgetExceeded("pattern too long")
    if "\n" in pattern:
        raise Unsupported("pattern contains LF")
    if not pattern:
        return EMPTY
    return Concat(tuple(Lit(ord(c)) for c in pattern))


def _check_budget(node: Node) -> None:
    if node_count(node) > AST_MAX_NODES or depth(node) > AST_MAX_DEPTH:
        raise BudgetExceeded("AST too large")


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0

    def _peek(self) -> str | None:
        return self.text[self.pos] if self.pos < len(self.text) else None

    def _take(self) -> str:
        if self.pos >= len(self.text):
            raise Unsupported("unexpected end of pattern")
        ch = self.text[self.pos]
        self.pos += 1
        return ch

    def alternation(self, level: int) -> Node:
        if level > AST_MAX_DEPTH:
            raise BudgetExceeded("nesting too deep")
        branches = [self.concat(level)]
        while self._peek() == "|":
            self.pos += 1
            branches.append(self.concat(level))
        return branches[0] if len(branches) == 1 else Alt(tuple(branches))

    def concat(self, level: int) -> Node:
        items: list[Node] = []
        while (ch := self._peek()) is not None and ch not in "|)":
            items.append(self.piece(level))
        if not items:
            return EMPTY
        return items[0] if len(items) == 1 else Concat(tuple(items))

    def piece(self, level: int) -> Node:
        atom, repeatable = self.atom(level)
        ch = self._peek()
        if ch is None or ch not in _QUANT:
            return atom
        if not repeatable:
            raise Unsupported("quantifier after an assertion")
        lo, hi = self.quantifier()
        if self._peek() == "?":
            self.pos += 1  # lazy form: same language
        nxt = self._peek()
        if nxt is not None and nxt in _QUANT:
            raise Unsupported("stacked quantifiers")
        return Repeat(atom, lo, hi)

    def quantifier(self) -> tuple[int, int | None]:
        ch = self._take()
        if ch == "*":
            return 0, None
        if ch == "+":
            return 1, None
        if ch == "?":
            return 0, 1
        lo = self._number()
        hi: int | None
        if self._peek() == ",":
            self.pos += 1
            hi = None if self._peek() == "}" else self._number()
        else:
            hi = lo
        if self._take() != "}":
            raise Unsupported("malformed counted repetition")
        if lo > REPEAT_MAX or (hi is not None and (hi > REPEAT_MAX or hi < lo)):
            raise Unsupported("repetition bounds outside the subset")
        return lo, hi

    def _number(self) -> int:
        start = self.pos
        while (ch := self._peek()) is not None and ch in "0123456789":
            self.pos += 1
        digits = self.text[start : self.pos]
        if not digits or len(digits) > 4:
            raise Unsupported("malformed counted repetition")
        return int(digits)

    def atom(self, level: int) -> tuple[Node, bool]:
        """Return the atom and whether a quantifier may follow it."""
        ch = self._take()
        if ch == "(":
            if self._peek() == "?":
                if self.text.startswith("?:", self.pos):
                    self.pos += 2
                else:
                    raise Unsupported("group flags or names")
            inner = self.alternation(level + 1)
            if self._take() != ")":
                raise Unsupported("unbalanced parenthesis")
            return inner, True
        if ch == "[":
            return self.char_class(), True
        if ch == ".":
            return WIDE, True
        if ch in "^$":
            return EMPTY, False
        if ch == "\\":
            return self.escape()
        if ch in _META:  # ) ] { } * + ? | in a position where they are not valid
            raise Unsupported(f"unexpected {ch!r}")
        return Lit(ord(ch)), True

    def escape(self) -> tuple[Node, bool]:
        ch = self._take()
        if ch in "bB":
            return EMPTY, False
        if ch in _PERL:
            return WIDE, True
        if ch == "t":
            return Lit(9), True
        if ch in _ESCAPABLE:
            return Lit(ord(ch)), True
        raise Unsupported(f"escape \\{ch}")

    def char_class(self) -> Cls:
        negated = False
        if self._peek() == "^":
            negated = True
            self.pos += 1
        wide = negated
        ranges: list[tuple[int, int]] = []
        first = True
        while True:
            ch = self._take()
            if ch == "]" and not first:
                break
            first = False
            if ch in "[]&~-":
                raise Unsupported(f"unescaped {ch!r} in a class")
            lo = self._class_scalar(ch)
            if lo is None:
                wide = True
                continue
            if self._peek() == "-" and self.text[self.pos + 1 : self.pos + 2] not in ("", "]"):
                self.pos += 1
                end = self._take()
                if end in "[]&~-":
                    raise Unsupported(f"unescaped {end!r} in a class")
                hi = self._class_scalar(end)
                if hi is None or hi < lo:
                    raise Unsupported("bad class range")
                ranges.append((lo, hi))
            else:
                ranges.append((lo, lo))
        if wide:
            return WIDE
        size = sum(hi - lo + 1 for lo, hi in ranges)
        if size > CLASS_MAX:
            return WIDE
        return Cls(frozenset(cp for lo, hi in ranges for cp in range(lo, hi + 1)))

    def _class_scalar(self, ch: str) -> int | None:
        """A class member scalar, or ``None`` for a Perl class (wide)."""
        if ch != "\\":
            return ord(ch)
        esc = self._take()
        if esc in _CLASS_PERL:
            return None
        if esc == "t":
            return 9
        if esc in _ESCAPABLE:
            return ord(esc)
        raise Unsupported(f"escape \\{esc} in a class")
