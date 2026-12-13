from __future__ import annotations

import hashlib

import pytest
from hypothesis import given
from hypothesis import strategies as st

from trigrep.domain.content import BlobCheck
from trigrep.domain.manifest import (
    Exclusion,
    case_collisions,
    implied_directories,
    manifest_digest,
    mode_exclusion,
    path_exclusion,
    sort_paths,
)


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        (b"ok/file.txt", None),
        (b"with space/a b.txt", None),
        (b"-", None),
        (b".hidden", None),
        ("naïve.py".encode(), None),
        (b"caf\xe9.txt", Exclusion.PATH_NOT_UTF8),
        (b"ctrl\x01.txt", Exclusion.PATH_CONTROL_CHAR),
        (b"tab\there", Exclusion.PATH_CONTROL_CHAR),
        (b"del\x7f", Exclusion.PATH_CONTROL_CHAR),
        (b"bad:name", Exclusion.PATH_NOT_PORTABLE),
        (b'q"uote', Exclusion.PATH_NOT_PORTABLE),
        (b"back\\slash", Exclusion.PATH_NOT_PORTABLE),
        (b"trailing.", Exclusion.PATH_NOT_PORTABLE),
        (b"dir /x", Exclusion.PATH_NOT_PORTABLE),
        (b"CON", Exclusion.PATH_NOT_PORTABLE),
        (b"sub/nul.txt", Exclusion.PATH_NOT_PORTABLE),
        (b"com1.c", Exclusion.PATH_NOT_PORTABLE),
        (b"console.c", None),
    ],
)
def test_path_exclusion(path: bytes, reason: Exclusion | None) -> None:
    assert path_exclusion(path) == reason


def test_mode_exclusion() -> None:
    assert mode_exclusion(b"100644") is None
    assert mode_exclusion(b"100755") is None
    assert mode_exclusion(b"120000") is Exclusion.SYMLINK
    assert mode_exclusion(b"160000") is Exclusion.SUBMODULE
    assert mode_exclusion(b"100664") is Exclusion.OTHER_MODE


def test_case_collisions() -> None:
    paths = ["Case.txt", "case.txt", "Dir/a", "dir/b", "A", "a/b", "keep/x", "keep/y", "K"]
    # U+212A folds to "k" but no other spelling of "k" exists at the top level.
    assert case_collisions(paths) == {"Case.txt", "case.txt", "Dir/a", "dir/b", "A", "a/b"}


def test_case_collisions_nested_alias() -> None:
    assert case_collisions(["x/Sub/a", "x/sub/b", "x/other"]) == {"x/Sub/a", "x/sub/b"}
    assert case_collisions(["x/a", "x/b"]) == set()


def test_sort_is_component_wise() -> None:
    paths = ["a.txt", "a/b.txt", "a-b/c.txt", "a/c/d.txt", "-", "B", "a"]
    assert sort_paths(paths) == ["-", "B", "a", "a/b.txt", "a/c/d.txt", "a-b/c.txt", "a.txt"]


@given(st.lists(st.text(alphabet="ab./-", min_size=1, max_size=6), unique=True))
def test_sort_is_a_total_order(paths: list[str]) -> None:
    assert sort_paths(sort_paths(paths)) == sort_paths(paths)


def test_manifest_digest_golden() -> None:
    oid = bytes(range(20))
    expected = hashlib.sha256(b"a.txt\x00" + oid.hex().encode() + b"\n").hexdigest()
    assert manifest_digest([("a.txt", oid)]) == expected


def test_implied_directories() -> None:
    assert implied_directories(["a/b/c", "a/d", "e"]) == {"a", "a/b"}


def test_blob_check_matches_git_hash_and_splits() -> None:
    data = "héllo\nwörld\n".encode()
    expected = hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).digest()
    check = BlobCheck(len(data))
    for i in range(len(data)):  # one byte at a time splits every UTF-8 sequence
        check.update(data[i : i + 1])
    assert check.finish() is None
    assert check.oid == expected


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"a\0b", Exclusion.BINARY),
        (b"caf\xe9", Exclusion.CONTENT_NOT_UTF8),
        (b"\xc3", Exclusion.CONTENT_NOT_UTF8),  # truncated sequence at the end
        (b"", None),
    ],
)
def test_blob_check_verdicts(data: bytes, reason: Exclusion | None) -> None:
    check = BlobCheck(len(data))
    check.update(data)
    assert check.finish() == reason


def test_blob_check_size_mismatch() -> None:
    check = BlobCheck(3)
    check.update(b"ab")
    with pytest.raises(ValueError, match="size mismatch"):
        check.finish()
