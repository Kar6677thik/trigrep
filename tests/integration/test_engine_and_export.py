"""Engine pin, export reuse, path domain on a real commit, and empty manifests."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from bench.run import require_pinned

from tests.conftest import BuiltIndex, build_index, reference, trigrep_search
from tests.fixtures.corpus_mini import EXPECTED_EXCLUSIONS, MiniRepo, build_repo
from trigrep.adapters.fs_tree import make_writable
from trigrep.adapters.ripgrep import RipgrepPin, check_pin, sha256_file
from trigrep.application.search import Outcome, SearchRequest
from trigrep.bootstrap import build_use_case, search_use_case
from trigrep.domain.errors import EnginePinError, IncompatibleIndexError, SnapshotError
from trigrep.domain.grams.trigram import TrigramScheme
from trigrep.domain.manifest import sort_paths
from trigrep.settings import Settings


def test_pinned_executable_passes(rg_settings: Settings) -> None:
    pin = RipgrepPin.load(rg_settings.rg_lock)
    check_pin(rg_settings.rg_path, pin)
    assert sha256_file(rg_settings.rg_path) == pin.executable_sha256


def test_substituted_executable_with_same_version_is_refused(
    rg_settings: Settings, mini_index: BuiltIndex, tmp_path: Path
) -> None:
    fake = tmp_path / rg_settings.rg_path.name
    shutil.copyfile(rg_settings.rg_path, fake)
    with fake.open("ab") as fh:
        fh.write(b"\0")  # still runs and prints the same version string
    fake.chmod(0o755)
    with pytest.raises(EnginePinError, match="not the pinned ripgrep"):
        search_use_case(
            mini_index.root, "trigram", replace(rg_settings, rg_path=fake), capture=True
        )
    with pytest.raises(EnginePinError, match="not the pinned ripgrep"):
        require_pinned(replace(rg_settings, rg_path=fake), mini_index.root)


def test_export_counts_every_exclusion(mini_index: BuiltIndex) -> None:
    snapshot = json.loads((mini_index.root / "snapshot.json").read_bytes())
    assert snapshot["exclusions"] == EXPECTED_EXCLUSIONS
    assert snapshot["commit"] == mini_index.commit


def test_tree_holds_exactly_the_manifest(mini_index: BuiltIndex) -> None:
    tree = mini_index.root / "tree"
    found = sorted(p.relative_to(tree).as_posix() for p in tree.rglob("*") if p.is_file())
    snapshot = json.loads((mini_index.root / "snapshot.json").read_bytes())
    assert len(found) == snapshot["n_files"]
    assert "-" in found
    assert "with space/a b.txt" in found
    assert not any(name.lower().startswith(("case", "dir/", "q")) for name in found)
    assert sort_paths(found)[0] == "-"


def test_export_is_reused_and_seal_is_deterministic(mini_repo: MiniRepo, tmp_path: Path) -> None:
    first = build_index(mini_repo, tmp_path / "snap")
    shutil.rmtree(tmp_path / "snap" / "trigram")
    use_case, _ = build_use_case(mini_repo.path, tmp_path / "snap", workers=1)
    again = use_case.run(mini_repo.commit, TrigramScheme())
    assert not again.exported
    assert again.record["seal"] == first.record["seal"]
    make_writable(tmp_path / "snap" / "tree")


def test_other_commit_needs_force(mini_repo: MiniRepo, tmp_path: Path) -> None:
    build_index(mini_repo, tmp_path / "snap")
    other = build_repo(tmp_path / "other", {b"x.txt": ("100644", b"x\n")})
    use_case, _ = build_use_case(other.path, tmp_path / "snap", workers=1)
    with pytest.raises(SnapshotError, match="--force"):
        use_case.run(other.commit, TrigramScheme())
    use_case.run(other.commit, TrigramScheme(), force=True)
    assert json.loads((tmp_path / "snap" / "snapshot.json").read_bytes())["n_files"] == 1
    make_writable(tmp_path / "snap" / "tree")


def test_empty_manifest_matches_reference(tmp_path: Path, rg_settings: Settings) -> None:
    repo = build_repo(tmp_path / "repo", {b"bin.dat": ("100644", b"\0\0")})
    built = build_index(repo, tmp_path / "snap")
    for pattern, fixed in [("foo", True), ("a(b", False), ("x", True)]:
        ref = reference(built.root, rg_settings, ["-F"] if fixed else [], pattern)
        got = trigrep_search(built.root, rg_settings, SearchRequest(pattern, fixed=fixed))
        assert (got.result.exit_code, got.result.stdout, got.result.stderr) == ref


def test_search_refuses_mismatched_parameters(
    fresh_index: BuiltIndex, rg_settings: Settings
) -> None:
    meta_path = fresh_index.root / "trigram" / "meta.json"
    meta = json.loads(meta_path.read_bytes())
    meta["backend_params"] = {"len": 4, "key": "be24"}
    meta_path.write_text(json.dumps(meta))
    with pytest.raises(IncompatibleIndexError):
        search_use_case(fresh_index.root, "trigram", rg_settings, capture=True)


def test_two_non_adjacent_candidates_in_different_directories(
    tmp_path: Path, rg_settings: Settings
) -> None:
    files = {f"p{i}/f.txt".encode(): ("100644", b"filler %d\n" % i) for i in range(12)}
    files[b"p1/f.txt"] = ("100644", b"unique_marker here\n")
    files[b"p9/f.txt"] = ("100644", b"and unique_marker there\n")
    built = build_index(build_repo(tmp_path / "repo", files), tmp_path / "snap")
    for ordered in (True, False):
        req = SearchRequest("unique_marker", fixed=True, ordered=ordered)
        got = trigrep_search(built.root, rg_settings, req)
        assert got.outcome is Outcome.PLANNED
        assert got.candidates == 2
        ref = reference(built.root, rg_settings, ["-F"], "unique_marker", ordered=ordered)
        if ordered:
            assert got.result.stdout == ref[1]
        else:
            assert sorted(got.result.stdout.splitlines()) == sorted(ref[1].splitlines())
    make_writable(tmp_path / "snap" / "tree")


def test_single_candidate(mini_index: BuiltIndex, rg_settings: Settings) -> None:
    got = trigrep_search(mini_index.root, rg_settings, SearchRequest("needle_deep", fixed=True))
    assert got.candidates == 1
    assert got.result.stdout == reference(mini_index.root, rg_settings, ["-F"], "needle_deep")[1]
