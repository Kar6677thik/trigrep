"""Experiment ``capacity_pilot`` (SPEC 4.4): project full builds before running them.

Runs the real trigram extraction, run writing and merge on two strata, the 20
largest manifest files and a seeded 2% sample of the rest, at 1 and 3 workers,
with the tree-PSS sampler. Projections are stratified: the largest files count
once, the sample is scaled by the bytes of the files it stands for. The plain
byte-scaled projection over the whole subset is recorded beside it, because it
was the first estimator and it is biased by the atypical largest files.

For sparse grams, which do not exist in the package yet, a throwaway
``build_all`` measures extraction throughput and gram counts on the same strata
(in-process, single worker); its memory is not representative and is not used
for the gate. Needs an exported snapshot (``make index`` or measure_build.py).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
import tempfile
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from bench.manifest import manifest, utc_stamp
from bench.memsampler import TreeMemorySampler

from scripts.fetch_corpus import CORPORA
from trigrep.adapters.disk_index_writer import (
    MERGE_FANIN,
    RUN_MAX_POSTINGS,
    DiskPostingBuilder,
)
from trigrep.domain.grams.trigram import TrigramScheme
from trigrep.domain.index_format import parse_file_table
from trigrep.domain.manifest import FileEntry

SEED = 1729
LARGEST = 20
SAMPLE_FRACTION = 0.02
SPARSE_MAX_LEN = 16
GATE_KB = 2_097_152


@dataclass(frozen=True)
class Strata:
    """Doc ids of the two pilot strata and the bytes each stands for."""

    largest: list[int]
    sample: list[int]
    largest_bytes: int
    sample_bytes: int
    rest_bytes: int

    @property
    def sample_scale(self) -> float:
        """How many bytes of the corpus one sampled byte stands for."""
        return self.rest_bytes / self.sample_bytes if self.sample_bytes else 0.0

    def project(self, largest_value: float, sample_value: float) -> float:
        """Stratified projection of an additive quantity to the whole corpus."""
        return largest_value + sample_value * self.sample_scale


def pick(files: list[FileEntry]) -> Strata:
    """The largest files plus a seeded sample of the rest, each in doc-id order."""
    by_size = sorted(range(len(files)), key=lambda i: files[i].size, reverse=True)
    largest = sorted(by_size[:LARGEST])
    taken = set(largest)
    rest = [i for i in range(len(files)) if i not in taken]
    rng = random.Random(SEED)
    sample = sorted(rng.sample(rest, min(len(rest), max(1, int(len(files) * SAMPLE_FRACTION)))))
    return Strata(
        largest=largest,
        sample=sample,
        largest_bytes=sum(files[i].size for i in largest),
        sample_bytes=sum(files[i].size for i in sample),
        rest_bytes=sum(files[i].size for i in rest),
    )


def throwaway_sparse_keys(line: bytes, max_len: int) -> set[int]:
    """Definition-level sparse grams of one line (pilot only, not the backend)."""
    n = len(line)
    if n < 3:
        return set()
    w = [zlib.crc32(line[k : k + 2]) for k in range(n - 1)]
    keys: set[int] = set()
    for a in range(n - 2):
        interior = -1
        for b in range(a + 3, min(a + max_len, n) + 1):
            if b - 3 >= a + 1:
                interior = max(interior, w[b - 3])
            if w[a] <= interior:
                break
            if w[b - 2] > interior:
                gram = line[a:b]
                keys.add(int.from_bytes(hashlib.blake2b(gram, digest_size=8).digest(), "little"))
    return keys


def trigram_stratum(
    snap: Path, files: list[FileEntry], ids: list[int], workers: int
) -> dict[str, Any]:
    """Build a throwaway trigram index of ``ids`` and report its cost."""
    docs = [(i, files[i].path) for i in ids]
    with tempfile.TemporaryDirectory() as tmp:
        t0 = time.perf_counter()
        with TreeMemorySampler() as sampler:
            stats = DiskPostingBuilder(snap / "tree", workers).build(
                TrigramScheme(), docs, Path(tmp)
            )
        wall = time.perf_counter() - t0
    return {
        "files": len(ids),
        "bytes": sum(files[i].size for i in ids),
        "wall_s": wall,
        "distinct_keys": stats.n_keys,
        "postings": stats.n_postings,
        "runs": stats.n_runs,
        "temp_disk_bytes": stats.total_run_bytes,
        "peak_tree_pss_kb": sampler.peak_kb,
    }


def sparse_stratum(snap: Path, files: list[FileEntry], ids: list[int]) -> dict[str, Any]:
    """Count throwaway sparse postings (distinct keys per file) for ``ids``."""
    postings = 0
    t0 = time.perf_counter()
    for i in ids:
        data = (snap / "tree" / Path(*files[i].path.split("/"))).read_bytes()
        keys: set[int] = set()
        for line in data.split(b"\n"):
            keys |= throwaway_sparse_keys(line, SPARSE_MAX_LEN)
        postings += len(keys)
    return {
        "files": len(ids),
        "bytes": sum(files[i].size for i in ids),
        "wall_s": time.perf_counter() - t0,
        "postings": postings,
    }


def main() -> int:
    """CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", choices=list(CORPORA), required=True)
    parser.add_argument("--index", type=Path)
    parser.add_argument("--host-label", required=True)
    args = parser.parse_args()
    snap = args.index or ROOT / "indexes" / args.corpus
    snapshot = json.loads((snap / "snapshot.json").read_bytes())
    files = parse_file_table((snap / "files.bin").read_bytes(), (snap / "paths.bin").read_bytes())
    strata = pick(files)
    total_bytes = snapshot["text_bytes"]
    subset_bytes = strata.largest_bytes + strata.sample_bytes

    trigram_runs = []
    for workers in (1, 3):
        big = trigram_stratum(snap, files, strata.largest, workers)
        smp = trigram_stratum(snap, files, strata.sample, workers)
        postings = strata.project(big["postings"], smp["postings"])
        runs = math.ceil(postings / RUN_MAX_POSTINGS)
        byte_scale = total_bytes / subset_bytes
        trigram_runs.append(
            {
                "workers": workers,
                "largest": big,
                "sample": smp,
                "peak_tree_pss_kb": max(
                    (
                        v
                        for v in (big["peak_tree_pss_kb"], smp["peak_tree_pss_kb"])
                        if v is not None
                    ),
                    default=None,
                ),
                "projected_full_index_s": strata.project(big["wall_s"], smp["wall_s"]),
                "projected_postings": postings,
                "projected_runs": runs,
                "projected_merge_passes": max(1, math.ceil(math.log(max(runs, 2), MERGE_FANIN))),
                "projected_temp_disk_bytes": strata.project(
                    big["temp_disk_bytes"], smp["temp_disk_bytes"]
                ),
                "byte_scaled_full_index_s": (big["wall_s"] + smp["wall_s"]) * byte_scale,
                "byte_scaled_postings": (big["postings"] + smp["postings"]) * byte_scale,
            }
        )

    big = sparse_stratum(snap, files, strata.largest)
    smp = sparse_stratum(snap, files, strata.sample)
    sparse = {
        "implementation": "throwaway build_all in this script, single process",
        "max_len": SPARSE_MAX_LEN,
        "largest": big,
        "sample": smp,
        "projected_postings": strata.project(big["postings"], smp["postings"]),
        "projected_full_index_s_1_worker": strata.project(big["wall_s"], smp["wall_s"]),
    }
    record = {
        "experiment": "capacity_pilot",
        "corpus": args.corpus,
        "commit": snapshot["commit"],
        "seed": SEED,
        "largest_files": len(strata.largest),
        "largest_bytes": strata.largest_bytes,
        "sample_files": len(strata.sample),
        "sample_bytes": strata.sample_bytes,
        "rest_bytes": strata.rest_bytes,
        "corpus_text_bytes": total_bytes,
        "largest_file_bytes": max(f.size for f in files),
        "trigram": trigram_runs,
        "sparse": sparse,
        "memory_gate_kb": GATE_KB,
    }
    out_dir = ROOT / "results" / "capacity_pilot" / f"{utc_stamp()}-{args.corpus}"
    out_dir.mkdir(parents=True)
    (out_dir / "samples.jsonl").write_text(json.dumps(record) + "\n")
    (out_dir / "command.txt").write_text(" ".join(["python", *sys.argv]) + "\n")
    (out_dir / "manifest.json").write_text(json.dumps(manifest(args.host_label), indent=2) + "\n")
    print(json.dumps(record, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
