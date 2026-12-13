"""SPEC 4.7: trusted verification, bare (diagnostic) verification and search-time checks."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import BuiltIndex, build_index, trigrep_search
from tests.fixtures.corpus_mini import MiniRepo, build_repo, mini_files
from trigrep.adapters.fs_tree import make_writable
from trigrep.adapters.mmap_index_reader import MmapIndexReader
from trigrep.adapters.snapshot_dir import SnapshotDir
from trigrep.application.search import SearchRequest
from trigrep.application.verify_index import VerifyIndex
from trigrep.domain import postings
from trigrep.domain.errors import CorruptIndexError, StaleIndexError, TrigrepError, TrustError
from trigrep.domain.index_format import unpack_lookup
from trigrep.domain.seal import canonical_json, sha256_hex
from trigrep.settings import Settings


def _verify(root: Path, record: dict[str, object] | None) -> None:
    store = SnapshotDir(root)
    VerifyIndex(store, lambda b: MmapIndexReader(store, b)).verify_backend("trigram", record)


def _writable(root: Path) -> None:
    make_writable(root / "tree")


def _tree(root: Path, rel: str) -> Path:
    return root / "tree" / Path(*rel.split("/"))


def test_untouched_index_passes_both(fresh_index: BuiltIndex) -> None:
    _verify(fresh_index.root, fresh_index.record)
    _verify(fresh_index.root, None)


def test_edited_file(fresh_index: BuiltIndex, rg_settings: Settings) -> None:
    _writable(fresh_index.root)
    path = _tree(fresh_index.root, "a.txt")
    path.write_bytes(b"order foo TWO\n")  # same size, different bytes
    with pytest.raises(TrustError):
        _verify(fresh_index.root, fresh_index.record)
    with pytest.raises(TrustError):
        _verify(fresh_index.root, None)
    with pytest.raises(StaleIndexError):
        trigrep_search(fresh_index.root, rg_settings, SearchRequest("order foo", fixed=True))


def test_touched_but_unchanged_file(fresh_index: BuiltIndex) -> None:
    _writable(fresh_index.root)
    path = _tree(fresh_index.root, "a.txt")
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    with pytest.raises(TrustError, match="size or mtime"):
        _verify(fresh_index.root, fresh_index.record)


def test_same_size_edit_with_restored_mtime_is_caught_only_by_verify(
    fresh_index: BuiltIndex, rg_settings: Settings
) -> None:
    _writable(fresh_index.root)
    path = _tree(fresh_index.root, "a.txt")
    st = path.stat()
    path.write_bytes(b"order fox two\n")
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    with pytest.raises(TrustError, match="content changed"):
        _verify(fresh_index.root, fresh_index.record)
    # Documented limit: a single search cannot see this (best effort only).
    got = trigrep_search(fresh_index.root, rg_settings, SearchRequest("order foo", fixed=True))
    assert got.result.exit_code == 0


def test_added_file_and_added_directory(fresh_index: BuiltIndex) -> None:
    _writable(fresh_index.root)
    _tree(fresh_index.root, "extra.txt").write_bytes(b"foo\n")
    with pytest.raises(TrustError, match="membership"):
        _verify(fresh_index.root, fresh_index.record)
    _tree(fresh_index.root, "extra.txt").unlink()
    _tree(fresh_index.root, "newdir").mkdir()
    with pytest.raises(TrustError, match="directories"):
        _verify(fresh_index.root, fresh_index.record)


def test_deleted_file(fresh_index: BuiltIndex, rg_settings: Settings) -> None:
    _writable(fresh_index.root)
    _tree(fresh_index.root, "a.txt").unlink()
    with pytest.raises(TrustError, match="membership"):
        _verify(fresh_index.root, fresh_index.record)
    with pytest.raises(StaleIndexError):
        trigrep_search(fresh_index.root, rg_settings, SearchRequest("order foo two", fixed=True))


def _make_dir_link(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True
        )
    else:
        link.symlink_to(target, target_is_directory=True)


def test_linked_intermediate_directory(fresh_index: BuiltIndex, tmp_path: Path) -> None:
    _writable(fresh_index.root)
    real = _tree(fresh_index.root, "a")
    moved = tmp_path / "moved-a"
    shutil.move(str(real), str(moved))
    _make_dir_link(real, moved)
    with pytest.raises(TrustError, match="link"):
        _verify(fresh_index.root, fresh_index.record)


def test_file_replaced_by_link(fresh_index: BuiltIndex, tmp_path: Path) -> None:
    _writable(fresh_index.root)
    path = _tree(fresh_index.root, "a.txt")
    copy = tmp_path / "a.txt"
    shutil.copy2(path, copy)
    path.unlink()
    try:
        path.symlink_to(copy)
    except OSError:
        pytest.skip("creating file symlinks needs privileges on this Windows host")
    with pytest.raises(TrustError, match="link"):
        _verify(fresh_index.root, fresh_index.record)


def test_damaged_posting_list(fresh_index: BuiltIndex) -> None:
    post = fresh_index.root / "trigram" / "postings.bin"
    data = bytearray(post.read_bytes())
    data[-1] ^= 0x01
    post.write_bytes(bytes(data))
    with pytest.raises(TrustError, match=r"postings\.bin"):
        _verify(fresh_index.root, fresh_index.record)
    with pytest.raises(TrustError, match=r"postings\.bin"):
        _verify(fresh_index.root, None)


def _reseal(root: Path) -> None:
    """Recompute every local digest, as an attacker or a buggy tool could."""
    store = SnapshotDir(root)
    meta = json.loads(store.read("trigram/meta.json"))
    meta["postings_bin"] = store.digest("trigram/postings.bin")
    meta["lookup_bin"] = store.digest("trigram/lookup.bin")
    meta_bytes = canonical_json(meta)
    store.write("trigram/meta.json", meta_bytes)
    store.write("trigram/SEAL", sha256_hex(meta_bytes).encode() + b"\n")


def test_resealed_wrong_posting_passes_bare_and_fails_trusted(
    tmp_path: Path, rg_settings: Settings
) -> None:
    files = {
        b"0.txt": ("100644", b"abc\n"),
        b"1.txt": ("100644", b"xyz\n"),
        b"2.txt": ("100644", b"qrs\n"),
    }
    repo = build_repo(tmp_path / "repo", files)
    built = build_index(repo, tmp_path / "snap")
    store = SnapshotDir(built.root)
    with MmapIndexReader(store, "trigram") as reader:
        ref = reader.lookup(0x616263)  # "abc"
        assert ref is not None
        assert reader.read(ref) == [0]
        offset = ref.offset
    post = built.root / "trigram" / "postings.bin"
    data = bytearray(post.read_bytes())
    assert data[offset] == 0
    data[offset] = 1  # still one id, sorted, in range: well formed but wrong
    post.write_bytes(bytes(data))
    _reseal(built.root)

    _verify(built.root, None)  # bare verify cannot tell
    with pytest.raises(TrustError, match="seal record"):
        _verify(built.root, built.record)
    got = trigrep_search(built.root, rg_settings, SearchRequest("abc", fixed=True))
    assert got.result.exit_code == 1  # the miss a trusted session exists to prevent
    _writable(built.root)


def test_substituted_valid_index_of_another_commit(tmp_path: Path, mini_index: BuiltIndex) -> None:
    files = dict(mini_files())
    files[b"a.txt"] = ("100644", b"order foo changed\n")
    other = build_index(build_repo(tmp_path / "repo2", files), tmp_path / "snap2")
    with pytest.raises(TrustError, match="seal record"):
        _verify(other.root, mini_index.record)
    _writable(other.root)


def test_structural_corruption_reaches_reader_checks(fresh_index: BuiltIndex) -> None:
    lookup = fresh_index.root / "trigram" / "lookup.bin"
    data = bytearray(lookup.read_bytes())
    entry = unpack_lookup(bytes(data), 0)
    data[16 + 16 : 16 + 20] = (entry.n_docs + 1).to_bytes(4, "little")  # n_docs of entry 0
    lookup.write_bytes(bytes(data))
    _reseal(fresh_index.root)
    with pytest.raises(CorruptIndexError):
        _verify(fresh_index.root, None)


def test_seal_record_binding_fields(fresh_index: BuiltIndex) -> None:
    for field, value in [
        ("commit", "f" * 40),
        ("backend_params", {"len": 3}),
        ("format_version", 2),
    ]:
        record = {**fresh_index.record, field: value}
        with pytest.raises(TrustError, match=field):
            _verify(fresh_index.root, record)


def test_codec_is_what_meta_says(mini_index: BuiltIndex) -> None:
    meta = json.loads((mini_index.root / "trigram" / "meta.json").read_bytes())
    assert meta["codec"] == postings.CODEC_ID
    assert meta["backend_params"] == {"len": 3, "key": "be24"}


def test_build_refuses_existing_backend_without_force(
    mini_repo: MiniRepo, fresh_index: BuiltIndex
) -> None:
    with pytest.raises(TrigrepError, match="--force"):
        build_index(mini_repo, fresh_index.root)
