"""Fetch a pinned corpus commit into corpora/<name>.git (bare, depth 1).

Fails if the fetched commit is not exactly the pinned SHA.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GIT_TIMEOUT_S = 3600


@dataclass(frozen=True)
class Corpus:
    """A pinned repository snapshot."""

    name: str
    url: str
    tag: str
    commit: str
    licence: str
    pilot: bool = False  # sized for a milestone, not benchmarked: skipped by --all


CORPORA = {
    "cpython": Corpus(
        "cpython",
        "https://github.com/python/cpython.git",
        "v3.14.0",
        "ebf955df7a89ed0c7968f79faec1de49f61ed7cb",
        "PSF-2.0",
    ),
    "kubernetes": Corpus(
        "kubernetes",
        "https://github.com/kubernetes/kubernetes.git",
        "v1.34.0",
        "f28b4c9efbca5c5c0af716d9f2d5702667ee8a45",
        "Apache-2.0",
    ),
    "linux": Corpus(
        "linux",
        "https://github.com/torvalds/linux.git",
        "v7.4",
        "87b69755cfd30f028f8f8822a7f1ea88036f7d88",
        "GPL-2.0-only WITH Linux-syscall-note",
        pilot=True,
    ),
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT_S,
    ).stdout.strip()


def fetch(corpus: Corpus, dest_root: Path) -> Path:
    """Fetch the pinned commit; reuse an existing bare repo that already has it."""
    repo = dest_root / f"{corpus.name}.git"
    if not repo.exists():
        repo.mkdir(parents=True)
        _git(repo, "init", "--bare", "-q")
    try:
        if _git(repo, "rev-parse", "--verify", f"{corpus.commit}^{{commit}}") == corpus.commit:
            return repo
    except subprocess.CalledProcessError:
        pass
    _git(repo, "fetch", "--depth", "1", "--no-tags", corpus.url, corpus.commit)
    got = _git(repo, "rev-parse", "FETCH_HEAD")
    if got != corpus.commit:
        raise SystemExit(f"{corpus.name}: fetched {got}, pinned {corpus.commit}")
    _git(repo, "update-ref", "refs/heads/pinned", corpus.commit)
    return repo


def main() -> int:
    """CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("names", nargs="*", help=f"any of {', '.join(CORPORA)}")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--print-commit", metavar="NAME", choices=list(CORPORA))
    parser.add_argument("--dest", type=Path, default=ROOT / "corpora")
    args = parser.parse_args()
    if args.print_commit:
        print(CORPORA[args.print_commit].commit)
        return 0
    names = [n for n, c in CORPORA.items() if not c.pilot] if args.all else args.names
    if not names or any(n not in CORPORA for n in names):
        parser.error(f"name corpora from {list(CORPORA)} or pass --all")
    for name in names:
        repo = fetch(CORPORA[name], args.dest)
        print(f"{name}: {CORPORA[name].commit} in {repo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
