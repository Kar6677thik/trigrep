"""Use case: export a commit once and build one backend's index over it (SPEC 4.4)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from trigrep.application.export_snapshot import ExportSnapshot
from trigrep.application.ports import (
    PostingBuilder,
    PostingStats,
    SnapshotSource,
    SnapshotStore,
)
from trigrep.application.verify_index import VerifyIndex
from trigrep.domain import postings
from trigrep.domain.errors import SnapshotError
from trigrep.domain.grams.base import GramScheme
from trigrep.domain.index_format import parse_file_table
from trigrep.domain.manifest import FileEntry
from trigrep.domain.seal import canonical_json, seal_record, sha256_hex
from trigrep.domain.snapshot import FORMAT_VERSION


@dataclass(frozen=True, slots=True)
class BuildResult:
    """What a build produced; ``record`` is the seal record to store outside."""

    record: dict[str, Any]
    n_files: int
    exported: bool
    export_seconds: float
    index_seconds: float
    stats: PostingStats


class BuildIndex:
    """Export (or re-verify an existing export) and index it with one scheme."""

    def __init__(
        self,
        source: SnapshotSource,
        store: SnapshotStore,
        builder: PostingBuilder,
        verifier: VerifyIndex,
        version: str,
        clock: Callable[[], float] = time.perf_counter,
        now_utc: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._source = source
        self._store = store
        self._builder = builder
        self._verifier = verifier
        self._version = version
        self._clock = clock
        self._now = now_utc

    def run(self, rev: str, scheme: GramScheme, *, force: bool = False) -> BuildResult:
        """Build ``scheme``'s index for ``rev`` and return its seal record."""
        commit = self._source.resolve(rev)
        start = self._clock()
        exported = False
        if self._store.has_snapshot():
            snapshot = json.loads(self._store.read("snapshot.json"))
            if snapshot.get("commit") != commit.hex:
                if not force:
                    raise SnapshotError(
                        f"{self._store.root} holds commit {snapshot.get('commit')}, "
                        f"not {commit.hex}; use --force to replace it"
                    )
                self._store.remove_all()
        if self._store.has_snapshot():
            files = self._verifier.verify_snapshot()
        else:
            result = ExportSnapshot(self._source, self._store.tree()).run(commit.hex)
            self._store.write("files.bin", result.files_bin)
            self._store.write("paths.bin", result.paths_bin)
            self._store.write("snapshot.json", result.snapshot_json)
            files = result.files
            exported = True
        export_seconds = self._clock() - start

        backend_dir = self._store.backend_dir(scheme.name)
        if backend_dir.exists():
            if not force:
                raise SnapshotError(f"{backend_dir} exists; use --force to rebuild it")
            self._store.remove_backend(scheme.name)
        backend_dir.mkdir(parents=True)
        start = self._clock()
        stats = self._builder.build(scheme, [(i, f.path) for i, f in enumerate(files)], backend_dir)
        index_seconds = self._clock() - start

        snapshot_bytes = self._store.read("snapshot.json")
        snapshot = json.loads(snapshot_bytes)
        meta = {
            "format_version": FORMAT_VERSION,
            "backend": scheme.name,
            "backend_params": dict(scheme.params),
            "codec": postings.CODEC_ID,
            "snapshot_json_sha256": sha256_hex(snapshot_bytes),
            "lookup_bin": self._store.digest(f"{scheme.name}/lookup.bin"),
            "postings_bin": self._store.digest(f"{scheme.name}/postings.bin"),
            "n_keys": stats.n_keys,
            "n_postings": stats.n_postings,
        }
        meta_bytes = canonical_json(meta)
        self._store.write(f"{scheme.name}/meta.json", meta_bytes)
        seal = sha256_hex(meta_bytes)
        self._store.write(f"{scheme.name}/SEAL", seal.encode("ascii") + b"\n")
        build_stats = {
            "exported": exported,
            "export_seconds": export_seconds,
            "index_seconds": index_seconds,
            "n_runs": stats.n_runs,
            "merge_passes": stats.merge_passes,
            "peak_run_bytes": stats.peak_run_bytes,
            "total_run_bytes": stats.total_run_bytes,
        }
        self._store.write(f"{scheme.name}/build_stats.json", canonical_json(build_stats))
        record = seal_record(
            seal=seal,
            snapshot=snapshot,
            meta=meta,
            trigrep_version=self._version,
            built_utc=self._now().strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        return BuildResult(
            record=record,
            n_files=len(files),
            exported=exported,
            export_seconds=export_seconds,
            index_seconds=index_seconds,
            stats=stats,
        )


def manifest_files(store: SnapshotStore) -> list[FileEntry]:
    """The file table of an existing snapshot, structurally checked."""
    return parse_file_table(store.read("files.bin"), store.read("paths.bin"))
