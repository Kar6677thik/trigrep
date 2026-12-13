"""The pinned ripgrep: reference, baseline, candidate verification and validation.

Every invocation shares one prefix and runs in the exported tree with ripgrep's
configuration variables removed (SPEC 5.2). The executable is identified by its
SHA-256, never by its version string (SPEC 5.1).
"""

from __future__ import annotations

import hashlib
import os
import platform
import subprocess
import sys
import threading
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from trigrep.application.ports import EngineResult
from trigrep.domain.errors import EnginePinError, TrigrepError

COMMON_FLAGS = (
    "--no-config",
    "--no-ignore",
    "--hidden",
    "--color",
    "never",
    "--no-heading",
    "-H",
    "-n",
)
_SCRUBBED_ENV = ("RIPGREP_CONFIG_PATH", "RIPGREP_THREADS")
_HASH_CHUNK = 1 << 20


def platform_triple() -> str:
    """Release-asset triple for this machine."""
    machine = platform.machine().lower()
    if machine not in {"x86_64", "amd64"}:
        raise EnginePinError(f"no pinned ripgrep for architecture {machine}")
    if sys.platform == "win32":
        return "x86_64-pc-windows-msvc"
    if sys.platform.startswith("linux"):
        return "x86_64-unknown-linux-musl"
    raise EnginePinError(f"no pinned ripgrep for platform {sys.platform}")


@dataclass(frozen=True, slots=True)
class RipgrepPin:
    """What ``tools/ripgrep.lock`` pins for this platform."""

    version: str
    archive: str
    archive_sha256: str
    executable: str
    executable_sha256: str

    @classmethod
    def load(cls, lock_path: Path, triple: str | None = None) -> RipgrepPin:
        """Read the lock for ``triple`` (default: this machine)."""
        try:
            data = tomllib.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise EnginePinError(f"cannot read ripgrep lock {lock_path}: {exc}") from exc
        entry = data.get("platform", {}).get(triple or platform_triple())
        if entry is None:
            raise EnginePinError(f"ripgrep lock has no entry for {triple or platform_triple()}")
        return cls(
            version=str(data["version"]),
            archive=str(entry["archive"]),
            archive_sha256=str(entry["archive_sha256"]),
            executable=str(entry["executable"]),
            executable_sha256=str(entry["executable_sha256"]),
        )


def sha256_file(path: Path) -> str:
    """Streaming SHA-256 of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(_HASH_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def check_pin(rg_path: Path, pin: RipgrepPin) -> None:
    """Refuse any executable whose SHA-256 is not the pinned one."""
    try:
        actual = sha256_file(rg_path)
    except OSError as exc:
        raise EnginePinError(f"cannot read ripgrep at {rg_path}: {exc}") from exc
    if actual != pin.executable_sha256:
        raise EnginePinError(
            f"{rg_path} is not the pinned ripgrep {pin.version} (sha256 {actual}); "
            "run `make setup` or set TRIGREP_RG_PATH"
        )


def candidate_spelling(path: str) -> str:
    """How a manifest path is passed to ripgrep so it prints like discovery does."""
    return "." + os.sep + path.replace("/", os.sep)


def communicate_until(
    proc: subprocess.Popen[bytes], stdin: bytes | None, timeout_s: float
) -> tuple[bytes | None, bytes | None, bool]:
    """``communicate`` with a deadline, without polling for the exit.

    ``Popen.wait`` and ``communicate`` with a timeout poll ``waitpid`` with sleeps
    that grow to 50 ms, which rounds every child's run time up to the next poll.
    This waits blocking and enforces the deadline from a timer that kills the
    child. Returns stdout, stderr and whether the deadline killed it.
    """
    fired = threading.Event()

    def kill() -> None:
        fired.set()
        proc.kill()

    timer = threading.Timer(timeout_s, kill)
    timer.daemon = True
    timer.start()
    try:
        stdout, stderr = proc.communicate(stdin)
    finally:
        timer.cancel()
    return stdout, stderr, fired.is_set()


class RipgrepEngine:
    """``SearchEngine`` over one exported tree.

    With ``capture=False`` the child writes straight to this process's stdout and
    stderr, which is what the CLI wants; tests and the gate use ``capture=True``.
    """

    def __init__(
        self,
        rg_path: Path,
        tree_root: Path,
        timeout_s: float,
        *,
        capture: bool,
        extra_args: Sequence[str] = (),
    ) -> None:
        self._rg = str(rg_path)
        self._cwd = tree_root
        self._timeout = timeout_s
        self._capture = capture
        self._extra = tuple(extra_args)
        self._env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED_ENV}

    def _argv(self, flags: Sequence[str], pattern: str, *, ordered: bool) -> list[str]:
        sort = ["--sort", "path"] if ordered else []
        return [self._rg, *COMMON_FLAGS, *sort, *self._extra, *flags, "-e", pattern]

    def _run(self, argv: list[str], stdin: bytes | None) -> EngineResult:
        out = subprocess.PIPE if self._capture else None
        try:
            proc = subprocess.run(
                argv,
                cwd=self._cwd,
                env=self._env,
                input=stdin if stdin is not None else None,
                stdin=subprocess.DEVNULL if stdin is None else None,
                stdout=out,
                stderr=out,
                timeout=self._timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise TrigrepError(f"ripgrep timed out after {self._timeout} s") from exc
        except OSError as exc:
            raise TrigrepError(f"cannot run ripgrep: {exc}") from exc
        return EngineResult(
            exit_code=proc.returncode,
            stdout=proc.stdout or b"",
            stderr=proc.stderr or b"",
        )

    def scan_all(self, flags: Sequence[str], pattern: str, *, ordered: bool) -> EngineResult:
        """Reference (ordered) or baseline (unordered) run over ``.``."""
        return self._run([*self._argv(flags, pattern, ordered=ordered), "."], None)

    def scan_files(
        self, flags: Sequence[str], pattern: str, paths: Sequence[str], *, ordered: bool
    ) -> EngineResult:
        """Verify candidates given as NUL-terminated ``./`` paths on stdin."""
        if not paths:
            raise ValueError("scan_files needs at least one path; use validate()")
        listing = b"".join(candidate_spelling(p).encode("utf-8") + b"\0" for p in paths)
        return self._run([*self._argv(flags, pattern, ordered=ordered), "--in0=-"], listing)

    def validate(self, flags: Sequence[str], pattern: str) -> EngineResult:
        """Run over an empty stdin so compile errors surface with ripgrep's text."""
        return self._run([*self._argv(flags, pattern, ordered=False), "-"], b"")
