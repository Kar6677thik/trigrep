"""Peak memory of a process tree: the gate metric of SPEC 4.4.

The deciding number is the maximum, over the run, of the summed ``Pss`` of the
process and all its descendants, read from ``/proc/<pid>/smaps_rollup`` at 10 Hz.
Linux only; on other platforms the sampler reports ``None``.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

SAMPLE_INTERVAL_S = 0.1


def _children(pid: int) -> list[int]:
    out: list[int] = []
    task_dir = Path(f"/proc/{pid}/task")
    try:
        tids = list(task_dir.iterdir())
    except OSError:
        return out
    for tid in tids:
        try:
            text = (tid / "children").read_text()
        except OSError:
            continue
        out.extend(int(x) for x in text.split())
    return out


def _pss_kb(pid: int) -> int:
    try:
        text = Path(f"/proc/{pid}/smaps_rollup").read_text()
    except OSError:
        return 0
    for line in text.splitlines():
        if line.startswith("Pss:"):
            return int(line.split()[1])
    return 0


def tree_pss_kb(root: int) -> int:
    """Summed PSS (kB) of ``root`` and every descendant right now."""
    total = 0
    stack = [root]
    seen: set[int] = set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        total += _pss_kb(pid)
        stack.extend(_children(pid))
    return total


class TreeMemorySampler:
    """Background thread that tracks the peak tree PSS of a process."""

    def __init__(self, root_pid: int | None = None, interval_s: float = SAMPLE_INTERVAL_S) -> None:
        self._root = root_pid or os.getpid()
        self._interval = interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self.peak_kb: int | None = None if not sys.platform.startswith("linux") else 0
        self.samples = 0

    def _loop(self) -> None:
        while not self._stop.is_set():
            value = tree_pss_kb(self._root)
            self.samples += 1
            if self.peak_kb is not None and value > self.peak_kb:
                self.peak_kb = value
            self._stop.wait(self._interval)

    def __enter__(self) -> TreeMemorySampler:
        if self.peak_kb is not None:
            self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self.peak_kb is not None:
            self._stop.set()
            self._thread.join()
