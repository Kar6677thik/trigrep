"""Configuration: one frozen dataclass read from ``TRIGREP_*`` environment variables.

The runtime uses the standard library only (ADR-0003); this module is the single
place configuration is read, and every default is named here.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DEFAULT_VERIFY_TIMEOUT_S = 60.0
DEFAULT_WORKERS = 3
DEFAULT_LOG_LEVEL = "WARNING"


def _project_root() -> Path:
    # src/trigrep/settings.py -> repository root, for an editable install.
    return Path(__file__).resolve().parents[2]


def default_rg_path() -> Path:
    """``tools/bin/rg`` as installed by ``make setup``."""
    exe = "rg.exe" if sys.platform == "win32" else "rg"
    return _project_root() / "tools" / "bin" / exe


def default_rg_lock() -> Path:
    """The committed ``tools/ripgrep.lock``."""
    return _project_root() / "tools" / "ripgrep.lock"


@dataclass(frozen=True, slots=True)
class Settings:
    """Everything configurable, with defaults."""

    rg_path: Path
    rg_lock: Path
    verify_timeout_s: float = DEFAULT_VERIFY_TIMEOUT_S
    index: Path | None = None
    log_level: str = DEFAULT_LOG_LEVEL
    rg_extra_args: tuple[str, ...] = ()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """Read ``TRIGREP_*`` variables; unset or empty means the default."""
        env = os.environ if env is None else env

        def get(name: str) -> str | None:
            value = env.get(f"TRIGREP_{name}", "").strip()
            return value or None

        timeout = get("VERIFY_TIMEOUT_S")
        index = get("INDEX")
        extra = get("RG_EXTRA_ARGS")
        return cls(
            rg_path=Path(get("RG_PATH") or default_rg_path()),
            rg_lock=Path(get("RG_LOCK") or default_rg_lock()),
            verify_timeout_s=float(timeout) if timeout else DEFAULT_VERIFY_TIMEOUT_S,
            index=Path(index) if index else None,
            log_level=get("LOG_LEVEL") or DEFAULT_LOG_LEVEL,
            rg_extra_args=tuple(extra.split()) if extra else (),
        )
