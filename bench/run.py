r"""Timed benchmark runner (SPEC 6.4-6.6): blocks, warm and cold cache states, spooling.

A block is one query and one repetition: every system once, in an order shuffled
with the run seed. The timer runs from spawning the child to its exit. Output
goes to spool files capped at 64 MiB, and is normalised and hashed only after
the timer stops. Every sample's exit code and sorted-record digest must equal
the baseline's; one mismatch voids the run.

The session is trusted: each backend is verified against its committed seal
record before and after (ADR-0002).

    python bench/run.py --experiment experiments/warm_latency.toml --corpus cpython \\
        --index /var/tmp/trigrep/indexes/cpython --host-label instabox-vm --run 1
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from bench.clock import CoarseClockError, require_fine_clock
from bench.manifest import host_load, manifest, utc_stamp
from trigrep.adapters.fs_tree import make_writable
from trigrep.adapters.ripgrep import COMMON_FLAGS, communicate_until
from trigrep.bootstrap import build_use_case, checked_engine, load_seal_record, verify_use_case
from trigrep.domain.grams.registry import build_scheme
from trigrep.settings import Settings

SPOOL_CAP_BYTES = 64 << 20
LAUNCH_TIMEOUT_S = 600
CONTROL_PER_STRATUM = 3
STDERR_HEAD = 300  # bytes of a failing launch's stderr kept for diagnosis
PROBE_TREE_FILES = 5
SCRUBBED_ENV = ("RIPGREP_CONFIG_PATH", "RIPGREP_THREADS")
CONTROL_EXTRA = ("--no-mmap", "-j1")
BACKENDS = ("trigram", "sparse")


class RunVoided(Exception):  # noqa: N818 - a run outcome, not a programming error
    """A sample disagreed with the baseline or overflowed its spool: the run is void."""


@dataclass(frozen=True)
class Experiment:
    """One ``experiments/*.toml`` file."""

    name: str
    cache: str  # "warm" or "cold"
    seed: int
    systems: tuple[str, ...]
    queries: str  # "all", "cold_ids" or "control"
    warmups: int = 2
    samples: int = 5
    repetitions: int = 1
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> Experiment:
        """Parse and check an experiment file."""
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        exp = cls(
            name=data["name"],
            cache=data["cache"],
            seed=int(data["seed"]),
            systems=tuple(data["systems"]),
            queries=data["queries"],
            warmups=int(data.get("warmups", 2)),
            samples=int(data.get("samples", 5)),
            repetitions=int(data.get("repetitions", 1)),
            raw=data,
        )
        if exp.cache not in {"warm", "cold"}:
            msg = f"cache must be warm or cold, not {exp.cache!r}"
            raise ValueError(msg)
        unknown = [s for s in exp.systems if s not in SYSTEMS]
        if unknown:
            msg = f"unknown systems {unknown}; known: {sorted(SYSTEMS)}"
            raise ValueError(msg)
        return exp


@dataclass(frozen=True)
class Launch:
    """A command line, its working directory and environment."""

    argv: list[str]
    cwd: Path
    env: dict[str, str]


def base_env() -> dict[str, str]:
    """The environment of every launch: ripgrep's config variables removed."""
    env = {k: v for k, v in os.environ.items() if k not in SCRUBBED_ENV}
    env.pop("TRIGREP_RG_EXTRA_ARGS", None)
    return env


def trigrep_argv() -> list[str]:
    """The installed ``trigrep`` console script next to this interpreter."""
    script = Path(sys.executable).with_name("trigrep")
    return [str(script)] if script.is_file() else [sys.executable, "-m", "trigrep.entrypoints.cli"]


def _rg(extra: Sequence[str] = ()) -> Callable[[Path, Settings, dict[str, Any]], Launch]:
    def make(index: Path, settings: Settings, row: dict[str, Any]) -> Launch:
        argv = [str(settings.rg_path), *COMMON_FLAGS, *extra, *row["flags"]]
        return Launch([*argv, "-e", row["pattern"], "."], index / "tree", base_env())

    return make


def _trigrep(
    backend: str, *, force_scan: bool = False, child_extra: Sequence[str] = ()
) -> Callable[[Path, Settings, dict[str, Any]], Launch]:
    def make(index: Path, settings: Settings, row: dict[str, Any]) -> Launch:
        del settings
        argv = [*trigrep_argv(), "search", "--index", str(index), "--backend", backend]
        argv += ["--unordered", *(["--force-scan"] if force_scan else []), *row["flags"]]
        env = base_env()
        if child_extra:
            env["TRIGREP_RG_EXTRA_ARGS"] = " ".join(child_extra)
        return Launch([*argv, "-e", row["pattern"]], index / "tree", env)

    return make


SYSTEMS: dict[str, Callable[[Path, Settings, dict[str, Any]], Launch]] = {
    "rg": _rg(),
    "trigrep[trigram]": _trigrep("trigram"),
    "trigrep[sparse]": _trigrep("sparse"),
    # wrapper_control settings (SPEC 6.6)
    "C1": _rg(),
    "C2": _trigrep("trigram", force_scan=True),
    "C3": _rg(CONTROL_EXTRA),
    "C4": _trigrep("trigram", child_extra=CONTROL_EXTRA),
}
BASELINES = {"rg", "C1"}


def sorted_digest(data: bytes) -> str:
    """SHA-256 of the LF-separated records sorted byte-wise (SPEC 5.3)."""
    return hashlib.sha256(b"\n".join(sorted(data.split(b"\n")))).hexdigest()


def first_per_stratum(rows: Sequence[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    """The first ``n`` rows of each stratum, in order."""
    taken: dict[str, int] = {}
    out = []
    for r in rows:
        if taken.get(r["stratum"], 0) < n:
            taken[r["stratum"]] = taken.get(r["stratum"], 0) + 1
            out.append(r)
    return out


def select_rows(
    rows: list[dict[str, Any]], how: str, cold_ids: Sequence[str]
) -> list[dict[str, Any]]:
    """The queries an experiment runs, in workload order."""
    if how == "all":
        return rows
    if how == "cold_ids":
        wanted = set(cold_ids)
        return [r for r in rows if r["id"] in wanted]
    if how == "control":
        return first_per_stratum(rows, CONTROL_PER_STRATUM)
    msg = f"queries must be all, cold_ids or control, not {how!r}"
    raise ValueError(msg)


def block_order(
    seed: int, run: int, corpus: str, qid: str, rep: int, systems: Sequence[str]
) -> list[str]:
    """The seeded system order of one block."""
    order = list(systems)
    random.Random(f"{seed}:{run}:{corpus}:{qid}:{rep}").shuffle(order)
    return order


def _cap_output() -> None:  # pragma: no cover - runs in the child
    if sys.platform == "win32":
        return
    import resource  # noqa: PLC0415 - POSIX only

    resource.setrlimit(resource.RLIMIT_FSIZE, (SPOOL_CAP_BYTES, SPOOL_CAP_BYTES))


@dataclass
class Spool:
    """Two files on tmpfs that every launch writes to, truncated each time."""

    root: Path

    def __post_init__(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)

    def time(self, launch: Launch) -> tuple[int, int, bytes, bytes]:
        """Wall nanoseconds, exit code, stdout and stderr of one timed launch."""
        out_path, err_path = self.root / "stdout", self.root / "stderr"
        with out_path.open("wb") as out, err_path.open("wb") as err:
            t0 = time.perf_counter_ns()
            proc = subprocess.Popen(
                launch.argv,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                cwd=launch.cwd,
                env=launch.env,
                preexec_fn=_cap_output if os.name == "posix" else None,  # noqa: PLW1509
            )
            # a blocking wait: a wait with a timeout polls with sleeps up to 50 ms
            _, _, timed_out = communicate_until(proc, None, LAUNCH_TIMEOUT_S)
            wall = time.perf_counter_ns() - t0
            code = proc.returncode
        if timed_out:
            msg = f"launch timed out after {LAUNCH_TIMEOUT_S} s: {launch.argv[:3]}"
            raise RunVoided(msg)
        stdout, stderr = out_path.read_bytes(), err_path.read_bytes()
        if len(stdout) >= SPOOL_CAP_BYTES or len(stderr) >= SPOOL_CAP_BYTES or code == -25:
            msg = f"spool overflow on {launch.argv[:3]}"
            raise RunVoided(msg)
        return wall, code, stdout, stderr


# --- cold-state helpers (Linux) -------------------------------------------------


def meminfo_cached_kb() -> int | None:
    """``Cached`` from /proc/meminfo."""
    for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        if line.startswith("Cached:"):
            return int(line.split()[1])
    return None


def sectors_read() -> int:
    """Sectors read on whole disks (those under /sys/block, less virtual devices)."""
    disks = {
        d.name
        for d in Path("/sys/block").iterdir()
        if not d.name.startswith(("loop", "ram", "zram", "dm-", "sr", "md"))
    }
    total = 0
    for line in Path("/proc/diskstats").read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if parts[2] in disks:
            total += int(parts[5])  # sectors read
    return total


def drop_caches() -> int:
    """``sync`` and drop the page cache through the one privileged helper.

    Under ``sudo -n``, or directly when the runner is already root (a container).
    """
    if sys.platform == "win32":
        return 1
    helper = ROOT / "scripts" / "drop_caches.sh"
    prefix = [] if os.geteuid() == 0 else ["sudo", "-n"]
    return subprocess.run([*prefix, "sh", str(helper)], check=False).returncode


def resident_pages(paths: Sequence[Path]) -> int | None:
    """Pages of ``paths`` resident in the page cache, from ``mincore(2)``; ``None`` off Linux.

    The same check as util-linux ``fincore``, done through libc so that the shared
    host needs no extra package. Mapping a file does not read it.
    """
    if sys.platform != "linux":
        return None
    import ctypes  # noqa: PLC0415
    import ctypes.util  # noqa: PLC0415
    import mmap  # noqa: PLC0415

    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_long,
    ]
    libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_ubyte)]
    libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    page = os.sysconf("SC_PAGE_SIZE")
    failed = ctypes.c_void_p(-1).value
    total = 0
    for path in paths:
        size = path.stat().st_size
        if size == 0:
            continue
        with path.open("rb") as fh:
            addr = libc.mmap(None, size, mmap.PROT_READ, mmap.MAP_SHARED, fh.fileno(), 0)
        if addr in (None, failed):
            return None
        try:
            vec = (ctypes.c_ubyte * ((size + page - 1) // page))()
            if libc.mincore(addr, size, vec) != 0:
                return None
            total += sum(b & 1 for b in vec)
        finally:
            libc.munmap(addr, size)
    return total


def residency_probe(index: Path, backends: Sequence[str]) -> list[Path]:
    """``lookup.bin`` of each backend and five fixed tree files spread over the manifest."""
    paths = [index / b / "lookup.bin" for b in backends if (index / b / "lookup.bin").exists()]
    from trigrep.adapters.mmap_index_reader import MmapIndexReader  # noqa: PLC0415
    from trigrep.adapters.snapshot_dir import SnapshotDir  # noqa: PLC0415

    store = SnapshotDir(index)
    with MmapIndexReader(store, backends[0]) as reader:
        step = max(1, reader.n_files // PROBE_TREE_FILES)
        picks = range(0, reader.n_files, step)[:PROBE_TREE_FILES]
        paths.extend(index / "tree" / reader.file(i).path for i in picks)
    return paths


def build_warmup_index(out: Path, backends: Sequence[str]) -> Path:
    """corpus-mini indexed with every backend, for the cold-state warm-up launch (SPEC 6.4)."""
    from tests.fixtures.corpus_mini import build_repo  # noqa: PLC0415

    repo = build_repo(out / "repo")
    snap = out / "snap"
    for backend in backends:
        use_case, _ = build_use_case(repo.path, snap, workers=1)
        use_case.run(repo.commit, build_scheme(backend))
    return snap


# --- the run ----------------------------------------------------------------------


@dataclass
class Runner:
    """Executes the blocks of one experiment on one corpus."""

    exp: Experiment
    corpus: str
    index: Path
    run: int
    settings: Settings
    spool: Spool
    warmup_index: Path | None = None
    probe: list[Path] = field(default_factory=list)
    voided_blocks: int = 0

    def blocks(self, rows: Sequence[dict[str, Any]]) -> Iterator[tuple[dict[str, Any], int]]:
        """Repetition-major: every query once, then again."""
        for rep in range(self.exp.repetitions):
            for row in rows:
                yield row, rep

    def warm_block(self, row: dict[str, Any], rep: int, block: int) -> list[dict[str, Any]]:
        """Each system in seeded order: discarded warm-ups, then the timed samples."""
        order = block_order(self.exp.seed, self.run, self.corpus, row["id"], rep, self.exp.systems)
        out = []
        for position, system in enumerate(order):
            launch = SYSTEMS[system](self.index, self.settings, row)
            for _ in range(self.exp.warmups):
                self.spool.time(launch)
            for sample in range(self.exp.samples):
                wall, code, stdout, stderr = self.spool.time(launch)
                out.append(
                    self._sample(
                        row, rep, block, system, position, sample, wall, code, stdout, stderr
                    )
                )
        return out

    def cold_block(self, row: dict[str, Any], rep: int, block: int) -> list[dict[str, Any]] | None:
        """One cold block, or ``None`` if a reset failed and the block must be repeated."""
        if self.warmup_index is None:
            msg = "cold blocks need the corpus-mini warm-up index"
            raise RuntimeError(msg)
        order = block_order(self.exp.seed, self.run, self.corpus, row["id"], rep, self.exp.systems)
        warm_row = {"pattern": "needle_deep", "flags": ["-F"]}
        out = []
        for position, system in enumerate(order):
            helper_exit = drop_caches()
            warm = SYSTEMS[system](self.warmup_index, self.settings, warm_row)
            self.spool.time(warm)
            resident = resident_pages(self.probe)
            if helper_exit != 0 or (resident is not None and resident > 0):
                self.voided_blocks += 1
                sys.stderr.write(
                    f"reset failed (helper {helper_exit}, resident {resident}); repeating block\n"
                )
                return None
            cached, sectors = meminfo_cached_kb(), sectors_read()
            launch = SYSTEMS[system](self.index, self.settings, row)
            wall, code, stdout, stderr = self.spool.time(launch)
            sample = self._sample(row, rep, block, system, position, 0, wall, code, stdout, stderr)
            sample.update(
                {
                    "cached_kb_before": cached,
                    "sectors_read": sectors_read() - sectors,
                    "helper_exit": helper_exit,
                    "resident_pages_after_warmup": resident,
                }
            )
            out.append(sample)
        return out

    def _sample(
        self,
        row: dict[str, Any],
        rep: int,
        block: int,
        system: str,
        position: int,
        sample: int,
        wall: int,
        code: int,
        stdout: bytes,
        stderr: bytes,
    ) -> dict[str, Any]:
        return {
            "experiment": self.exp.name,
            "run": self.run,
            "corpus": self.corpus,
            "id": row["id"],
            "stratum": row["stratum"],
            "half": row.get("half"),
            "bin": row.get("bin"),
            "rep": rep,
            "block": block,
            "system": system,
            "position": position,
            "sample": sample,
            "wall_ns": wall,
            "exit": code,
            "stdout_bytes": len(stdout),
            "stdout_sorted_sha256": sorted_digest(stdout),
            "stderr_sha256": hashlib.sha256(stderr).hexdigest() if code == 2 else None,
            "stderr_head": stderr[:STDERR_HEAD].decode("utf-8", "replace") if code >= 2 else None,
        }


def check_block(samples: Sequence[dict[str, Any]]) -> None:
    """Every sample agrees with the block's baseline on exit code and records."""
    base = [s for s in samples if s["system"] in BASELINES]
    if not base:
        return
    want = {(s["exit"], s["stdout_sorted_sha256"], s["stderr_sha256"]) for s in base}
    if len(want) != 1:
        msg = f"baseline disagrees with itself on {base[0]['id']}"
        raise RunVoided(msg)
    for s in samples:
        if (s["exit"], s["stdout_sorted_sha256"], s["stderr_sha256"]) not in want:
            msg = (
                f"{s['system']} differs from the baseline on {s['id']} "
                f"(exit {s['exit']}, stderr {s.get('stderr_head')!r})"
            )
            raise RunVoided(msg)


COLD_ATTEMPTS = 3


def _cold_with_retries(
    runner: Runner, row: dict[str, Any], rep: int, block: int
) -> list[dict[str, Any]]:
    """A failed reset voids the whole block, which is repeated (SPEC 6.4)."""
    for _ in range(COLD_ATTEMPTS):
        got = runner.cold_block(row, rep, block)
        if got is not None:
            return got
    msg = f"{COLD_ATTEMPTS} failed resets in a row"
    raise RunVoided(msg)


def require_pinned(settings: Settings, index: Path) -> None:
    """Refuse to time anything but the pinned ripgrep executable (SPEC 5.1)."""
    checked_engine(settings, index / "tree", capture=True)


def trusted_verify(
    index: Path, corpus: str, seal_dir: Path, backends: Sequence[str]
) -> dict[str, Any]:
    """Verify each backend against its seal record; raises on any failure."""
    use_case, _ = verify_use_case(index)
    out = {}
    for backend in backends:
        t0 = time.perf_counter()
        report = use_case.verify_backend(
            backend, load_seal_record(seal_dir / f"{corpus}-{backend}.json")
        )
        out[backend] = {"seconds": time.perf_counter() - t0, "files": report.files_checked}
    return out


def main() -> int:  # noqa: PLR0915 - straight-line driver
    """CLI."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--experiment", type=Path, required=True)
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--host-label", required=True)
    parser.add_argument("--run", type=int, default=1)
    parser.add_argument("--seal-dir", type=Path, default=ROOT / "results" / "seals")
    parser.add_argument("--spool", type=Path, default=Path("/dev/shm/trigrep-spool"))  # noqa: S108 - tmpfs by design (SPEC 6.5)
    parser.add_argument("--limit", type=int, help="first N blocks only (smoke runs)")
    parser.add_argument(
        "--per-stratum", type=int, help="pilot: only the first N selected queries of each stratum"
    )
    parser.add_argument("--label", default="", help="suffix for the result directory, e.g. pilot")
    args = parser.parse_args()
    # every launch runs with cwd = <index>/tree, so a relative --index would not resolve there
    args.index = args.index.resolve()
    args.seal_dir = args.seal_dir.resolve()

    exp = Experiment.load(args.experiment)
    settings = Settings.from_env()
    require_pinned(settings, args.index)
    require_fine_clock()
    rows = [
        json.loads(x)
        for x in (ROOT / "workloads" / "A" / f"{args.corpus}.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    cold_ids = json.loads((ROOT / "workloads" / "A" / "cold_ids.json").read_text(encoding="utf-8"))[
        args.corpus
    ]
    chosen = select_rows(rows, exp.queries, cold_ids)
    if args.per_stratum is not None:
        chosen = first_per_stratum(chosen, args.per_stratum)
    backends = [b for b in BACKENDS if any(b in s for s in exp.systems)] or ["trigram"]
    if any(s.startswith("C") for s in exp.systems):
        backends = ["trigram"]

    stamp = utc_stamp()
    suffix = f"-{args.label}" if args.label else ""
    out = ROOT / "results" / exp.name / f"{stamp}-{args.corpus}-run{args.run}{suffix}"
    out.mkdir(parents=True)
    shutil.copy(args.experiment, out / "experiment.toml")
    (out / "command.txt").write_text(" ".join(["python", *sys.argv]) + "\n", encoding="utf-8")
    seals = {b: load_seal_record(args.seal_dir / f"{args.corpus}-{b}.json") for b in backends}
    (out / "manifest.json").write_text(
        json.dumps(manifest(args.host_label, {"seal_records": seals, "seed": exp.seed}), indent=2)
        + "\n",
        encoding="utf-8",
    )

    before = trusted_verify(args.index, args.corpus, args.seal_dir, backends)
    runner = Runner(exp, args.corpus, args.index, args.run, settings, Spool(args.spool))
    tmp_warm: Path | None = None
    if exp.cache == "cold":
        tmp_warm = args.index.parent / f".warmup-{args.corpus}"  # same disk as the index
        shutil.rmtree(tmp_warm, ignore_errors=True)
        runner.warmup_index = build_warmup_index(tmp_warm, backends)
        runner.probe = residency_probe(args.index, backends)

    t_start = time.perf_counter()
    voided: str | None = None
    n_blocks = 0
    with (out / "samples.jsonl").open("w", encoding="utf-8") as fh:
        try:
            for block, (row, rep) in enumerate(runner.blocks(chosen)):
                if args.limit is not None and block >= args.limit:
                    break
                if exp.cache == "warm":
                    samples = runner.warm_block(row, rep, block)
                else:
                    samples = _cold_with_retries(runner, row, rep, block)
                check_block(samples)
                fh.writelines(json.dumps(s) + "\n" for s in samples)
                fh.flush()
                n_blocks += 1
            require_fine_clock()
        except (RunVoided, CoarseClockError) as exc:
            voided = str(exc)
    elapsed = time.perf_counter() - t_start
    after = trusted_verify(args.index, args.corpus, args.seal_dir, backends)
    if tmp_warm is not None:
        make_writable(tmp_warm)
        shutil.rmtree(tmp_warm, ignore_errors=True)

    summary = {
        "experiment": exp.name,
        "corpus": args.corpus,
        "run": args.run,
        "blocks": n_blocks,
        "systems": list(exp.systems),
        "voided": voided,
        "repeated_blocks_after_failed_reset": runner.voided_blocks,
        "elapsed_s": elapsed,
        "seconds_per_block": elapsed / max(1, n_blocks),
        "trusted_verify_before": before,
        "trusted_verify_after": after,
        "host_load_at_end": host_load(),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                k: summary[k]
                for k in ("experiment", "corpus", "blocks", "voided", "seconds_per_block")
            }
        )
    )
    print(out)
    return 1 if voided else 0


if __name__ == "__main__":
    sys.exit(main())
