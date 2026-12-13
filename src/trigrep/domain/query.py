"""Boolean query algebra over literals and grams (SPEC 4.5).

A query is a formula of ``Lit`` (stage 1) or ``Gram`` (stage 2) leaves joined by
``And`` and ``Or``, plus ``ALL`` (no constraint). The planner cannot express
"nothing": only an actually empty posting list makes a candidate set empty.

The constructors :func:`and_` and :func:`or_` apply the identities as they
build, so every query is kept simplified:

- ``Lit(b"") = ALL``; ``And(x, ALL) = x``; ``And() = ALL``;
- ``Or(x, ALL) = ALL``; an ``Or`` is only built over a non-empty set;
- nested operators of the same kind are flattened and duplicates removed.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class All:
    """No constraint."""


ALL = All()


@dataclass(frozen=True, slots=True)
class Lit:
    """The line contains these bytes."""

    text: bytes


@dataclass(frozen=True, slots=True)
class Gram:
    """The file's posting list for this key."""

    key: int


@dataclass(frozen=True, slots=True)
class And:
    """Every operand holds; at least two operands."""

    items: tuple[Query, ...]


@dataclass(frozen=True, slots=True)
class Or:
    """At least one operand holds; at least two operands."""

    items: tuple[Query, ...]


Query = All | Lit | Gram | And | Or


def lit(text: bytes) -> Query:
    """A literal leaf; the empty literal is ``ALL``."""
    return Lit(text) if text else ALL


def and_(*items: Query) -> Query:
    """Conjunction, simplified. Dropping an operand of an ``And`` is always sound."""
    out: dict[Query, None] = {}
    for item in items:
        if isinstance(item, All):
            continue
        for sub in item.items if isinstance(item, And) else (item,):
            out[sub] = None
    if not out:
        return ALL
    if len(out) == 1:
        return next(iter(out))
    return And(tuple(out))


def or_(items: Iterable[Query]) -> Query:
    """Disjunction, simplified. Any ``ALL`` operand makes the whole ``Or`` ``ALL``."""
    out: dict[Query, None] = {}
    for item in items:
        if isinstance(item, All):
            return ALL
        for sub in item.items if isinstance(item, Or) else (item,):
            out[sub] = None
    if not out:
        msg = "Or needs at least one operand"
        raise ValueError(msg)
    if len(out) == 1:
        return next(iter(out))
    return Or(tuple(out))


def leaves(query: Query) -> list[Query]:
    """Every ``Lit`` or ``Gram`` leaf, in order."""
    if isinstance(query, And | Or):
        return [leaf for item in query.items for leaf in leaves(item)]
    if isinstance(query, All):
        return []
    return [query]


def holds(query: Query, line: bytes) -> bool:
    """Evaluate a literal query against one line (substring semantics). For tests."""
    if isinstance(query, All):
        return True
    if isinstance(query, Lit):
        return query.text in line
    if isinstance(query, And):
        return all(holds(q, line) for q in query.items)
    if isinstance(query, Or):
        return any(holds(q, line) for q in query.items)
    msg = "holds() is defined on literal queries only"
    raise TypeError(msg)
