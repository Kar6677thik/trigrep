"""The exported tree on the local filesystem.

Files are staged outside ``tree/`` and renamed into place only when they pass
every content check, so a rejected blob never leaves an empty directory behind.
Everything is made read-only once written.
"""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

from trigrep.application.ports import FileStat, TreeWalk

_READ_ONLY_FILE = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH
_READ_ONLY_DIR = _READ_ONLY_FILE | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
_WRITABLE_DIR = _READ_ONLY_DIR | stat.S_IWUSR
_REPARSE_POINT = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT


def long_path(path: Path) -> str:
    """Spelling of ``path`` that survives Windows' 260-character limit."""
    text = str(path.absolute())
    if sys.platform == "win32" and not text.startswith("\\\\?\\"):
        return "\\\\?\\" + text
    return text


def is_link_like(st: os.stat_result) -> bool:
    """A symlink, junction or other reparse point."""
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & _REPARSE_POINT)


class _StagedFile:
    def __init__(self, staging: Path, final: Path) -> None:
        import uuid  # noqa: PLC0415 - only a build stages files

        self._tmp = staging / uuid.uuid4().hex
        self._final = final
        self._fh = open(long_path(self._tmp), "xb")  # noqa: SIM115 - closed in commit/discard

    def write(self, chunk: bytes) -> None:
        self._fh.write(chunk)

    def commit(self) -> FileStat:
        self._fh.close()
        os.makedirs(long_path(self._final.parent), exist_ok=True)
        os.replace(long_path(self._tmp), long_path(self._final))
        os.chmod(long_path(self._final), _READ_ONLY_FILE)
        st = os.stat(long_path(self._final))
        return FileStat(size=st.st_size, mtime_ns=st.st_mtime_ns)

    def discard(self) -> None:
        self._fh.close()
        os.unlink(long_path(self._tmp))


class FsTreeStore:
    """``TreeStore`` rooted at ``<snapshot>/tree``."""

    def __init__(self, root: Path, staging: Path) -> None:
        self._root = root
        self._staging = staging
        # stat() runs once per candidate of every query, so it builds no Path
        self._stat_prefix = long_path(root) + os.sep

    @property
    def root(self) -> Path:
        """Directory ripgrep runs in."""
        return self._root

    def _native(self, path: str) -> Path:
        return self._root.joinpath(*path.split("/"))

    def create(self, path: str) -> _StagedFile:
        """Stage a new file for ``path``."""
        self._staging.mkdir(parents=True, exist_ok=True)
        self._root.mkdir(parents=True, exist_ok=True)
        return _StagedFile(self._staging, self._native(path))

    def stat(self, path: str) -> FileStat:
        """Size and mtime of an exported file."""
        st = os.stat(self._stat_prefix + path.replace("/", os.sep), follow_symlinks=False)
        return FileStat(size=st.st_size, mtime_ns=st.st_mtime_ns)

    def read_chunks(self, path: str, chunk_bytes: int) -> Iterator[bytes]:
        """Read an exported file in pieces."""
        with open(long_path(self._native(path)), "rb") as fh:
            while chunk := fh.read(chunk_bytes):
                yield chunk

    def walk(self) -> TreeWalk:
        """Everything under the tree, without following links."""
        files: set[str] = set()
        dirs: set[str] = set()
        other: set[str] = set()
        if not self._root.exists():
            return TreeWalk(frozenset(), frozenset(), frozenset())
        stack: list[tuple[str, str]] = [("", long_path(self._root))]
        while stack:
            rel, native = stack.pop()
            with os.scandir(native) as it:
                for entry in it:
                    name = f"{rel}/{entry.name}" if rel else entry.name
                    st = entry.stat(follow_symlinks=False)
                    if is_link_like(st):
                        other.add(name)
                    elif stat.S_ISDIR(st.st_mode):
                        dirs.add(name)
                        stack.append((name, entry.path))
                    elif stat.S_ISREG(st.st_mode):
                        files.add(name)
                    else:
                        other.add(name)
        return TreeWalk(frozenset(files), frozenset(dirs), frozenset(other))

    def finalize(self) -> None:
        """Remove the staging area and make every directory read-only."""
        if self._staging.exists():
            self._staging.rmdir()
        self._root.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            return  # directory read-only bits mean something else on Windows
        for dirpath, _dirnames, _files in os.walk(self._root, topdown=False):
            os.chmod(dirpath, _READ_ONLY_DIR)


def make_writable(root: Path) -> None:
    """Undo ``finalize`` so a tree can be deleted (``--force`` rebuilds and tests)."""
    if not root.exists():
        return
    for dirpath, _dirnames, filenames in os.walk(long_path(root)):
        os.chmod(dirpath, _WRITABLE_DIR)
        for name in filenames:
            os.chmod(os.path.join(dirpath, name), _READ_ONLY_FILE | stat.S_IWUSR)
