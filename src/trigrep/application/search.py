"""Use case: answer one query from the index and let ripgrep verify (SPEC 2.4).

Every path ends in a real ripgrep run, so output and errors are ripgrep's own:
candidates are verified, an empty candidate set is validated over empty input,
and anything the planner cannot handle is a full scan.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from trigrep.application.ports import (
    EngineResult,
    IndexReader,
    PostingRef,
    SearchEngine,
    TreeStore,
)
from trigrep.domain import postings
from trigrep.domain.errors import IncompatibleIndexError, StaleIndexError
from trigrep.domain.grams.base import GramScheme

SCAN_FRACTION = 0.5
DENSE_SKIP_FRACTION = 0.5
POSTING_BUDGET_BYTES = 8 << 20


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


@dataclass(frozen=True, slots=True)
class _Plan:
    outcome: Outcome
    candidates: list[int] | None = None
    lookups: int = 0


class Search:
    """Plan with the index, then run exactly one ripgrep child."""

    def __init__(
        self,
        reader: IndexReader,
        engine: SearchEngine,
        scheme: GramScheme,
        tree: TreeStore,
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

    def plan(self, req: SearchRequest) -> _Plan:
        """Decide the outcome and, when planned, the candidate documents."""
        if req.force_scan:
            return _Plan(Outcome.SCAN_FORCED)
        if req.scan_flags:
            return _Plan(Outcome.SCAN_FLAG)
        if "\n" in req.pattern or not req.fixed or req.ignore_case:
            return _Plan(Outcome.SCAN_UNSUPPORTED)
        grams = self._scheme.query_grams(req.pattern.encode("utf-8"))
        if grams is None:
            return _Plan(Outcome.SCAN_PLAN_ALL)
        return self._evaluate_and(sorted({self._scheme.key(g) for g in grams}))

    def _evaluate_and(self, keys: list[int]) -> _Plan:
        n_files = self._reader.n_files
        refs: list[PostingRef] = []
        for key in keys:
            ref = self._reader.lookup(key)
            if ref is None:
                return _Plan(Outcome.NO_CANDIDATES, [], lookups=len(refs) + 1)
            refs.append(ref)
        lookups = len(refs)
        sparse = [r for r in refs if r.n_docs <= DENSE_SKIP_FRACTION * n_files]
        if not sparse:
            return _Plan(Outcome.SCAN_THRESHOLD, lookups=lookups)
        sparse.sort(key=lambda r: r.n_docs)
        if sum(r.n_bytes for r in sparse) > POSTING_BUDGET_BYTES:
            return _Plan(Outcome.SCAN_BUDGET, lookups=lookups)
        result: list[int] | None = None
        for ref in sparse:
            docs = self._reader.read(ref)
            result = docs if result is None else postings.intersect(result, docs)
            if not result:
                return _Plan(Outcome.NO_CANDIDATES, [], lookups)
        assert result is not None  # noqa: S101 - sparse is non-empty
        if len(result) > SCAN_FRACTION * n_files:
            return _Plan(Outcome.SCAN_THRESHOLD, result, lookups)
        return _Plan(Outcome.PLANNED, result, lookups)

    def run(self, req: SearchRequest) -> SearchOutcome:
        """Answer the query with one ripgrep run."""
        plan = self.plan(req)
        flags = req.engine_flags()
        n_candidates = None if plan.candidates is None else len(plan.candidates)
        if plan.outcome is Outcome.NO_CANDIDATES:
            validation = self._engine.validate(flags, req.pattern)
            result = validation if validation.exit_code == 2 else EngineResult(exit_code=1)
            return SearchOutcome(result, plan.outcome, 0, plan.lookups)
        if plan.outcome is Outcome.PLANNED:
            assert plan.candidates is not None  # noqa: S101
            paths = []
            for doc_id in plan.candidates:
                entry = self._reader.file(doc_id)
                try:
                    stat = self._tree.stat(entry.path)
                except OSError as exc:
                    raise StaleIndexError(f"stale index: {entry.path} is missing") from exc
                if (stat.size, stat.mtime_ns) != (entry.size, entry.mtime_ns):
                    raise StaleIndexError(f"stale index: {entry.path} changed since build")
                paths.append(entry.path)
            result = self._engine.scan_files(flags, req.pattern, paths, ordered=req.ordered)
            return SearchOutcome(result, plan.outcome, n_candidates, plan.lookups)
        result = self._engine.scan_all(flags, req.pattern, ordered=req.ordered)
        return SearchOutcome(result, plan.outcome, n_candidates, plan.lookups)
