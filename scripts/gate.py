"""G1 correctness gate on a real corpus (SPEC 5.4, 5.5), inside a trusted session.

Runs trusted verification against the seal record, then every workload A query
through the ``trigrep search`` CLI and through the reference command, in ordered
and unordered mode, then trusted verification again. Any differing byte, record
multiset, exit code or exit-2 diagnostics is a failure; the tolerance is zero.

Writes ``results/gate/<UTC>-<corpus>-<backend>/`` with ``summary.json``,
``samples.jsonl``, ``command.txt`` and ``manifest.json``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from bench.manifest import manifest, utc_stamp

from trigrep.bootstrap import checked_engine, load_seal_record, verify_use_case
from trigrep.settings import Settings

PLANNED_OUTCOMES = {"planned", "no_candidates"}
TIMEOUT_S = 600


def sorted_digest(data: bytes) -> str:
    """SHA-256 of the LF-separated records sorted byte-wise (SPEC 5.3)."""
    return hashlib.sha256(b"\n".join(sorted(data.split(b"\n")))).hexdigest()


def trusted_verify(index: Path, backend: str, record: dict[str, Any]) -> dict[str, Any]:
    """Run trusted verification; raises on failure."""
    t0 = time.perf_counter()
    use_case, _ = verify_use_case(index)
    report = use_case.verify_backend(backend, record)
    return {"seconds": time.perf_counter() - t0, "files": report.files_checked}


def run_trigrep(
    index: Path, backend: str, row: dict[str, Any], *, ordered: bool, stats: Path
) -> subprocess.CompletedProcess[bytes]:
    """The ``trigrep search`` CLI as a separate process, as a user would run it."""
    argv = [sys.executable, "-m", "trigrep.entrypoints.cli", "search", "--index", str(index)]
    argv += ["--backend", backend, *row["flags"], "--stats", str(stats)]
    if not ordered:
        argv.append("--unordered")
    argv += ["-e", row["pattern"]]
    return subprocess.run(argv, capture_output=True, timeout=TIMEOUT_S, check=False, cwd=ROOT)


def main() -> int:  # noqa: PLR0915
    """CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--backend", default="trigram")
    parser.add_argument("--expect", type=Path, required=True, help="seal record")
    parser.add_argument("--workload", type=Path)
    parser.add_argument("--host-label", required=True)
    parser.add_argument("--limit", type=int, help="first N queries only (smoke runs)")
    args = parser.parse_args()
    workload = args.workload or ROOT / "workloads" / "A" / f"{args.corpus}.jsonl"
    rows = [json.loads(line) for line in workload.read_text(encoding="utf-8").splitlines()]
    if args.limit:
        rows = rows[: args.limit]
    started = time.perf_counter()
    record = load_seal_record(args.expect)
    settings = Settings.from_env()
    engine = checked_engine(settings, args.index / "tree", capture=True)
    before = trusted_verify(args.index, args.backend, record)

    samples: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        stats_path = Path(tmp) / "stats.jsonl"
        for row in rows:
            for ordered in (True, False):
                ref = engine.scan_all(row["flags"], row["pattern"], ordered=ordered)
                stats_path.unlink(missing_ok=True)
                got = run_trigrep(args.index, args.backend, row, ordered=ordered, stats=stats_path)
                stat = (
                    json.loads(stats_path.read_text().splitlines()[-1])
                    if stats_path.exists()
                    else {}
                )
                if ordered:
                    same_out = got.stdout == ref.stdout
                else:
                    same_out = sorted_digest(got.stdout) == sorted_digest(ref.stdout)
                same_err = ref.exit_code != 2 or got.stderr == ref.stderr
                ok = same_out and got.returncode == ref.exit_code and same_err
                sample = {
                    "id": row["id"],
                    "stratum": row["stratum"],
                    "ordered": ordered,
                    "ok": ok,
                    "exit": got.returncode,
                    "ref_exit": ref.exit_code,
                    "stdout_sha256": hashlib.sha256(got.stdout).hexdigest(),
                    "outcome": stat.get("outcome"),
                    "candidates": stat.get("candidates_before_fallback"),
                    "lookups": stat.get("lookups"),
                    "bin": row.get("bin"),
                    "half": row.get("half"),
                    # the whole --stats record: this pass doubles as the untimed
                    # selectivity pass of SPEC 6.6 (decoded bytes, child, phases)
                    "stats": stat,
                }
                samples.append(sample)
                if not ok:
                    failures.append({**sample, "pattern": row["pattern"], "flags": row["flags"]})
    after = trusted_verify(args.index, args.backend, record)

    planned: Counter[str] = Counter()
    total: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    for s in samples:
        if not s["ordered"]:
            continue
        total[s["stratum"]] += 1
        outcomes[str(s["outcome"])] += 1
        if s["outcome"] in PLANNED_OUTCOMES:
            planned[s["stratum"]] += 1
    s1_s6 = [k for k in total if k in {"S1", "S2", "S3", "S4", "S5", "S6"}]
    summary = {
        "experiment": "gate",
        "corpus": args.corpus,
        "backend": args.backend,
        "set": "G1",
        "workload": str(workload.relative_to(ROOT))
        if workload.is_relative_to(ROOT)
        else str(workload),
        "workload_sha256": hashlib.sha256(workload.read_bytes()).hexdigest(),
        "queries": len(rows),
        "runs": len(samples),
        "mismatches": len(failures),
        "passed": not failures,
        "failures": failures,
        "outcomes": dict(sorted(outcomes.items())),
        "planned_share_by_stratum": {k: planned[k] / total[k] for k in sorted(total)},
        "planned_share_s1_s6": sum(planned[k] for k in s1_s6)
        / max(1, sum(total[k] for k in s1_s6)),
        "elapsed_s": time.perf_counter() - started,
        "trusted_verify_before": before,
        "trusted_verify_after": after,
        "seal_record_path": str(args.expect),
        "seal_record": record,
    }
    out = ROOT / "results" / "gate" / f"{utc_stamp()}-{args.corpus}-{args.backend}"
    out.mkdir(parents=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (out / "samples.jsonl").write_text("".join(json.dumps(s) + "\n" for s in samples))
    (out / "command.txt").write_text(" ".join(["python", *sys.argv]) + "\n")
    (out / "manifest.json").write_text(
        json.dumps(
            manifest(
                args.host_label,
                {"env": {k: v for k, v in os.environ.items() if k.startswith("TRIGREP_")}},
            ),
            indent=2,
        )
        + "\n"
    )
    print(
        json.dumps(
            {
                k: summary[k]
                for k in (
                    "corpus",
                    "queries",
                    "mismatches",
                    "passed",
                    "outcomes",
                    "planned_share_s1_s6",
                )
            },
            indent=2,
        )
    )
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
