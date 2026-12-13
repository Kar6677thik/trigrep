"""Shared fixtures: corpus-mini, a built trigram index, and the pinned ripgrep."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, settings

from tests.fixtures.corpus_mini import MiniRepo, build_repo
from trigrep.adapters.fs_tree import make_writable
from trigrep.application.search import SearchOutcome, SearchRequest
from trigrep.bootstrap import build_use_case, checked_engine, search_use_case
from trigrep.domain.grams.trigram import TrigramScheme
from trigrep.settings import Settings

# Differential examples spawn ripgrep, whose run time is not a correctness signal.
_COMMON = {"deadline": None, "suppress_health_check": [HealthCheck.too_slow]}
settings.register_profile("ci", max_examples=300, derandomize=True, **_COMMON)  # type: ignore[arg-type]
settings.register_profile("thorough", max_examples=5000, **_COMMON)  # type: ignore[arg-type]
settings.register_profile("dev", max_examples=100, **_COMMON)  # type: ignore[arg-type]
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))


@dataclass(frozen=True)
class BuiltIndex:
    """A snapshot directory with a trigram index and its seal record."""

    root: Path
    record: dict[str, Any]
    commit: str


@pytest.fixture(scope="session")
def rg_settings() -> Settings:
    """Settings pointing at the pinned ripgrep installed by ``make setup``."""
    s = Settings.from_env()
    if not s.rg_path.is_file():
        pytest.fail(f"pinned ripgrep missing at {s.rg_path}; run `make setup`")
    return s


@pytest.fixture(scope="session")
def mini_repo(tmp_path_factory: pytest.TempPathFactory) -> MiniRepo:
    """corpus-mini as a git repository."""
    return build_repo(tmp_path_factory.mktemp("mini") / "repo")


def build_index(repo: MiniRepo, out: Path, workers: int = 1) -> BuiltIndex:
    """Export and index ``repo`` into ``out``."""
    use_case, _store = build_use_case(repo.path, out, workers)
    result = use_case.run(repo.commit, TrigramScheme())
    return BuiltIndex(out, result.record, repo.commit)


@pytest.fixture(scope="session")
def mini_index(
    mini_repo: MiniRepo, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[BuiltIndex]:
    """A trigram index of corpus-mini, shared read-only by tests."""
    out = tmp_path_factory.mktemp("mini-index") / "snap"
    built = build_index(mini_repo, out)
    yield built
    make_writable(out / "tree")
    shutil.rmtree(out, ignore_errors=True)


@pytest.fixture
def fresh_index(mini_repo: MiniRepo, tmp_path: Path) -> Iterator[BuiltIndex]:
    """A private index a test may damage."""
    built = build_index(mini_repo, tmp_path / "snap")
    yield built
    make_writable(tmp_path / "snap" / "tree")


def trigrep_search(index: Path, settings_: Settings, request: SearchRequest) -> SearchOutcome:
    """Run the search use case with captured output."""
    search, reader = search_use_case(index, "trigram", settings_, capture=True)
    try:
        return search.run(request)
    finally:
        reader.close()


def reference(
    index: Path, settings_: Settings, flags: list[str], pattern: str, *, ordered: bool = True
) -> tuple[int, bytes, bytes]:
    """The reference command of SPEC 5.2."""
    engine = checked_engine(settings_, index / "tree", capture=True)
    res = engine.scan_all(flags, pattern, ordered=ordered)
    return res.exit_code, res.stdout, res.stderr
