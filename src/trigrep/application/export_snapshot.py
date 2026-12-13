"""Export one commit's tracked text files into a read-only tree (SPEC 2.5, 4.4 step 1)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from trigrep.application.ports import FileStat, SnapshotSource, TreeStore
from trigrep.domain.content import BlobCheck
from trigrep.domain.errors import SnapshotError
from trigrep.domain.index_format import (
    MAGIC_FILES,
    MAGIC_PATHS,
    FileRecord,
    pack_file_record,
    pack_header,
)
from trigrep.domain.manifest import (
    Exclusion,
    FileEntry,
    TreeEntry,
    case_collisions,
    manifest_digest,
    mode_exclusion,
    path_exclusion,
    sort_paths,
)
from trigrep.domain.seal import canonical_json, file_digest
from trigrep.domain.snapshot import FORMAT_VERSION, CommitId


@dataclass(frozen=True, slots=True)
class ExportedSnapshot:
    """The result of an export: the manifest in doc-id order and the table images."""

    commit: CommitId
    files: list[FileEntry]
    files_bin: bytes
    paths_bin: bytes
    snapshot_json: bytes
    exclusions: dict[str, int]


def select_manifest(entries: list[TreeEntry]) -> tuple[dict[str, TreeEntry], Counter[str]]:
    """Apply the mode and path filters, including case aliases, before any write."""
    excluded: Counter[str] = Counter()
    keep: dict[str, TreeEntry] = {}
    for entry in entries:
        reason = mode_exclusion(entry.mode) or path_exclusion(entry.path)
        if reason is not None:
            excluded[reason.value] += 1
            continue
        keep[entry.path.decode("utf-8")] = entry
    for path in case_collisions(keep):
        excluded[Exclusion.PATH_CASE_COLLISION.value] += 1
        del keep[path]
    return keep, excluded


def build_tables(
    commit: CommitId, files: list[FileEntry], exclusions: dict[str, int]
) -> tuple[bytes, bytes, bytes]:
    """``files.bin``, ``paths.bin`` and ``snapshot.json`` for a manifest in doc-id order."""
    paths = bytearray(pack_header(MAGIC_PATHS))
    records = bytearray(pack_header(MAGIC_FILES))
    for entry in files:
        encoded = entry.path.encode("utf-8")
        records += pack_file_record(
            FileRecord(len(paths), len(encoded), entry.size, entry.mtime_ns, entry.oid)
        )
        paths += encoded
    files_bin, paths_bin = bytes(records), bytes(paths)
    snapshot = {
        "format_version": FORMAT_VERSION,
        "commit": commit.hex,
        "manifest_digest": manifest_digest([(f.path, f.oid) for f in files]),
        "n_files": len(files),
        "text_bytes": sum(f.size for f in files),
        "exclusions": dict(sorted(exclusions.items())),
        "files_bin": file_digest(files_bin),
        "paths_bin": file_digest(paths_bin),
    }
    return files_bin, paths_bin, canonical_json(snapshot)


class ExportSnapshot:
    """Use case: stream every manifest blob into the tree, checking it on the way."""

    def __init__(
        self,
        source: SnapshotSource,
        tree: TreeStore,
        progress: Callable[[int, int], None] | None = None,
    ) -> None:
        self._source = source
        self._tree = tree
        self._progress = progress

    def run(self, rev: str) -> ExportedSnapshot:
        """Export ``rev``; nothing is held whole in memory."""
        commit = self._source.resolve(rev)
        keep, excluded = select_manifest(self._source.list_tree(commit))
        order = list(keep)
        written: dict[str, tuple[FileStat, bytes]] = {}
        blobs = self._source.iter_blobs([keep[p].oid for p in order])
        for i, (path, blob) in enumerate(zip(order, blobs, strict=True)):
            check = BlobCheck(blob.size)
            out = self._tree.create(path)
            try:
                for chunk in blob.chunks:
                    check.update(chunk)
                    out.write(chunk)
                verdict = check.finish()
            except BaseException:
                out.discard()
                raise
            if check.oid != blob.oid:
                out.discard()
                raise SnapshotError(f"blob for {path} does not hash to its id")
            if verdict is None:
                written[path] = (out.commit(), blob.oid)
            else:
                out.discard()
                excluded[verdict.value] += 1
            if self._progress is not None:
                self._progress(i + 1, len(order))
        self._tree.finalize()
        files = [
            FileEntry(
                path=p, size=written[p][0].size, mtime_ns=written[p][0].mtime_ns, oid=written[p][1]
            )
            for p in sort_paths(written)
        ]
        exclusions = dict(excluded)
        files_bin, paths_bin, snapshot_json = build_tables(commit, files, exclusions)
        return ExportedSnapshot(commit, files, files_bin, paths_bin, snapshot_json, exclusions)
