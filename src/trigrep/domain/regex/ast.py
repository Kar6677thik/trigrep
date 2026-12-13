"""Regex AST for the planner's subset (SPEC 2.3).

Only what the literal analysis needs is kept: scalars, classes as member sets
(or "wide" when the analysis must treat them as unconstrained), zero-width
assertions, concatenation, alternation and counted repetition.
"""

from __future__ import annotations

from dataclasses import dataclass

CLASS_MAX = 8


@dataclass(frozen=True, slots=True)
class Lit:
    """One Unicode scalar."""

    cp: int


@dataclass(frozen=True, slots=True)
class Cls:
    """A set of scalars; ``members is None`` means wide (no constraint)."""

    members: frozenset[int] | None


WIDE = Cls(None)


@dataclass(frozen=True, slots=True)
class Empty:
    r"""The empty string, or a zero-width assertion (``^ $ \\b \\B``)."""


EMPTY = Empty()


@dataclass(frozen=True, slots=True)
class Concat:
    """A sequence of nodes."""

    items: tuple[Node, ...]


@dataclass(frozen=True, slots=True)
class Alt:
    """An alternation of at least two branches."""

    items: tuple[Node, ...]


@dataclass(frozen=True, slots=True)
class Repeat:
    """``node{lo,hi}``; ``hi is None`` means unbounded. Laziness is irrelevant here."""

    node: Node
    lo: int
    hi: int | None


Node = Lit | Cls | Empty | Concat | Alt | Repeat


def node_count(node: Node) -> int:
    """Number of AST nodes."""
    if isinstance(node, Concat | Alt):
        return 1 + sum(node_count(n) for n in node.items)
    if isinstance(node, Repeat):
        return 1 + node_count(node.node)
    return 1


def depth(node: Node) -> int:
    """Nesting depth."""
    if isinstance(node, Concat | Alt):
        return 1 + max((depth(n) for n in node.items), default=0)
    if isinstance(node, Repeat):
        return 1 + depth(node.node)
    return 1
