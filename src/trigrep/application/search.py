"""Use case: answer one query from the index and let ripgrep verify (SPEC 2.4).

Every path ends in a real ripgrep run, so output and errors are ripgrep's own:
candidates are verified, an empty candidate set is validated over empty input,
and anything the planner cannot handle is a full scan.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from trigrep.application.ports import (
    EngineResult,
    IndexReader,
    PostingRef,
    SearchEngine,
    TreeStore,
)
from trigrep.domain import postings
from trigrep.domain import query as q
from trigrep.domain.errors import IncompatibleIndexError, StaleIndexError
from trigrep.domain.grams.base import GramScheme
from trigrep.domain.planner import BudgetExceeded, Unsupported, gram_query, plan_literals

SCAN_FRACTION = 0.5
DENSE_SKIP_FRACTION = 0.5
POSTING_BUDGET_BYTES = 8 << 20
DECODED_ID_BYTES = 4  # a decoded document id is counted as a u32


class Outcome(StrEnum):
    """How a query was answered; every fallback reason is counted separately."""

    PLANNED = "planned"
    NO_CANDIDATES = "no_candidates"
    SCAN_UNSUPPORTED = "scan_unsupported"
    SCAN_PLAN_ALL = "scan_plan_all"
    SCAN_FLAG = "scan_flag"
    SCAN_THRESHOLD = "scan_threshold"
    SCAN_BUDGET = "scan_budget"
    SCAN_FORCED = "scan_forced"


@dataclass(frozen=True, slots=True)
class SearchRequest:
    """One ``trigrep search`` invocation after argument parsing."""

    pattern: str
    fixed: bool = False
    ignore_case: bool = False
    scan_flags: tuple[str, ...] = ()
    ordered: bool = True
    force_scan: bool = False

    def engine_flags(self) -> list[str]:
        """Flags passed through to ripgrep, identical on every run of this query."""
        flags = ["-F"] if self.fixed else []
        if self.ignore_case:
            flags.append("-i")
        flags.extend(self.scan_flags)
        return flags


@dataclass(frozen=True, slots=True)
class SearchOutcome:
    """The engine's result plus what the index did before it ran."""

    result: EngineResult
    outcome: Outcome
    candidates: int | None
    lookups: int
    stats: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class _Plan:
    outcome: Outcome
    candidates: list[int] | None = None
    lookups: int = 0
    decoded_bytes: int = 0
    detail: str = ""


class _BudgetHit(Exception):  # noqa: N818 - internal signal
    pass


class _Evaluator:
    """Evaluate a gram query; ``None`` stands for ``ALL`` (no constraint)."""

    def __init__(self, reader: IndexReader) -> None:
        self._reader = reader
        self._dense = DENSE_SKIP_FRACTION * reader.n_files
        self._refs: dict[int, PostingRef | None] = {}
        self._lists: dict[int, list[int]] = {}
        self.decoded_bytes = 0

    @property
    def lookups(self) -> int:
        return len(self._refs)

    def _ref(self, key: int) -> PostingRef | None:
        if key not in self._refs:
            self._refs[key] = self._reader.lookup(key)
        return self._refs[key]

    def _list(self, ref: PostingRef) -> list[int]:
        cached = self._lists.get(ref.key)
        if cached is not None:
            return cached
        self.decoded_bytes += DECODED_ID_BYTES * ref.n_docs
        if self.decoded_bytes > POSTING_BUDGET_BYTES:
            raise _BudgetHit
        docs = self._reader.read(ref)
        self._lists[ref.key] = docs
        return docs

    def run(self, node: q.Query) -> list[int] | None:
        if isinstance(node, q.All):
            return None
        if isinstance(node, q.Gram):
            return self._and([node], [])
        if isinstance(node, q.And):
            grams = [n for n in node.items if isinstance(n, q.Gram)]
            rest: list[q.Query] = [n for n in node.items if not isinstance(n, q.Gram)]
            return self._and(grams, rest)
        if isinstance(node, q.Or):
            parts: list[list[int]] = []
            for item in node.items:
                docs = self.run(item)
                if docs is None:
                    return None  # Or(x, ALL) = ALL
                parts.append(docs)
            return postings.union(parts)
        msg = f"not a gram query: {node!r}"
        raise TypeError(msg)

    def _and(self, grams: list[q.Gram], rest: list[q.Query]) -> list[int] | None:
        refs: list[PostingRef] = []
        for gram in grams:
            ref = self._ref(gram.key)
            if ref is None:
                return []  # a key absent from the table: no line has this gram
            if ref.n_docs <= self._dense:
                refs.append(ref)
        refs.sort(key=lambda r: r.n_docs)
        result: list[int] | None = None
        for ref in refs:
            docs = self._list(ref)
            result = docs if result is None else postings.intersect(result, docs)
            if not result:
                return []
        for node in rest:
            sub = self.run(node)
            if sub is None:
                continue  # And(x, ALL) = x
            result = sub if result is None else postings.intersect(result, sub)
            if not result:
                return []
        return result


