"""Planning in two stages (SPEC 4.5).

Stage 1 is shared by every backend: pattern to literal query. Stage 2 maps each
literal to the grams the backend's scheme requires of any line containing it.
Parsing problems raise :class:`Unsupported`, exhausted budgets raise
:class:`BudgetExceeded`; both send the query to a ripgrep scan.
"""

from __future__ import annotations

from trigrep.domain import query as q
from trigrep.domain.grams.base import GramScheme
from trigrep.domain.regex.literals import fold_case, literal_query
from trigrep.domain.regex.parser import BudgetExceeded, Unsupported, parse, parse_fixed

__all__ = ["BudgetExceeded", "Unsupported", "gram_query", "plan_literals"]


def plan_literals(pattern: str, *, fixed: bool, ignore_case: bool) -> q.Query:
    """Stage 1: the literal query any matching line satisfies."""
    node = parse_fixed(pattern) if fixed else parse(pattern)
    if ignore_case:
        node = fold_case(node)
    return literal_query(node)


def gram_query(query: q.Query, scheme: GramScheme) -> q.Query:
    """Stage 2: replace each literal by the conjunction of its required grams."""
    if isinstance(query, q.Lit):
        grams = scheme.query_grams(query.text)
        if grams is None:
            return q.ALL
        return q.and_(*(q.Gram(scheme.key(g)) for g in grams))
    if isinstance(query, q.And):
        return q.and_(*(gram_query(item, scheme) for item in query.items))
    if isinstance(query, q.Or):
        return q.or_(gram_query(item, scheme) for item in query.items)
    return query
