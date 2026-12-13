"""Snapshot identity (SPEC section 4.1)."""

from __future__ import annotations

import re
from dataclasses import dataclass

FORMAT_VERSION = 1
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


@dataclass(frozen=True, slots=True)
class CommitId:
    """A full 40-hex SHA-1 commit id; SHA-256 repositories are refused."""

    hex: str

    def __post_init__(self) -> None:
        if not _COMMIT_RE.match(self.hex):
            raise ValueError(f"not a 40-hex SHA-1 commit id: {self.hex!r}")


@dataclass(frozen=True, slots=True)
class SnapshotId:
    """The identity two indexes must share to be comparable."""

    commit: CommitId
    manifest_digest: str
    format_version: int = FORMAT_VERSION
