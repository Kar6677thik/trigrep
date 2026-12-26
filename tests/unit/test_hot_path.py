"""What a search may import: every module is paid for on every query."""

from __future__ import annotations

import subprocess
import sys

SEARCH_PATH = (
    "import trigrep.entrypoints.cli, trigrep.application.search, trigrep.bootstrap, "
    "trigrep.settings, sys; print(*sys.modules)"
)
BUILD_ONLY = {
    "concurrent.futures",
    "logging",
    "multiprocessing",
    "uuid",
    "trigrep.adapters.disk_index_writer",
    "trigrep.adapters.git_snapshot",
    "trigrep.application.build_index",
    "trigrep.application.verify_index",
}


def test_search_does_not_import_build_code() -> None:
    # -S: a development .pth file may import some of these on its own
    code = f"import sys; sys.path[:0] = {sys.path!r}; {SEARCH_PATH}"
    out = subprocess.run(
        [sys.executable, "-I", "-S", "-c", code], capture_output=True, text=True, check=True
    ).stdout.split()
    assert "trigrep.adapters.mmap_index_reader" in out
    assert BUILD_ONLY.isdisjoint(out)
