from __future__ import annotations

from pathlib import Path

import pytest

from trigrep.entrypoints.cli import main
from trigrep.settings import DEFAULT_VERIFY_TIMEOUT_S, Settings


def test_settings_defaults_and_overrides() -> None:
    s = Settings.from_env({})
    assert s.verify_timeout_s == DEFAULT_VERIFY_TIMEOUT_S
    assert s.index is None
    assert s.rg_lock.name == "ripgrep.lock"
    s = Settings.from_env(
        {
            "TRIGREP_VERIFY_TIMEOUT_S": "5",
            "TRIGREP_INDEX": "idx",
            "TRIGREP_RG_PATH": "x/rg",
            "TRIGREP_RG_EXTRA_ARGS": "--no-mmap -j1",
        }
    )
    assert s.verify_timeout_s == 5.0
    assert s.index == Path("idx")
    assert s.rg_path == Path("x/rg")
    assert s.rg_extra_args == ("--no-mmap", "-j1")


@pytest.mark.parametrize(
    "argv",
    [
        ["search", "--index", "x", "-U", "foo"],  # refused flag
        ["search", "--index", "x", "-g", "*.py", "foo"],
        ["search", "--index", "x", "foo", "path"],  # path argument
    ],
)
def test_refused_flags_exit_2(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2


def test_two_patterns_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["search", "--index", "x", "-e", "a", "-e", "b"]) == 2
    assert "exactly one pattern" in capsys.readouterr().err
    assert main(["search", "--index", "x", "-e", "a", "b"]) == 2


def test_missing_index_exit_2(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    assert main(["search", "--index", str(tmp_path / "none"), "foo"]) == 2
    assert "backend" in capsys.readouterr().err
