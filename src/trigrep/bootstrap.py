"""Composition root: the only module that constructs concrete adapters.

Build and verify code is imported inside the functions that wire it, because
every import at module level is paid again by every ``trigrep search``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from trigrep import __version__
from trigrep.adapters.mmap_index_reader import MmapIndexReader
from trigrep.adapters.ripgrep import RipgrepEngine, RipgrepPin, check_pin
from trigrep.adapters.snapshot_dir import SnapshotDir
from trigrep.application.search import Search
from trigrep.domain.errors import TrustError, UsageError
from trigrep.domain.grams.registry import SUPPORTED_BACKENDS, scheme_from_params
from trigrep.settings import Settings

if TYPE_CHECKING:
    from trigrep.adapters.disk_index_writer import BuildCaps
    from trigrep.application.build_index import BuildIndex
    from trigrep.application.verify_index import VerifyIndex


def checked_engine(settings: Settings, tree_root: Path, *, capture: bool) -> RipgrepEngine:
    """The pinned ripgrep, after its executable hash has been checked."""
    check_pin(settings.rg_path, RipgrepPin.load(settings.rg_lock))
    return RipgrepEngine(
        settings.rg_path,
        tree_root,
        settings.verify_timeout_s,
        capture=capture,
        extra_args=settings.rg_extra_args,
    )


def pick_backend(store: SnapshotDir, backend: str | None) -> str:
    """The requested backend, or the only one present."""
    if backend is not None:
        return backend
    present = [b for b in SUPPORTED_BACKENDS if (store.backend_dir(b) / "meta.json").is_file()]
    if len(present) != 1:
        raise UsageError(f"--backend is required; this index has {present or 'no backend'}")
    return present[0]


def build_use_case(
    repo: Path, out: Path, workers: int, caps: BuildCaps | None = None
) -> tuple[BuildIndex, SnapshotDir]:
    """Wire ``trigrep index``."""
    from trigrep.adapters.disk_index_writer import DiskPostingBuilder  # noqa: PLC0415
    from trigrep.adapters.git_snapshot import GitSnapshotSource  # noqa: PLC0415
    from trigrep.application.build_index import BuildIndex  # noqa: PLC0415
    from trigrep.application.verify_index import VerifyIndex  # noqa: PLC0415

    store = SnapshotDir(out)
    builder = DiskPostingBuilder(store.tree().root, workers, caps)
    verifier = VerifyIndex(store, lambda b: MmapIndexReader(store, b))
    use_case = BuildIndex(GitSnapshotSource(repo), store, builder, verifier, __version__)
    return use_case, store


def search_use_case(
    index: Path,
    backend: str | None,
    settings: Settings,
    *,
    capture: bool,
    timings: dict[str, float] | None = None,
) -> tuple[Search, MmapIndexReader]:
    """Wire ``trigrep search``; the scheme comes only from the stored parameters."""
    t0 = time.perf_counter()
    store = SnapshotDir(index)
    name = pick_backend(store, backend)
    reader = MmapIndexReader(store, name)
    try:
        scheme = scheme_from_params(
            str(reader.meta.get("backend")), dict(reader.meta.get("backend_params") or {})
        )
        t1 = time.perf_counter()
        engine = checked_engine(settings, store.tree().root, capture=capture)
        if timings is not None:
            timings["open_s"] = t1 - t0
            timings["pin_check_s"] = time.perf_counter() - t1
        return Search(reader, engine, scheme, store.tree()), reader
    except BaseException:
        reader.close()
        raise


def verify_use_case(index: Path) -> tuple[VerifyIndex, SnapshotDir]:
    """Wire ``trigrep verify``."""
    from trigrep.application.verify_index import VerifyIndex  # noqa: PLC0415

    store = SnapshotDir(index)
    return VerifyIndex(store, lambda b: MmapIndexReader(store, b)), store


def load_seal_record(path: Path) -> dict[str, Any]:
    """Read a seal record kept outside the index."""
    try:
        record = json.loads(path.read_bytes())
    except (OSError, json.JSONDecodeError) as exc:
        raise TrustError(f"cannot read seal record {path}: {exc}") from exc
    if not isinstance(record, dict):
        raise TrustError(f"seal record {path} is not an object")
    return record
