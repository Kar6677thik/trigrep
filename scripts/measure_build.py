"""Measure one export + index build (experiment ``build_cost``, SPEC 6.9).

Runs the build in this process with the tree-PSS sampler, then a trusted
verification against the seal record it wrote, and stores everything under
results/build_cost/<UTC timestamp>-<corpus>-<backend>/.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from bench.clock import require_fine_clock
from bench.manifest import manifest, utc_stamp
from bench.memsampler import TreeMemorySampler

from scripts.fetch_corpus import CORPORA
from trigrep.adapters.fs_tree import make_writable
from trigrep.bootstrap import build_use_case, load_seal_record, verify_use_case
from trigrep.domain.grams.registry import SUPPORTED_BACKENDS, build_scheme
from trigrep.domain.grams.sparse import DEFAULT_MAX_LEN, SUPPORTED_MAX_LEN
from trigrep.domain.seal import canonical_json

GATE_KB = 2_097_152  # 2.0 GiB, SPEC 4.4


def _rusage() -> dict[str, float | None]:
    """CPU time and peak RSS of this process and its reaped children (Linux)."""
    if sys.platform == "win32":
        return {"user_s": None, "sys_s": None, "maxrss_self_kb": None, "maxrss_children_kb": None}
    import resource  # noqa: PLC0415 - POSIX only

    me = resource.getrusage(resource.RUSAGE_SELF)
    kids = resource.getrusage(resource.RUSAGE_CHILDREN)
    return {
        "user_s": me.ru_utime + kids.ru_utime,
        "sys_s": me.ru_stime + kids.ru_stime,
        "maxrss_self_kb": me.ru_maxrss,
        "maxrss_children_kb": kids.ru_maxrss,
    }


def seal_name(backend: str, sparse_max_len: int) -> str:
    """``trigram``, ``sparse`` (max_len 16) or ``sparse8``: one seal record per configuration."""
    if backend == "sparse" and sparse_max_len != DEFAULT_MAX_LEN:
        return f"sparse{sparse_max_len}"
    return backend


def main() -> int:
    """CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", choices=list(CORPORA), required=True)
    parser.add_argument("--backend", choices=list(SUPPORTED_BACKENDS), default="trigram")
    parser.add_argument(
        "--sparse-max-len", type=int, choices=list(SUPPORTED_MAX_LEN), default=DEFAULT_MAX_LEN
    )
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument(
        "--host-label", required=True, help="e.g. 'benchmark-host' or 'instabox-vm'"
    )
    parser.add_argument("--out", type=Path, default=ROOT / "indexes")
    parser.add_argument("--fresh", action="store_true", help="delete any existing export first")
    parser.add_argument("--rep", type=int, default=1, help="repetition number (SPEC 6.9)")
    parser.add_argument("--seal-dir", type=Path, default=ROOT / "results" / "seals")
    args = parser.parse_args()

    corpus = CORPORA[args.corpus]
    snap = args.out / args.corpus
    if args.fresh and snap.exists():
        make_writable(snap / "tree")
        shutil.rmtree(snap)
    use_case, _ = build_use_case(ROOT / "corpora" / f"{args.corpus}.git", snap, args.workers)

    scheme = build_scheme(args.backend, sparse_max_len=args.sparse_max_len)
    require_fine_clock()
    wall0 = time.perf_counter()
    with TreeMemorySampler() as sampler:
        result = use_case.run(corpus.commit, scheme, force=True)
    wall = time.perf_counter() - wall0
    cpu = _rusage()

    args.seal_dir.mkdir(parents=True, exist_ok=True)
    seal_path = args.seal_dir / f"{args.corpus}-{seal_name(args.backend, args.sparse_max_len)}.json"
    seal_path.write_bytes(canonical_json(result.record))

    verifier, store = verify_use_case(snap)
    v0 = time.perf_counter()
    report = verifier.verify_backend(args.backend, load_seal_record(seal_path))
    verify_s = time.perf_counter() - v0
    require_fine_clock()

    snapshot = json.loads(store.read("snapshot.json"))
    bdir = snap / args.backend
    sizes = {name: (bdir / name).stat().st_size for name in ("lookup.bin", "postings.bin")}
    sizes["files.bin+paths.bin"] = (snap / "files.bin").stat().st_size + (
        snap / "paths.bin"
    ).stat().st_size
    text_bytes = snapshot["text_bytes"]
    record = {
        "experiment": "build_cost",
        "rep": args.rep,
        "corpus": args.corpus,
        "commit": corpus.commit,
        "backend": args.backend,
        "backend_params": dict(scheme.params),
        "workers": args.workers,
        "exported": result.exported,
        "wall_s": wall,
        "export_s": result.export_seconds,
        "index_s": result.index_seconds,
        "cpu_user_s": cpu["user_s"],
        "cpu_sys_s": cpu["sys_s"],
        "peak_tree_pss_kb": sampler.peak_kb,
        "pss_samples": sampler.samples,
        "peak_at_s": sampler.peak_at_s,
        "peak_breakdown": sampler.peak_breakdown,
        "pss_trace_kb": sampler.trace,
        "memory_gate_kb": GATE_KB,
        "memory_gate_pass": None if sampler.peak_kb is None else sampler.peak_kb <= GATE_KB,
        "ru_maxrss_self_kb": cpu["maxrss_self_kb"],
        "ru_maxrss_children_kb": cpu["maxrss_children_kb"],
        "n_files": result.n_files,
        "text_bytes": text_bytes,
        "n_keys": result.stats.n_keys,
        "n_postings": result.stats.n_postings,
        "n_runs": result.stats.n_runs,
        "merge_passes": result.stats.merge_passes,
        "peak_run_bytes": result.stats.peak_run_bytes,
        "total_run_bytes": result.stats.total_run_bytes,
        "bytes": sizes,
        "bytes_share_of_text": {k: v / text_bytes for k, v in sizes.items()},
        "trusted_verify_s": verify_s,
        "trusted_verify": {"files": report.files_checked, "keys": report.keys_checked},
        "seal": result.record["seal"],
        "exclusions": snapshot["exclusions"],
    }
    out_dir = ROOT / "results" / "build_cost" / f"{utc_stamp()}-{args.corpus}-{args.backend}"
    out_dir.mkdir(parents=True)
    (out_dir / "samples.jsonl").write_text(json.dumps(record) + "\n")
    (out_dir / "command.txt").write_text(" ".join(["python", *sys.argv]) + "\n")
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest(args.host_label, {"seal_record": result.record}), indent=2) + "\n"
    )
    print(json.dumps(record, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
