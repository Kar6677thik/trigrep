"""Rule S3: the disk index holds exactly what the obvious in-memory build holds.

Small caps force chunk carry-over, mid-file spills, many runs and multi-pass merges.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from trigrep.adapters.disk_index_writer import BuildCaps, DiskPostingBuilder, make_batches
from trigrep.adapters.memory_index import MemoryIndex
from trigrep.adapters.mmap_index_reader import MmapIndexReader
from trigrep.adapters.snapshot_dir import SnapshotDir
from trigrep.application.export_snapshot import build_tables
from trigrep.domain.grams.trigram import TrigramScheme
from trigrep.domain.manifest import FileEntry
from trigrep.domain.snapshot import CommitId

COMMIT = CommitId("0" * 40)
TINY = BuildCaps(
    chunk_bytes=7, batch_bytes=40, file_set_max_keys=5, run_max_postings=9, merge_fanin=2
)


def disk_postings(
    root: Path, docs: list[tuple[str, bytes]], caps: BuildCaps, workers: int = 1
) -> dict[int, list[int]]:
    store = SnapshotDir(root)
    tree = root / "tree"
    files = []
    for path, data in docs:
        target = tree.joinpath(*path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        files.append(FileEntry(path, len(data), 0, bytes(20)))
    files_bin, paths_bin, snapshot_json = build_tables(COMMIT, files, {})
    store.write("files.bin", files_bin)
    store.write("paths.bin", paths_bin)
    store.write("snapshot.json", snapshot_json)
    out = store.backend_dir("trigram")
    out.mkdir()
    stats = DiskPostingBuilder(tree, workers, caps).build(
        TrigramScheme(), [(i, p) for i, (p, _d) in enumerate(docs)], out
    )
    store.write("trigram/meta.json", b'{"backend":"trigram"}')
    with MmapIndexReader(store, "trigram") as reader:
        result = {ref.key: reader.read(ref) for ref in reader.iter_refs()}
    assert stats.n_keys == len(result)
    assert stats.n_postings == sum(len(v) for v in result.values())
    assert not (out / "runs").exists()
    return result


doc_text = st.binary(max_size=60) | st.text(alphabet="abc\né", max_size=50).map(str.encode)
corpora = st.lists(doc_text, min_size=0, max_size=8)


@settings(max_examples=60, deadline=None)
@given(corpora)
def test_disk_equals_memory_with_tiny_caps(texts: list[bytes]) -> None:
    docs = [(f"d/{i:02d}.txt", t) for i, t in enumerate(texts)]
    with tempfile.TemporaryDirectory() as tmp:
        got = disk_postings(Path(tmp), docs, TINY)
    assert got == MemoryIndex(TrigramScheme(), docs).as_dict()


def test_disk_equals_memory_with_workers(tmp_path: Path) -> None:
    docs = [(f"w/{i:03d}.txt", (b"alpha beta %d gamma\n" % i) * (i + 1)) for i in range(60)]
    caps = BuildCaps(
        chunk_bytes=64, batch_bytes=200, file_set_max_keys=20, run_max_postings=50, merge_fanin=3
    )
    got = disk_postings(tmp_path, docs, caps, workers=2)
    assert got == MemoryIndex(TrigramScheme(), docs).as_dict()


def test_batches_are_contiguous_and_oversized_files_are_alone() -> None:
    docs = [(0, "a", 10), (1, "b", 10), (2, "big", 100), (3, "c", 5), (4, "d", 5)]
    batches = make_batches(docs, 25)
    assert [[d for d, _ in b.docs] for b in batches] == [[0, 1], [2], [3, 4]]


@pytest.mark.slow
def test_single_nine_mib_line(tmp_path: Path) -> None:
    line = bytes((i * 7919 + i // 251) % 251 + 1 for i in range(256)).replace(b"\n", b"x")
    big = line * (9 * 1024 * 1024 // len(line))
    caps = BuildCaps(
        chunk_bytes=1 << 20,
        batch_bytes=8 << 20,
        file_set_max_keys=5_000,
        run_max_postings=20_000,
        merge_fanin=4,
    )
    docs = [("big.txt", big), ("small.txt", line[:50])]
    got = disk_postings(tmp_path, docs, caps)
    assert got == MemoryIndex(TrigramScheme(), docs).as_dict()
    shutil.rmtree(tmp_path / "tree")
