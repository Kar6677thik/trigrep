r"""Host-time projection H for the final pass (SPEC 6.10), from measured pilots.

Seconds per block come from pilot runs of ``bench/run.py`` (one block per
stratum and corpus); build and gate seconds are given on the command line with
the result files they come from. The matrix sizes are those of SPEC 6.6. If H
is above the budget, the reductions of SPEC 6.10 are applied in order until it
fits, and every one applied is listed.

    python bench/project.py --pilot results/warm_latency/<dir> ... \\
        --build cpython:trigram:60 --gate cpython:trigram:300 --host-label kaggle-cpu
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bench.manifest import manifest, utc_stamp  # noqa: E402

BUDGET_H = 12.0
RERUN_SHARE = 0.15
QUERIES_PER_CORPUS = 240
COLD_QUERIES_PER_CORPUS = 40
COLD_REPETITIONS = 3
CONTROL_QUERIES_PER_CORPUS = 24
WARM_RUNS = 3
BUILD_REPETITIONS = 3
WARM_SAMPLES = 5
REDUCED_WARM_SAMPLES = 3
WARM_WARMUPS = 2
ONE_HOUR_S = 3600.0


@dataclass(frozen=True)
class Pilot:
    """Measured seconds per block for one experiment on one corpus."""

    experiment: str
    corpus: str
    seconds_per_block: float
    launch_seconds: float  # median wall time of one timed launch
    blocks: int
    path: str


def load_pilot(path: Path) -> Pilot:
    """Read a pilot result directory."""
    summary = json.loads((path / "summary.json").read_text(encoding="utf-8"))
    walls = [
        json.loads(line)["wall_ns"] / 1e9
        for line in (path / "samples.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    return Pilot(
        experiment=summary["experiment"],
        corpus=summary["corpus"],
        seconds_per_block=summary["seconds_per_block"],
        launch_seconds=statistics.median(walls) if walls else 0.0,
        blocks=summary["blocks"],
        path=str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path),
    )


def _triples(values: list[str]) -> dict[tuple[str, str], float]:
    out = {}
    for v in values:
        corpus, backend, seconds = v.split(":")
        out[(corpus, backend)] = float(seconds)
    return out


def project(
    pilots: list[Pilot],
    builds: dict[tuple[str, str], float],
    gates: dict[tuple[str, str], float],
    *,
    warm_samples: int = WARM_SAMPLES,
    cold_corpora: tuple[str, ...] = ("cpython", "kubernetes"),
    build_reps: dict[tuple[str, str], int] | None = None,
    controls: tuple[str, ...] = ("C1", "C2", "C3", "C4"),
) -> dict[str, Any]:
    """Hours per item of SPEC 6.10 under one set of reductions."""
    by: dict[tuple[str, str], Pilot] = {(p.experiment, p.corpus): p for p in pilots}
    corpora = sorted({c for c, _ in builds})
    items: dict[str, float] = defaultdict(float)
    notes: list[str] = []
    for corpus in corpora:
        warm = by.get(("warm_latency", corpus))
        if warm is not None:
            per_launch = warm.seconds_per_block / (WARM_WARMUPS + WARM_SAMPLES)
            block = per_launch * (WARM_WARMUPS + warm_samples)
            items["warm_latency"] += block * QUERIES_PER_CORPUS * WARM_RUNS
        cold = by.get(("cold_latency", corpus))
        if cold is not None and corpus in cold_corpora:
            items["cold_latency"] += (
                cold.seconds_per_block * COLD_QUERIES_PER_CORPUS * COLD_REPETITIONS
            )
        control = by.get(("wrapper_control", corpus))
        if control is None and warm is not None:
            # not piloted on this corpus: scale the piloted corpus by the warm ratio
            other = [p for (e, c), p in by.items() if e == "wrapper_control" and c != corpus]
            ref_warm = [by.get(("warm_latency", p.corpus)) for p in other]
            if other and ref_warm[0] is not None:
                ratio = warm.seconds_per_block / ref_warm[0].seconds_per_block
                seconds = other[0].seconds_per_block * ratio
                notes.append(
                    f"wrapper_control on {corpus} scaled from {other[0].corpus} by {ratio:.2f}"
                )
                control = Pilot("wrapper_control", corpus, seconds, 0.0, 0, "scaled")
        if control is not None:
            share = len(controls) / 4
            items["wrapper_control"] += (
                control.seconds_per_block * share * CONTROL_QUERIES_PER_CORPUS
            )
    for key, seconds in builds.items():
        reps = (build_reps or {}).get(key, BUILD_REPETITIONS)
        items["builds"] += seconds * reps
    for seconds in gates.values():
        items["gates"] += seconds
    subtotal = sum(items.values())
    items["reruns"] = subtotal * RERUN_SHARE
    hours = {k: v / ONE_HOUR_S for k, v in items.items()}
    return {"hours": hours, "H": sum(hours.values()), "notes": notes}


def plan(
    pilots: list[Pilot], builds: dict[tuple[str, str], float], gates: dict[tuple[str, str], float]
) -> dict[str, Any]:
    """Apply the reductions of SPEC 6.10 in order until H fits the budget."""
    steps: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {}
    reductions: list[tuple[str, dict[str, Any]]] = [
        ("warm samples per block from 5 to 3", {"warm_samples": REDUCED_WARM_SAMPLES}),
        ("cold runs on Kubernetes only", {"cold_corpora": ("kubernetes",)}),
        (
            "one build repetition for any build above an hour",
            {"build_reps": {k: 1 for k, s in builds.items() if s > ONE_HOUR_S}},
        ),
        ("drop control settings C3 and C4", {"controls": ("C1", "C2")}),
    ]
    result = project(pilots, builds, gates, **kwargs)
    steps.append({"applied": "none", **result})
    for name, change in reductions:
        if result["H"] <= BUDGET_H:
            break
        kwargs.update(change)
        result = project(pilots, builds, gates, **kwargs)
        steps.append({"applied": name, **result})
    verdict = "full matrix" if result["H"] <= BUDGET_H else "stop rule: full matrix not started"
    return {"budget_h": BUDGET_H, "steps": steps, "final_H": result["H"], "verdict": verdict}


def main() -> int:
    """CLI."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--pilot", type=Path, nargs="+", required=True)
    parser.add_argument(
        "--build", nargs="+", required=True, help="corpus:backend:seconds (export + index)"
    )
    parser.add_argument("--gate", nargs="*", default=[], help="corpus:backend:seconds")
    parser.add_argument(
        "--source", nargs="*", default=[], help="where the build and gate seconds come from"
    )
    parser.add_argument("--host-label", required=True)
    args = parser.parse_args()
    pilots = [load_pilot(p) for p in args.pilot]
    builds, gates = _triples(args.build), _triples(args.gate)
    result = plan(pilots, builds, gates)
    out = ROOT / "results" / "host_time" / f"{utc_stamp()}-{args.host_label}"
    out.mkdir(parents=True)
    record = {
        "pilots": [p.__dict__ for p in pilots],
        "builds_s": {f"{c}:{b}": s for (c, b), s in builds.items()},
        "gates_s": {f"{c}:{b}": s for (c, b), s in gates.items()},
        "sources": args.source,
        **result,
    }
    (out / "projection.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    (out / "command.txt").write_text(" ".join(["python", *sys.argv]) + "\n", encoding="utf-8")
    (out / "manifest.json").write_text(
        json.dumps(manifest(args.host_label), indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({"final_H": result["final_H"], "verdict": result["verdict"]}, indent=2))
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
