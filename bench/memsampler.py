"""Peak memory of a process tree: the gate metric of SPEC 4.4.

The deciding number is the maximum, over the run, of the summed ``Pss`` of the
process and all its descendants, read from ``/proc/<pid>/smaps_rollup`` at 10 Hz.
Linux only; on other platforms the sampler reports ``None``.
"""

from __future__ import annotations

import os
import sys
import threading
import time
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


def tree_pss(root: int) -> dict[int, int]:
    """PSS (kB) of ``root`` and of every descendant right now, by pid."""
    out: dict[int, int] = {}
    stack = [root]
    while stack:
        pid = stack.pop()
        if pid in out:
            continue
        out[pid] = _pss_kb(pid)
        stack.extend(_children(pid))
    return out


def tree_pss_kb(root: int) -> int:
    """Summed PSS (kB) of ``root`` and every descendant right now."""
    return sum(tree_pss(root).values())


def _comm(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        return "?"


class TreeMemorySampler:
    """Background thread that tracks the peak tree PSS of a process."""

    def __init__(self, root_pid: int | None = None, interval_s: float = SAMPLE_INTERVAL_S) -> None:
        self._root = root_pid or os.getpid()
        self._interval = interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self.peak_kb: int | None = None if not sys.platform.startswith("linux") else 0
        self.samples = 0
        self.peak_at_s: float | None = None
        self.peak_breakdown: list[dict[str, object]] = []
        self.trace: list[tuple[float, int]] = []  # one point per second, for diagnostics
        self._t0 = time.monotonic()

    def _loop(self) -> None:
        while not self._stop.is_set():
            by_pid = tree_pss(self._root)
            value = sum(by_pid.values())
            now = time.monotonic() - self._t0
            self.samples += 1
            if not self.trace or now - self.trace[-1][0] >= 1.0:
                self.trace.append((round(now, 1), value))
            if self.peak_kb is not None and value > self.peak_kb:
                self.peak_kb = value
                self.peak_at_s = now
                self.peak_breakdown = [
                    {"pid": pid, "comm": _comm(pid), "pss_kb": kb, "root": pid == self._root}
                    for pid, kb in sorted(by_pid.items(), key=lambda kv: -kv[1])
                ]
            self._stop.wait(self._interval)

    def __enter__(self) -> TreeMemorySampler:
        if self.peak_kb is not None:
            self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self.peak_kb is not None:
            self._stop.set()
            self._thread.join()
