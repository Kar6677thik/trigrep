"""Layout of a snapshot directory (SPEC section 4.2).

```
<dir>/snapshot.json files.bin paths.bin tree/ <backend>/{meta.json,lookup.bin,postings.bin,SEAL}
```
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

from trigrep.adapters.fs_tree import FsTreeStore, is_link_like, long_path, make_writable
from trigrep.domain.errors import CorruptIndexError, TrustError

SNAPSHOT_JSON = "snapshot.json"
FILES_BIN = "files.bin"
PATHS_BIN = "paths.bin"
TREE_DIR = "tree"
STAGING_DIR = ".staging"
META_JSON = "meta.json"
LOOKUP_BIN = "lookup.bin"
POSTINGS_BIN = "postings.bin"
SEAL_FILE = "SEAL"
BUILD_STATS = "build_stats.json"
_HASH_CHUNK = 1 << 20


class SnapshotDir:
    """File access for one snapshot directory."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def tree(self) -> FsTreeStore:
        """The exported tree."""
        return FsTreeStore(self.root / TREE_DIR, self.root / STAGING_DIR)

    def has_snapshot(self) -> bool:
        """Whether an export has completed here."""
        return (self.root / SNAPSHOT_JSON).is_file()

    def backend_dir(self, backend: str) -> Path:
        """Directory of one backend's index files."""
        return self.root / backend

    def read(self, name: str) -> bytes:
        """Whole contents of a file relative to the root."""
        try:
            return (self.root / name).read_bytes()
        except FileNotFoundError as exc:
            raise CorruptIndexError(f"corrupt index: missing {name}") from exc

    def write(self, name: str, data: bytes) -> None:
        """Write a file relative to the root, creating its directory."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def digest(self, name: str) -> dict[str, object]:
        """Streaming SHA-256 and length of a file relative to the root."""
        h = hashlib.sha256()
        size = 0
        try:
            with open(self.root / name, "rb") as fh:
                while chunk := fh.read(_HASH_CHUNK):
                    h.update(chunk)
                    size += len(chunk)
        except FileNotFoundError as exc:
            raise CorruptIndexError(f"corrupt index: missing {name}") from exc
        return {"sha256": h.hexdigest(), "len": size}

    def check_no_links(self, backend: str) -> None:
        """The root, the backend directory and every index file are real entries.

        Links inside ``tree/`` are found by the tree walk.
        """
        names = [
            "",
            SNAPSHOT_JSON,
            FILES_BIN,
            PATHS_BIN,
            TREE_DIR,
            backend,
            f"{backend}/{META_JSON}",
            f"{backend}/{LOOKUP_BIN}",
            f"{backend}/{POSTINGS_BIN}",
        ]
        for name in names:
            path = self.root / name if name else self.root
            try:
                st = os.lstat(long_path(path))
            except FileNotFoundError as exc:
                raise TrustError(f"trusted verification failed: missing {name or '.'}") from exc
            if is_link_like(st):
                raise TrustError(f"trusted verification failed: {name or '.'} is a link")

    def remove_backend(self, backend: str) -> None:
        """Delete one backend's files (``--force``)."""
        path = self.backend_dir(backend)
        if path.exists():
            shutil.rmtree(path)

    def remove_all(self) -> None:
        """Delete the whole snapshot directory (``--force`` with another commit)."""
        if self.root.exists():
            make_writable(self.root / TREE_DIR)
            shutil.rmtree(long_path(self.root))
