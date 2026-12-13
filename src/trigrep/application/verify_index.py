"""Trusted and diagnostic verification of a snapshot directory (SPEC 4.7).

Trusted verification compares the directory with a seal record kept outside it.
Without a record, the same checks run against the local ``SEAL`` copy, which
shows internal consistency only, never provenance.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from trigrep.application.ports import IndexReader, SnapshotStore
from trigrep.domain.content import BlobCheck
from trigrep.domain.errors import TrustError
from trigrep.domain.index_format import parse_file_table
from trigrep.domain.manifest import FileEntry, implied_directories
from trigrep.domain.seal import check_seal_binding, sha256_hex

HASH_CHUNK = 1 << 20
DIAGNOSTIC_BANNER = "DIAGNOSTIC ONLY: internal consistency, not provenance"


@dataclass(frozen=True, slots=True)
class VerifyReport:
    """What a verification covered."""

    backend: str
    trusted: bool
    files_checked: int
    keys_checked: int
    postings_checked: int


def _load_json(data: bytes, name: str) -> dict[str, Any]:
    try:
        value = json.loads(data)
    except json.JSONDecodeError as exc:
        raise TrustError(f"verification failed: {name} is not JSON") from exc
    if not isinstance(value, dict):
        raise TrustError(f"verification failed: {name} is not an object")
    return value


class VerifyIndex:
    """Use case: check the export, the tables and one backend's index."""

    def __init__(self, store: SnapshotStore, open_reader: Callable[[str], IndexReader]) -> None:
        self._store = store
        self._open_reader = open_reader

    def verify_snapshot(self) -> list[FileEntry]:
        """Check the tables' digests, the tree's membership and every file's bytes."""
        snapshot = _load_json(self._store.read("snapshot.json"), "snapshot.json")
        for name, field in (("files.bin", "files_bin"), ("paths.bin", "paths_bin")):
            if self._store.digest(name) != snapshot.get(field):
                raise TrustError(f"verification failed: {name} does not match snapshot.json")
        files = parse_file_table(self._store.read("files.bin"), self._store.read("paths.bin"))
        tree = self._store.tree()
        walk = tree.walk()
        expected_files = {f.path for f in files}
        if walk.other:
            raise TrustError(
                f"verification failed: link or special file in tree: {sorted(walk.other)[0]}"
            )
        if walk.files != expected_files:
            extra = sorted(walk.files - expected_files)
            missing = sorted(expected_files - walk.files)
            raise TrustError(
                f"verification failed: tree membership differs (extra {extra[:3]}, "
                f"missing {missing[:3]})"
            )
        if walk.dirs != implied_directories(expected_files):
            raise TrustError("verification failed: tree directories differ from the manifest")
        for entry in files:
            stat = tree.stat(entry.path)
            if (stat.size, stat.mtime_ns) != (entry.size, entry.mtime_ns):
                raise TrustError(f"verification failed: {entry.path} size or mtime changed")
            check = BlobCheck(entry.size)
            for chunk in tree.read_chunks(entry.path, HASH_CHUNK):
                check.update(chunk)
            check.finish()
            if check.oid != entry.oid:
                raise TrustError(f"verification failed: {entry.path} content changed")
        return files

    def verify_backend(self, backend: str, record: Mapping[str, Any] | None) -> VerifyReport:
        """Full verification of one backend; ``record`` makes it trusted."""
        self._store.check_no_links(backend)
        meta_bytes = self._store.read(f"{backend}/meta.json")
        meta = _load_json(meta_bytes, "meta.json")
        snapshot_bytes = self._store.read("snapshot.json")
        snapshot = _load_json(snapshot_bytes, "snapshot.json")
        if record is not None:
            check_seal_binding(record, meta_bytes=meta_bytes, snapshot=snapshot, meta=meta)
        else:
            local = self._store.read(f"{backend}/SEAL").decode("ascii", "replace").strip()
            if local != sha256_hex(meta_bytes):
                raise TrustError("verification failed: meta.json does not match the local SEAL")
        if meta.get("snapshot_json_sha256") != sha256_hex(snapshot_bytes):
            raise TrustError("verification failed: snapshot.json does not match meta.json")
        for name, field in (("lookup.bin", "lookup_bin"), ("postings.bin", "postings_bin")):
            if self._store.digest(f"{backend}/{name}") != meta.get(field):
                raise TrustError(f"verification failed: {name} does not match meta.json")
        files = self.verify_snapshot()
        keys = 0
        postings_seen = 0
        reader = self._open_reader(backend)
        try:
            for ref in reader.iter_refs():
                postings_seen += len(reader.read(ref))
                keys += 1
        finally:
            close = getattr(reader, "close", None)
            if callable(close):
                close()
        if keys != meta.get("n_keys") or postings_seen != meta.get("n_postings"):
            raise TrustError("verification failed: key or posting count differs from meta.json")
        return VerifyReport(
            backend=backend,
            trusted=record is not None,
            files_checked=len(files),
            keys_checked=keys,
            postings_checked=postings_seen,
        )
