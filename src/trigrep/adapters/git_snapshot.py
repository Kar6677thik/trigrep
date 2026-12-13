"""Read a commit straight from the object database: no checkout, no filters.

``git ls-tree -r -z`` lists the tree and ``git cat-file --batch`` streams blobs, so
the exported bytes are the committed bytes on every platform: no end-of-line
conversion, no smudge filters, no ``export-ignore``.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import IO

from trigrep.application.ports import Blob
from trigrep.domain.errors import SnapshotError
from trigrep.domain.manifest import TreeEntry
from trigrep.domain.snapshot import CommitId

READ_CHUNK = 1 << 20
_GIT_TIMEOUT_S = 600


class GitSnapshotSource:
    """``SnapshotSource`` over a local repository (bare or not)."""

    def __init__(self, repo: Path, chunk_bytes: int = READ_CHUNK) -> None:
        self._repo = repo
        self._chunk = chunk_bytes

    def _git(self, *args: str) -> bytes:
        try:
            proc = subprocess.run(
                ["git", "-C", str(self._repo), *args],
                capture_output=True,
                check=False,
                timeout=_GIT_TIMEOUT_S,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SnapshotError(f"git {args[0]} failed: {exc}") from exc
        if proc.returncode != 0:
            msg = proc.stderr.decode("utf-8", "replace").strip()
            raise SnapshotError(f"git {args[0]} failed: {msg}")
        return proc.stdout

    def resolve(self, rev: str) -> CommitId:
        """Resolve ``rev`` to a full SHA-1 commit id."""
        fmt = self._git("rev-parse", "--show-object-format").strip()
        if fmt != b"sha1":
            raise SnapshotError(f"object format {fmt.decode()} is not supported (SHA-1 only)")
        out = self._git("rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}")
        try:
            return CommitId(out.decode("ascii").strip())
        except ValueError as exc:
            raise SnapshotError(str(exc)) from exc

    def list_tree(self, commit: CommitId) -> list[TreeEntry]:
        """All entries of the commit's tree, recursively, with raw path bytes."""
        out = self._git("ls-tree", "-r", "-z", "--full-tree", commit.hex)
        entries: list[TreeEntry] = []
        for record in out.split(b"\0"):
            if not record:
                continue
            meta, _, path = record.partition(b"\t")
            mode, _kind, oid_hex = meta.split(b" ")
            entries.append(TreeEntry(path=path, mode=mode, oid=bytes.fromhex(oid_hex.decode())))
        return entries

    def iter_blobs(self, oids: Sequence[bytes]) -> Iterator[Blob]:
        """Stream blobs in order through one ``cat-file --batch`` process.

        Requests are sent one at a time and each reply is drained before the
        next request, so neither pipe can fill up and deadlock.
        """
        proc = subprocess.Popen(
            ["git", "-C", str(self._repo), "cat-file", "--batch"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        assert proc.stdin is not None  # noqa: S101 - Popen contract with PIPE
        assert proc.stdout is not None  # noqa: S101
        try:
            yield from self._read_batch(proc.stdin, proc.stdout, oids)
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            proc.stdout.close()
            proc.wait(timeout=_GIT_TIMEOUT_S)

    def _read_batch(
        self, stdin: IO[bytes], stdout: IO[bytes], oids: Sequence[bytes]
    ) -> Iterator[Blob]:
        # One request at a time keeps the pipes from deadlocking on large trees.
        for oid in oids:
            stdin.write(oid.hex().encode("ascii") + b"\n")
            stdin.flush()
            header = stdout.readline()
            parts = header.split()
            if len(parts) != 3 or parts[1] != b"blob":
                raise SnapshotError(f"unexpected cat-file reply: {header!r}")
            size = int(parts[2])
            consumed = [0]

            def chunks(size: int = size, consumed: list[int] = consumed) -> Iterator[bytes]:
                while consumed[0] < size:
                    piece = stdout.read(min(self._chunk, size - consumed[0]))
                    if not piece:
                        raise SnapshotError("cat-file stream ended early")
                    consumed[0] += len(piece)
                    yield piece

            yield Blob(oid=oid, size=size, chunks=chunks())
            # Drain anything the caller did not read, then the trailing LF.
            for _ in chunks():
                pass
            if stdout.read(1) != b"\n":
                raise SnapshotError("cat-file stream lost framing")
