"""Waiting for a child exits when the child does, and still enforces a deadline."""

from __future__ import annotations

import subprocess
import sys
import time

import pytest

from trigrep.adapters.ripgrep import communicate_until

CHILD_SLEEP = "import time; time.sleep({})"


def _child(seconds: float) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-c", CHILD_SLEEP.format(seconds)], stdin=subprocess.DEVNULL
    )


def test_wait_does_not_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    # Popen.wait(timeout=...) sleeps between waitpid polls (up to 50 ms each),
    # which rounds every measured launch up to the next poll
    def no_sleep(_: float) -> None:
        msg = "polled"
        raise AssertionError(msg)

    proc = _child(0.2)
    monkeypatch.setattr(time, "sleep", no_sleep)
    out, err, timed_out = communicate_until(proc, None, 60)
    assert (out, err, timed_out) == (None, None, False)
    assert proc.returncode == 0


def test_the_old_timed_wait_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[float] = []
    real = time.sleep

    def counting(s: float) -> None:
        calls.append(s)
        real(s)

    proc = _child(0.2)
    monkeypatch.setattr(time, "sleep", counting)
    proc.wait(timeout=60)
    # POSIX before 3.14 polls; Windows waits on the process handle
    if sys.platform != "win32" and sys.version_info < (3, 14):
        assert calls, "expected the timed wait to sleep between polls"


def test_pipes_and_input_round_trip() -> None:
    proc = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read().upper())"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert communicate_until(proc, b"abc", 60) == (b"ABC", b"", False)


def test_deadline_kills_the_child() -> None:
    proc = _child(60)
    t0 = time.monotonic()
    _, _, timed_out = communicate_until(proc, None, 0.3)
    assert timed_out
    assert proc.returncode != 0
    assert time.monotonic() - t0 < 30
