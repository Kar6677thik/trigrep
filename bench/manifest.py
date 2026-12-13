"""Hardware and software manifest written next to every result (AGENTS.md section 7)."""

from __future__ import annotations

import os
import platform
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _cmd(*argv: str) -> str:
    try:
        return subprocess.run(
            list(argv), capture_output=True, text=True, timeout=30, check=False
        ).stdout.strip()
    except OSError:
        return ""


def cpu_model() -> str:
    """CPU model name from /proc/cpuinfo, or the platform string elsewhere."""
    for line in _read("/proc/cpuinfo").splitlines():
        if line.startswith("model name"):
            return line.split(":", 1)[1].strip()
    return platform.processor()


def mem_total_kb() -> int | None:
    """Total RAM from /proc/meminfo."""
    for line in _read("/proc/meminfo").splitlines():
        if line.startswith("MemTotal:"):
            return int(line.split()[1])
    return None


def utc_stamp() -> str:
    """Timestamp used for result directory names."""
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def manifest(host_label: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Everything needed to say where and how a number was produced."""
    from trigrep.adapters.ripgrep import RipgrepPin, sha256_file  # noqa: PLC0415
    from trigrep.settings import Settings  # noqa: PLC0415

    settings = Settings.from_env()
    rg_sha = sha256_file(settings.rg_path) if settings.rg_path.is_file() else None
    head = _cmd("git", "-C", str(ROOT), "rev-parse", "HEAD")
    if not head:
        msg = "results must trace to a commit: run from a git checkout with HEAD set"
        raise RuntimeError(msg)
    tracked = ("src", "scripts", "bench", "tools", "pyproject.toml", "uv.lock")
    dirty = _cmd("git", "-C", str(ROOT), "status", "--porcelain", "--", *tracked)
    data: dict[str, Any] = {
        "host_label": host_label,
        "utc": utc_stamp(),
        "cpu": cpu_model(),
        "cpu_count": os.cpu_count(),
        "mem_total_kb": mem_total_kb(),
        "os": platform.platform(),
        "kernel": platform.release(),
        "python": sys.version,
        "git": _cmd("git", "--version"),
        "trigrep_head": head,
        "trigrep_dirty": bool(dirty),
        "ripgrep_version": RipgrepPin.load(settings.rg_lock).version,
        "ripgrep_executable_sha256": rg_sha,
        "storage": _cmd("lsblk", "-d", "-o", "NAME,ROTA,MODEL,SIZE")
        if sys.platform != "win32"
        else "",
        "governor": _read("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor").strip(),
    }
    if extra:
        data.update(extra)
    return data