class Search:
    """Plan with the index, then run exactly one ripgrep child."""

    def __init__(
        self,
        reader: IndexReader,
        engine: SearchEngine,
        scheme: GramScheme,
        tree: TreeStore,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        stored = reader.meta.get("backend_params")
        if reader.meta.get("backend") != scheme.name or stored != dict(scheme.params):
            raise IncompatibleIndexError(
                f"index was built as {reader.meta.get('backend')} {stored}, "
                f"query scheme is {scheme.name} {dict(scheme.params)}; refusing"
            )
        self._reader = reader
        self._engine = engine
        self._scheme = scheme
        self._tree = tree
        self._clock = clock
        self._timings: dict[str, float] = {}

    def plan(self, req: SearchRequest) -> _Plan:  # noqa: PLR0911
        """Decide the outcome and, when planned, the candidate documents."""
        self._timings = {}
        if req.force_scan:
            return _Plan(Outcome.SCAN_FORCED)
        if req.scan_flags:
            return _Plan(Outcome.SCAN_FLAG)
        t0 = self._clock()
        try:
            literals = plan_literals(req.pattern, fixed=req.fixed, ignore_case=req.ignore_case)
            grams = gram_query(literals, self._scheme)
        except Unsupported as exc:
            return _Plan(Outcome.SCAN_UNSUPPORTED, detail=str(exc))
        except BudgetExceeded as exc:
            return _Plan(Outcome.SCAN_BUDGET, detail=str(exc))
        finally:
            self._timings["plan_s"] = self._clock() - t0
        if isinstance(grams, q.All):
            return _Plan(Outcome.SCAN_PLAN_ALL)
        t0 = self._clock()
        evaluator = _Evaluator(self._reader)
        try:
            docs = evaluator.run(grams)
        except _BudgetHit:
            return _Plan(
                Outcome.SCAN_BUDGET,
                lookups=evaluator.lookups,
                decoded_bytes=evaluator.decoded_bytes,
                detail="posting budget",
            )
        finally:
            self._timings["lookup_s"] = self._clock() - t0
        plan = _Plan(
            Outcome.PLANNED, docs, lookups=evaluator.lookups, decoded_bytes=evaluator.decoded_bytes
        )
        if docs is None:
            plan.outcome = Outcome.SCAN_THRESHOLD
            plan.detail = "every gram skipped as dense"
        elif not docs:
            plan.outcome = Outcome.NO_CANDIDATES
        elif len(docs) > SCAN_FRACTION * self._reader.n_files:
            plan.outcome = Outcome.SCAN_THRESHOLD
            plan.detail = "candidate set above SCAN_FRACTION"
        return plan

    def run(self, req: SearchRequest) -> SearchOutcome:
        """Answer the query with one ripgrep run."""
        plan = self.plan(req)
        flags = req.engine_flags()
        n_candidates = None if plan.candidates is None else len(plan.candidates)
        stats: dict[str, Any] = {
            "outcome": plan.outcome.value,
            "detail": plan.detail,
            "lookups": plan.lookups,
            "decoded_posting_bytes": plan.decoded_bytes,
            "candidates_before_fallback": n_candidates,
            "n_files": self._reader.n_files,
        }
        if plan.outcome is Outcome.NO_CANDIDATES:
            t0 = self._clock()
            validation = self._engine.validate(flags, req.pattern)
            self._timings["child_s"] = self._clock() - t0
            result = validation if validation.exit_code == 2 else EngineResult(exit_code=1)
            stats.update(child="validate", files_to_child=0, bytes_to_child=0)
            return self._finish(result, plan, 0, stats)
        if plan.outcome is Outcome.PLANNED:
            assert plan.candidates is not None  # noqa: S101
            t0 = self._clock()
            paths = []
            size = 0
            for doc_id in plan.candidates:
                entry = self._reader.file(doc_id)
                try:
                    stat = self._tree.stat(entry.path)
                except OSError as exc:
                    raise StaleIndexError(f"stale index: {entry.path} is missing") from exc
                if (stat.size, stat.mtime_ns) != (entry.size, entry.mtime_ns):
                    raise StaleIndexError(f"stale index: {entry.path} changed since build")
                paths.append(entry.path)
                size += entry.size
            self._timings["check_s"] = self._clock() - t0
            t0 = self._clock()
            result = self._engine.scan_files(flags, req.pattern, paths, ordered=req.ordered)
            self._timings["child_s"] = self._clock() - t0
            stats.update(child="verify", files_to_child=len(paths), bytes_to_child=size)
            return self._finish(result, plan, n_candidates, stats)
        t0 = self._clock()
        result = self._engine.scan_all(flags, req.pattern, ordered=req.ordered)
        self._timings["child_s"] = self._clock() - t0
        stats.update(child="scan", files_to_child=self._reader.n_files, bytes_to_child=None)
        return self._finish(result, plan, n_candidates, stats)

    def _finish(
        self, result: EngineResult, plan: _Plan, candidates: int | None, stats: dict[str, Any]
    ) -> SearchOutcome:
        stats["exit_code"] = result.exit_code
        stats["phases"] = dict(self._timings)
        return SearchOutcome(result, plan.outcome, candidates, plan.lookups, stats)
