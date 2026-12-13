"""End-to-end checkpoint: export -> trigram index -> ``search -F`` equals the reference."""

from __future__ import annotations

import hashlib

import pytest

from tests.conftest import BuiltIndex, reference, trigrep_search
from trigrep.application.search import Outcome, SearchRequest
from trigrep.settings import Settings

LITERALS = [
    "foo",
    "order foo",
    "needle_in_long_line",
    "needle_deep",
    "dash foo",
    "space foo",
    "hidden foo",
    "ignored foo",
    "résumé",
    "naïve_func",
    "FOO",
    "alpha foo",
    "last line foo",
    "kappa lambda",
    "does-not-occur-anywhere",
    "fo",  # shorter than a gram: scan
    "Kat",
    "ſat",
    "fooι",
    "case foo",  # only in excluded files
    "echo foo",
]


def _sorted_digest(data: bytes) -> str:
    return hashlib.sha256(b"\n".join(sorted(data.split(b"\n")))).hexdigest()


@pytest.mark.parametrize("literal", LITERALS)
def test_ordered_output_is_byte_identical(
    mini_index: BuiltIndex, rg_settings: Settings, literal: str
) -> None:
    ref_code, ref_out, ref_err = reference(mini_index.root, rg_settings, ["-F"], literal)
    got = trigrep_search(mini_index.root, rg_settings, SearchRequest(literal, fixed=True))
    assert got.result.exit_code == ref_code
    assert got.result.stdout == ref_out
    if ref_code == 2:
        assert got.result.stderr == ref_err


@pytest.mark.parametrize("literal", LITERALS)
def test_unordered_output_has_same_records(
    mini_index: BuiltIndex, rg_settings: Settings, literal: str
) -> None:
    ref_code, ref_out, _ = reference(mini_index.root, rg_settings, ["-F"], literal, ordered=False)
    got = trigrep_search(
        mini_index.root, rg_settings, SearchRequest(literal, fixed=True, ordered=False)
    )
    assert got.result.exit_code == ref_code
    assert _sorted_digest(got.result.stdout) == _sorted_digest(ref_out)


@pytest.mark.parametrize(
    "literal", ["needle_in_long_line", "needle_deep", "dash foo", "order foo", "résumé"]
)
def test_selective_literals_are_planned_with_few_candidates(
    mini_index: BuiltIndex, rg_settings: Settings, literal: str
) -> None:
    got = trigrep_search(mini_index.root, rg_settings, SearchRequest(literal, fixed=True))
    assert got.outcome is Outcome.PLANNED
    assert got.candidates is not None
    assert 0 < got.candidates < 10


def test_absent_literal_is_validated_not_scanned(
    mini_index: BuiltIndex, rg_settings: Settings
) -> None:
    got = trigrep_search(mini_index.root, rg_settings, SearchRequest("zzqqxx-absent", fixed=True))
    assert got.outcome is Outcome.NO_CANDIDATES
    assert got.result.exit_code == 1
    assert got.result.stdout == b""


@pytest.mark.parametrize(
    ("pattern", "flags"),
    [
        ("a(b", []),  # invalid regex: ripgrep's own error, exit 2
        ("foo|bar", []),  # regex: scanned until the planner lands
        ("foo", ["-c"]),
        ("foo", ["-l"]),
        ("foo", ["-w"]),
    ],
)
def test_unplanned_queries_match_reference(
    mini_index: BuiltIndex, rg_settings: Settings, pattern: str, flags: list[str]
) -> None:
    ref_code, ref_out, ref_err = reference(mini_index.root, rg_settings, flags, pattern)
    got = trigrep_search(
        mini_index.root, rg_settings, SearchRequest(pattern, scan_flags=tuple(flags))
    )
    assert got.outcome is not Outcome.PLANNED
    assert (got.result.exit_code, got.result.stdout) == (ref_code, ref_out)
    assert got.result.stderr == ref_err


def test_force_scan_matches_reference(mini_index: BuiltIndex, rg_settings: Settings) -> None:
    ref = reference(mini_index.root, rg_settings, ["-F"], "foo")
    got = trigrep_search(
        mini_index.root, rg_settings, SearchRequest("foo", fixed=True, force_scan=True)
    )
    assert got.outcome is Outcome.SCAN_FORCED
    assert (got.result.exit_code, got.result.stdout) == ref[:2]
