"""The CLI end to end: index, search, verify, with ripgrep-style exit codes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.fixtures.corpus_mini import MiniRepo
from trigrep.adapters.fs_tree import make_writable
from trigrep.entrypoints.cli import main


def test_index_search_verify(
    mini_repo: MiniRepo, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    snap, seal = tmp_path / "snap", tmp_path / "seals" / "mini-trigram.json"
    argv = ["index", "--repo", str(mini_repo.path), "--commit", mini_repo.commit]
    argv += ["--out", str(snap), "--backend", "trigram", "--seal-out", str(seal), "--workers", "1"]
    assert main(argv) == 0
    record = json.loads(seal.read_bytes())
    assert record["commit"] == mini_repo.commit
    assert record["backend_params"] == {"len": 3, "key": "be24"}
    capfd.readouterr()

    assert main(["search", "--index", str(snap), "-F", "needle_deep"]) == 0
    out = capfd.readouterr().out
    assert "needle_deep" in out
    assert "file.txt:1:" in out

    assert main(["search", "--index", str(snap), "-F", "absent_zzqq"]) == 1
    assert main(["search", "--index", str(snap), "a(b"]) == 2
    assert "regex parse error" in capfd.readouterr().err

    assert (
        main(["verify", "--index", str(snap), "--backend", "trigram", "--expect", str(seal)]) == 0
    )
    assert "trusted verification passed" in capfd.readouterr().err
    assert main(["verify", "--index", str(snap), "--backend", "trigram"]) == 0
    assert "DIAGNOSTIC ONLY" in capfd.readouterr().err

    (snap / "trigram" / "SEAL").write_text("0" * 64)
    assert main(["verify", "--index", str(snap), "--backend", "trigram"]) == 2
    make_writable(snap / "tree")
