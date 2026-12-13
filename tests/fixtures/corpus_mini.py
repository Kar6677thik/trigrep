"""``corpus-mini``: a small git repository built at test time with git plumbing.

Plumbing (``hash-object`` and ``update-index --index-info``) writes paths that a
Windows checkout could never hold, such as two names differing only in case, so
the same repository exists on every platform.
"""

from __future__ import annotations

import os
import random
import subprocess
from dataclasses import dataclass
from pathlib import Path

_WORDS = [
    "alpha",
    "beta",
    "gamma",
    "delta",
    "epsilon",
    "zeta",
    "theta",
    "kappa",
    "lambda",
    "omicron",
    "sigma",
    "omega",
    "parse",
    "token",
    "buffer",
    "stream",
    "index",
    "query",
    "regex",
    "match",
    "commit",
    "snapshot",
    "export",
    "worker",
    "merge",
    "posting",
    "lookup",
    "varint",
    "header",
    "record",
    "manifest",
    "digest",
    "verify",
    "kernel",
    "module",
    "socket",
    "thread",
    "mutex",
    "channel",
    "signal",
    "handler",
    "config",
    "loader",
]

FIXED_ENV = {
    "GIT_AUTHOR_NAME": "Fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "Fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
}


def _filler(rng: random.Random, lines: int) -> bytes:
    out = [" ".join(rng.choice(_WORDS) for _ in range(rng.randint(3, 9))) for _ in range(lines)]
    return ("\n".join(out) + "\n").encode()


def mini_files() -> dict[bytes, tuple[str, bytes]]:
    """Path -> (mode, content). Paths are raw bytes, as git stores them."""
    rng = random.Random(1729)
    files: dict[bytes, tuple[str, bytes]] = {}
    for i in range(40):
        files[f"filler/f{i:02d}.txt".encode()] = ("100644", _filler(rng, rng.randint(5, 30)))
    text = {
        "crlf.txt": b"alpha foo\r\nbeta bar\r\n",
        "bom.txt": b"\xef\xbb\xbfFOO bar\n",
        "unicode/naïve.py": "def naïve_func():\n    return 'résumé'\n".encode(),
        "upper.txt": b"FOO BAR\n",
        "kelvin.txt": "Kat\n".encode(),
        "longs.txt": "ſat\n".encode(),
        "iota.txt": "fooι\n".encode(),
        "long_line.txt": b"x" * 150_000 + b" needle_in_long_line " + b"y" * 50_000 + b"\n",
        "empty.txt": b"",
        "no_newline.txt": b"last line foo",
        "-": b"dash foo\n",
        "with space/a b.txt": b"space foo\n",
        ".hidden": b"hidden foo\n",
        ".gitignore": b"ignored.log\n",
        "ignored.log": b"ignored foo\n",
        "a/b.txt": b"order foo one\n",
        "a.txt": b"order foo two\n",
        "a-b/c.txt": b"order foo three\n",
        "a/c/d.txt": b"order foo four\n",
        "zz/deep/er/still/file.txt": b"deep needle_deep\n",
        "exec.sh": b"#!/bin/sh\necho foo\n",
    }
    for path, content in text.items():
        files[path.encode()] = ("100755" if path == "exec.sh" else "100644", content)
    excluded = {
        b"bin.dat": ("100644", b"foo\0bar\n"),
        b"latin1.txt": ("100644", b"caf\xe9 foo\n"),
        b"Case.txt": ("100644", b"case foo\n"),
        b"case.txt": ("100644", b"case foo\n"),
        b"Dir/a.txt": ("100644", b"dir foo\n"),
        b"dir/b.txt": ("100644", b"dir foo\n"),
        b"Q": ("100644", b"q foo\n"),
        b"q/b.txt": ("100644", b"q foo\n"),
        b"ctrl\x01.txt": ("100644", b"ctrl foo\n"),
        b"bad:name.txt": ("100644", b"colon foo\n"),
        b"link": ("120000", b"a.txt"),
    }
    files.update(excluded)
    return files


EXPECTED_EXCLUSIONS = {
    "binary": 1,
    "content_not_utf8": 1,
    "path_case_collision": 6,
    "path_control_char": 1,
    "path_not_portable": 1,
    "symlink": 1,
}


@dataclass(frozen=True)
class MiniRepo:
    """A built fixture repository."""

    path: Path
    commit: str


def build_repo(dest: Path, files: dict[bytes, tuple[str, bytes]] | None = None) -> MiniRepo:
    """Create a repository at ``dest`` holding ``files`` (default: corpus-mini)."""
    files = mini_files() if files is None else files
    env = {**os.environ, **FIXED_ENV}

    def git(*args: str, data: bytes | None = None) -> bytes:
        return subprocess.run(
            ["git", "-C", str(dest), *args],
            input=data,
            capture_output=True,
            check=True,
            env=env,
        ).stdout

    dest.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", "main", "--object-format=sha1")
    # Build tree objects directly with mktree: update-index would refuse names
    # such as "bad:name.txt" on Windows (core.protectNTFS), and the point of the
    # fixture is that such names exist in the commit.
    root: dict[bytes, object] = {}
    for path, (mode, content) in sorted(files.items()):
        oid = git("hash-object", "-w", "--stdin", data=content).strip()
        node = root
        *dirs, name = path.split(b"/")
        for part in dirs:
            child = node.setdefault(part, {})
            assert isinstance(child, dict)
            node = child
        node[name] = (mode.encode(), oid)

    def mktree(node: dict[bytes, object]) -> bytes:
        listing = bytearray()
        for name, value in sorted(node.items()):
            if isinstance(value, dict):
                listing += b"040000 tree " + mktree(value) + b"\t" + name + b"\0"
            else:
                assert isinstance(value, tuple)
                mode, oid = value
                listing += mode + b" blob " + oid + b"\t" + name + b"\0"
        return git("mktree", "-z", data=bytes(listing)).strip()

    tree = mktree(root).decode()
    commit = git("commit-tree", tree, "-m", "corpus-mini").strip().decode()
    git("update-ref", "refs/heads/main", commit)
    return MiniRepo(dest, commit)
