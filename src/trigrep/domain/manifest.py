"""Manifest value objects, the path domain and ripgrep's path order.

The manifest is the frozen set of files both trigrep and ripgrep search. Every
filter here runs on every platform before anything is written, so the manifest
and its digest do not depend on the machine that built them (SPEC section 2.5).
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

BLOB_OID_LEN = 20
REGULAR_MODES = frozenset({b"100644", b"100755"})
SYMLINK_MODE = b"120000"
SUBMODULE_MODE = b"160000"

_WINDOWS_FORBIDDEN = frozenset('<>:"|?*\\')
_WINDOWS_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_CONTROL_LIMIT = 0x20
_DEL = 0x7F


class Exclusion(StrEnum):
    """Why a blob at the commit is not part of the manifest."""

    SYMLINK = "symlink"
    SUBMODULE = "submodule"
    OTHER_MODE = "other_mode"
    PATH_NOT_UTF8 = "path_not_utf8"
    PATH_CONTROL_CHAR = "path_control_char"
    PATH_NOT_PORTABLE = "path_not_portable"
    PATH_CASE_COLLISION = "path_case_collision"
    BINARY = "binary"
    CONTENT_NOT_UTF8 = "content_not_utf8"


@dataclass(frozen=True, slots=True)
class TreeEntry:
    """One entry of ``git ls-tree -r``: raw path bytes, mode and blob id."""

    path: bytes
    mode: bytes
    oid: bytes

    def __post_init__(self) -> None:
        if len(self.oid) != BLOB_OID_LEN:
            raise ValueError("blob id must be 20 raw bytes")


@dataclass(frozen=True, slots=True)
class FileEntry:
    """A manifest file as recorded in ``files.bin``."""

    path: str
    size: int
    mtime_ns: int
    oid: bytes


def mode_exclusion(mode: bytes) -> Exclusion | None:
    """Classify a tree entry by mode; ``None`` means a regular file."""
    if mode in REGULAR_MODES:
        return None
    if mode == SYMLINK_MODE:
        return Exclusion.SYMLINK
    if mode == SUBMODULE_MODE:
        return Exclusion.SUBMODULE
    return Exclusion.OTHER_MODE


def path_exclusion(path: bytes) -> Exclusion | None:
    """Apply the per-path filters of SPEC 2.5 (everything except case aliases)."""
    try:
        text = path.decode("utf-8")
    except UnicodeDecodeError:
        return Exclusion.PATH_NOT_UTF8
    if any(ord(ch) < _CONTROL_LIMIT or ord(ch) == _DEL for ch in text):
        return Exclusion.PATH_CONTROL_CHAR
    for component in text.split("/"):
        if not _portable_component(component):
            return Exclusion.PATH_NOT_PORTABLE
    return None


def _portable_component(component: str) -> bool:
    if not component or component in {".", ".."}:
        return False
    if any(ch in _WINDOWS_FORBIDDEN for ch in component):
        return False
    if component[-1] in {".", " "}:
        return False
    stem = component.split(".", 1)[0].rstrip(" ")
    return stem.upper() not in _WINDOWS_RESERVED


def case_collisions(paths: Iterable[str]) -> set[str]:
    """Return every path that takes part in a case alias anywhere in its namespace.

    For each leading run of components (every directory prefix and the full path),
    all spellings that are equal after Unicode case folding must be identical.
    If they are not, every file under every spelling of that group is excluded.
    This catches ``Dir/a`` against ``dir/b`` and a file ``A`` against ``a/b``,
    which a case-insensitive filesystem would otherwise merge.
    """
    path_list = list(paths)
    spellings: dict[tuple[str, ...], set[tuple[str, ...]]] = defaultdict(set)
    for path in path_list:
        parts = tuple(path.split("/"))
        for depth in range(1, len(parts) + 1):
            prefix = parts[:depth]
            spellings[tuple(p.casefold() for p in prefix)].add(prefix)
    bad_prefixes = {
        spelling for group in spellings.values() if len(group) > 1 for spelling in group
    }
    if not bad_prefixes:
        return set()
    excluded: set[str] = set()
    for path in path_list:
        parts = tuple(path.split("/"))
        if any(parts[:depth] in bad_prefixes for depth in range(1, len(parts) + 1)):
            excluded.add(path)
    return excluded


def path_sort_key(path: str) -> tuple[bytes, ...]:
    """Ripgrep's ``--sort path`` order: names compared byte-wise per directory.

    This is a comparison of the tuple of components, not of the whole string:
    ``a/b`` sorts before ``a.txt`` because ``a`` < ``a.txt``.
    """
    return tuple(part.encode("utf-8") for part in path.split("/"))


def sort_paths(paths: Iterable[str]) -> list[str]:
    """Sort paths into doc-id order."""
    return sorted(paths, key=path_sort_key)


def manifest_digest(entries: Sequence[tuple[str, bytes]]) -> str:
    """SHA-256 over ``path NUL hex(oid) LF`` for every file, in doc-id order."""
    digest = hashlib.sha256()
    for path, oid in entries:
        digest.update(path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(oid.hex().encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def implied_directories(paths: Iterable[str]) -> set[str]:
    """Every directory a set of files implies, as '/'-separated relative paths."""
    dirs: set[str] = set()
    for path in paths:
        parts = path.split("/")
        for depth in range(1, len(parts)):
            dirs.add("/".join(parts[:depth]))
    return dirs


def git_blob_oid_prefix(size: int) -> bytes:
    """The header git hashes before a blob's bytes to form its object id."""
    return b"blob " + str(size).encode("ascii") + b"\0"
