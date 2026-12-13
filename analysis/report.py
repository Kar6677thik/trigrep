"""Build the results report from committed raw data (SPEC 6.7-6.9, 6.11).

Every result directory whose manifest names one of the given measuring commits
is used, except pilots and smoke runs; nothing is picked by hand. A voided run
is counted and its samples are not used. Writes ``results/report/report.md``
and ``report.json``.

    python -m analysis.report [--commit <sha> ...]

Without ``--commit`` it reads the commits listed in ``analysis/measuring_commits.txt``.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from analysis.stats import (
    Percentiles,
    break_even,
    break_even_range,
    mean_saving_interval,
    paired,
)

TRIGREP = ("trigrep[trigram]", "trigrep[sparse]")
BACKEND_OF = {"trigrep[trigram]": "trigram", "trigrep[sparse]": "sparse"}
STRATA = ("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8")
SKIP_LABELS = ("pilot", "smoke")
MS = 1e6
COMMITS_FILE = ROOT / "analysis" / "measuring_commits.txt"


@dataclass
class Run:
    """One result directory."""

    path: Path
    experiment: str
    host: str
    corpus: str
    run: int
    voided: str | None
    samples: list[dict[str, Any]] = field(default_factory=list)


def _json(path: Path) -> Any:  # noqa: ANN401 - parsed JSON
    return json.loads(path.read_text(encoding="utf-8"))


def _rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def result_dirs(root: Path, experiment: str, commits: set[str]) -> list[Path]:
    """Every clean, non-pilot result directory of ``experiment`` measured at one of ``commits``."""
    found = []
    for d in sorted((root / "results" / experiment).glob("*")):
        if not d.is_dir() or d.name.endswith(SKIP_LABELS) or not (d / "manifest.json").exists():
            continue
        man = _json(d / "manifest.json")
        if man.get("trigrep_head") in commits and not man.get("trigrep_dirty"):
            found.append(d)
    return found


def load_runs(root: Path, experiment: str, commits: set[str]) -> list[Run]:
    """The runs of ``experiment`` (see ``result_dirs``)."""
    out = []
    for d in result_dirs(root, experiment, commits):
        man = _json(d / "manifest.json")
        summary = _json(d / "summary.json") if (d / "summary.json").exists() else {}
        samples = _rows(d / "samples.jsonl")
        first = samples[0] if samples else {}
        out.append(
            Run(
                path=d,
                experiment=experiment,
                host=man["host_label"],
                corpus=summary.get("corpus", first.get("corpus", "")),
                run=int(summary.get("run", first.get("rep", 1))),
                voided=summary.get("voided"),
                samples=samples,
            )
        )
    return out


def _rel(path: Path) -> str:
    return "/".join(path.parts[-3:])


def _ms(ns: float) -> float:
    return ns / MS


def per_query_medians(samples: Iterable[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Map system -> query id -> median wall time (ms)."""
    acc: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for s in samples:
        acc[s["system"]][s["id"]].append(_ms(s["wall_ns"]))
    return {sys_: {q: statistics.median(v) for q, v in qs.items()} for sys_, qs in acc.items()}


def strata_of(samples: Iterable[dict[str, Any]]) -> dict[str, str]:
    """Map query id -> stratum."""
    return {s["id"]: s["stratum"] for s in samples}


# --- sections ---------------------------------------------------------------------


def warm_section(
    runs: list[Run], baseline: str = "rg", systems: tuple[str, ...] = TRIGREP
) -> dict[str, Any]:
    """Per-run percentiles and the paired per-query comparison, by corpus and stratum."""
    out: dict[str, Any] = {}
    for corpus in sorted({r.corpus for r in runs}):
        cruns = sorted(
            (r for r in runs if r.corpus == corpus and not r.voided), key=lambda r: r.run
        )
        cell: dict[str, Any] = {
            "runs": [r.run for r in cruns],
            "dirs": [_rel(r.path) for r in cruns],
        }
        pct: dict[str, Any] = {}
        for r in cruns:
            by: dict[tuple[str, str], list[float]] = defaultdict(list)
            for s in r.samples:
                by[(s["stratum"], s["system"])].append(_ms(s["wall_ns"]))
                by[("all", s["system"])].append(_ms(s["wall_ns"]))
            pct[str(r.run)] = {
                f"{k[0]}|{k[1]}": Percentiles.of(v).__dict__ for k, v in sorted(by.items())
            }
        cell["percentiles"] = pct
        # paired: per query, the median over every sample of every run
        all_samples = [s for r in cruns for s in r.samples]
        med = per_query_medians(all_samples)
        strat = strata_of(all_samples)
        cmp_: dict[str, Any] = {}
        for system in systems:
            if system not in med or baseline not in med:
                continue
            for group in (*STRATA, "all"):
                ids = [q for q in med[baseline] if group in {"all", strat[q]}]
                base = {q: med[baseline][q] for q in ids}
                cand = {q: med[system][q] for q in ids if q in med[system]}
                if base and cand:
                    cmp_[f"{group}|{system}"] = paired(base, cand)
        cell["paired"] = cmp_
        cell["medians"] = med
        cell["strata"] = strat
        out[corpus] = cell
    return out


def cold_section(runs: list[Run]) -> dict[str, Any]:
    """Descriptive only: per-query medians over repetitions, and their range per stratum."""
    out: dict[str, Any] = {}
    for corpus in sorted({r.corpus for r in runs}):
        cruns = [r for r in runs if r.corpus == corpus and not r.voided]
        samples = [s for r in cruns for s in r.samples]
        med = per_query_medians(samples)
        strat = strata_of(samples)
        table: dict[str, Any] = {}
        for system, qs in sorted(med.items()):
            for group in (*STRATA, "all"):
                vals = [v for q, v in qs.items() if group in {"all", strat[q]}]
                if vals:
                    table[f"{group}|{system}"] = {
                        "queries": len(vals),
                        "median": statistics.median(vals),
                        "min": min(vals),
                        "max": max(vals),
                    }
        paired_: dict[str, Any] = {}
        for system in TRIGREP:
            if system in med and "rg" in med:
                for group in (*STRATA, "all"):
                    ids = [q for q in med["rg"] if group in {"all", strat[q]}]
                    if ids:
                        paired_[f"{group}|{system}"] = paired(
                            {q: med["rg"][q] for q in ids},
                            {q: med[system][q] for q in ids if q in med[system]},
                        )
        out[corpus] = {
            "dirs": [_rel(r.path) for r in cruns],
            "table": table,
            "paired": paired_,
            "medians": med,
            "strata": strat,
            "reads": {
                system: statistics.median(
                    [s["sectors_read"] for s in samples if s["system"] == system]
                )
                for system in med
            },
        }
    return out


def control_section(runs: list[Run]) -> dict[str, Any]:
    """C2 against C1 is the wrapper's cost; C4 against C3 the index benefit with access matched."""
    out: dict[str, Any] = {}
    for corpus in sorted({r.corpus for r in runs}):
        samples = [s for r in runs if r.corpus == corpus and not r.voided for s in r.samples]
        med = per_query_medians(samples)
        out[corpus] = {
            "dirs": [_rel(r.path) for r in runs if r.corpus == corpus and not r.voided],
            "wrapper_cost_C2_vs_C1": paired(med["C1"], med["C2"]),
            "index_benefit_C4_vs_C3": paired(med["C3"], med["C4"]),
            "median_ms": {k: statistics.median(v.values()) for k, v in sorted(med.items())},
        }
    return out


def build_section(build_dirs: list[Path]) -> dict[str, Any]:
    """Per host, corpus and backend: F = export + own index + trusted verification.

    SPEC 6.8 and 6.9.
    """
    recs = []
    for d in build_dirs:
        rec = _rows(d / "samples.jsonl")[0]
        rec["host"] = _json(d / "manifest.json")["host_label"]
        rec["dir"] = _rel(d)
        recs.append(rec)
    exports = {
        (r["host"], r["corpus"], r.get("rep", 1)): r["export_s"] for r in recs if r.get("exported")
    }
    out: dict[str, Any] = {}
    for r in recs:
        key = (r["host"], r["corpus"], r.get("rep", 1))
        export = exports.get(key, r["export_s"])
        fixed = export + r["index_s"] + r["trusted_verify_s"]
        cell = out.setdefault(f"{r['host']}|{r['corpus']}|{r['backend']}", {"builds": []})
        cell["builds"].append(
            {
                "rep": r.get("rep", 1),
                "dir": r["dir"],
                "fixed_s": fixed,
                "export_s": export,
                "index_s": r["index_s"],
                "trusted_verify_s": r["trusted_verify_s"],
                "peak_tree_pss_kb": r["peak_tree_pss_kb"],
                "memory_gate_pass": r["memory_gate_pass"],
                "n_keys": r["n_keys"],
                "n_postings": r["n_postings"],
                "index_bytes": r["bytes"]["lookup.bin"] + r["bytes"]["postings.bin"],
                "share_of_text": r["bytes_share_of_text"]["lookup.bin"]
                + r["bytes_share_of_text"]["postings.bin"],
            }
        )
    for cell in out.values():
        fx = [b["fixed_s"] for b in cell["builds"]]
        cell["fixed_s"] = {
            "median": statistics.median(fx),
            "min": min(fx),
            "max": max(fx),
            "n": len(fx),
        }
    return out


def breakeven_section(
    latency: dict[str, Any], builds: dict[str, Any], host: str, *, ranges: bool = True
) -> dict[str, Any]:
    """``N*`` per backend, corpus and group from per-query medians, equal weights (SPEC 6.8).

    With ``ranges=False`` (cold) only the point value: one cold repetition per query
    gives no basis for an interval.
    """
    out: dict[str, Any] = {}
    for corpus, cell in latency.items():
        med, strat = cell["medians"], cell["strata"]
        for system in TRIGREP:
            backend = BACKEND_OF[system]
            b = builds.get(f"{host}|{corpus}|{backend}")
            if b is None or system not in med or "rg" not in med:
                continue
            fixed = [x["fixed_s"] for x in b["builds"]]
            for group in (*STRATA, "all"):
                ids = [q for q in med["rg"] if group in {"all", strat[q]} and q in med[system]]
                if not ids:
                    continue
                savings = [(med["rg"][q] - med[system][q]) / 1000 for q in ids]  # seconds
                cell_out: dict[str, Any] = {"queries": len(ids), "fixed_s": b["fixed_s"]}
                if ranges:
                    interval = mean_saving_interval(savings)
                    cell_out["saving_interval_ms"] = [interval[1] * 1000, interval[2] * 1000]
                    cell_out["n_star"] = break_even_range(fixed, interval)
                else:
                    mean = sum(savings) / len(savings)
                    interval = (mean, mean, mean)
                    cell_out["n_star"] = {"point": break_even(statistics.median(fixed), mean)}
                cell_out["mean_saving_ms"] = interval[0] * 1000
                out[f"{corpus}|{backend}|{group}"] = cell_out
    return out


def selectivity_section(gate_dirs: list[Path]) -> dict[str, Any]:
    """From the gates' --stats records (unordered rows): lookups, decoded bytes, candidates."""
    out: dict[str, Any] = {}
    for d in gate_dirs:
        summ = _json(d / "summary.json")
        host = _json(d / "manifest.json")["host_label"]
        rows = [r for r in _rows(d / "samples.jsonl") if not r["ordered"]]
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            groups[r["stratum"]].append(r)
            groups["all"].append(r)
        cell: dict[str, Any] = {
            "dir": _rel(d),
            "mismatches": summ["mismatches"],
            "outcomes": summ["outcomes"],
        }
        for g, rs in sorted(groups.items()):
            n_files = next(
                (r["stats"]["n_files"] for r in rs if (r.get("stats") or {}).get("n_files")), None
            )
            planned = [r for r in rs if r["outcome"] in {"planned", "no_candidates"}]
            fracs = [(r["candidates"] or 0) / n_files for r in planned if n_files]
            decoded = [(r.get("stats") or {}).get("decoded_posting_bytes") for r in planned]
            known = [x for x in decoded if x is not None]
            cell[g] = {
                "queries": len(rs),
                "planned_or_empty": len(planned),
                "median_candidate_fraction": statistics.median(fracs) if fracs else None,
                "median_lookups": statistics.median([r["lookups"] or 0 for r in planned])
                if planned
                else None,
                "median_decoded_bytes": statistics.median(known) if known else None,
            }
        out[f"{host}|{summ['corpus']}|{summ['backend']}|{d.name}"] = cell
    return out


# --- markdown -------------------------------------------------------------------------


def _f(x: float | None, digits: int = 0) -> str:
    return "-" if x is None else f"{x:,.{digits}f}"


def _nstar(v: int | str | None) -> str:
    if v is None:
        return "never"
    if isinstance(v, str):
        return v
    return f"{v:,}"


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    out = ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return [*out, ""]


def _sources(dirs: list[str]) -> str:
    return ", ".join(f"`{d}`" for d in dirs)


def _paired_cells(p: dict[str, Any]) -> list[str]:
    return [
        str(p["queries"]),
        f"{p['median_ratio']:.2f}",
        f"{p['median_diff']:+.0f}",
        str(p["baseline_faster"]),
    ]


PAIRED_HEAD = ["queries", "median ratio", "median diff (ms)", "queries where rg is faster"]


def _render_warm(host: str, warm: dict[str, Any]) -> list[str]:
    lines = [f"## Warm latency, {host} (balanced synthetic workload A)", ""]
    for corpus, cell in warm.items():
        runs = cell["runs"]
        lines += [f"### {corpus}", "", f"Runs {runs}: {_sources(cell['dirs'])}", ""]
        lines += ["p50 / p95 / p99 in ms per run, all queries pooled:", ""]
        rows = []
        for system in ("rg", *TRIGREP):
            row = [system]
            for r in runs:
                p = cell["percentiles"][str(r)].get(f"all|{system}")
                row.append(
                    "-"
                    if p is None
                    else f"{p['p50']:.0f} / {p['p95']:.0f} / {p['p99']:.0f} (n={p['n']})"
                )
            rows.append(row)
        lines += _table(["system", *(f"run {r}" for r in runs)], rows)
        lines += ["Per query, median over all samples of all runs; ratio = trigrep / rg:", ""]
        rows = [
            [group, BACKEND_OF[system], *_paired_cells(p)]
            for group in (*STRATA, "all")
            for system in TRIGREP
            if (p := cell["paired"].get(f"{group}|{system}"))
        ]
        lines += _table(["stratum", "backend", *PAIRED_HEAD], rows)
    return lines


def _render_cold(host: str, cold: dict[str, Any]) -> list[str]:
    lines = [f"## Cold latency, {host} (cold corpus and index, warm executables; descriptive)", ""]
    for corpus, cell in cold.items():
        lines += [f"### {corpus}", "", f"Sources: {_sources(cell['dirs'])}", ""]
        rows = [
            [
                group,
                system,
                str(t["queries"]),
                f"{t['median']:.0f}",
                f"{t['min']:.0f}-{t['max']:.0f}",
            ]
            for group in (*STRATA, "all")
            for system in ("rg", *TRIGREP)
            if (t := cell["table"].get(f"{group}|{system}"))
        ]
        head = ["stratum", "system", "queries", "median of per-query medians (ms)", "range (ms)"]
        lines += _table(head, rows)
        reads = ", ".join(f"{k} {v:,.0f}" for k, v in sorted(cell["reads"].items()))
        lines += [f"Median sectors read per launch: {reads}", ""]
    return lines


def _render_control(host: str, ctl: dict[str, Any]) -> list[str]:
    names = (
        ("C2 / C1 (wrapper cost)", "wrapper_cost_C2_vs_C1"),
        ("C4 / C3 (index, matched access)", "index_benefit_C4_vs_C3"),
    )
    rows = [
        [corpus, name, *_paired_cells(cell[key])]
        for corpus, cell in ctl.items()
        for name, key in names
    ]
    head = [
        "corpus",
        "comparison",
        "queries",
        "median ratio",
        "median diff (ms)",
        "queries where the first is faster",
    ]
    sources = _sources([d for cell in ctl.values() for d in cell["dirs"]])
    return [f"## Wrapper control, {host}", "", f"Sources: {sources}", "", *_table(head, rows)]


def _render_builds(builds: dict[str, Any]) -> list[str]:
    rows = []
    for key, cell in sorted(builds.items()):
        b0, f = cell["builds"][0], cell["fixed_s"]
        peak = max(b["peak_tree_pss_kb"] or 0 for b in cell["builds"]) / 1024
        rows.append(
            [
                *key.split("|"),
                str(f["n"]),
                f"{f['median']:.1f} ({f['min']:.1f}-{f['max']:.1f})",
                f"{peak:,.0f}",
                f"{b0['share_of_text']:.1%}",
                f"{b0['n_keys']:,}",
                f"{b0['n_postings']:,}",
            ]
        )
    head = ["host", "corpus", "backend", "builds", "F median (min-max) s", "peak PSS (MiB)"]
    head += ["index / text", "keys", "postings"]
    sources = _sources([b["dir"] for cell in builds.values() for b in cell["builds"]])
    note = "F = export + that backend's index + one trusted verification."
    return ["## Build cost", "", f"Sources: {sources}", "", *_table(head, rows), note, ""]


def _render_breakeven(host: str, be: dict[str, Any]) -> list[str]:
    rows = []
    for key, cell in be.items():
        n = cell["n_star"]
        saving, nstar = f"{cell['mean_saving_ms']:+.1f}", _nstar(n["point"])
        if "saving_interval_ms" in cell:
            lo_i, hi_i = cell["saving_interval_ms"]
            saving += f" ({lo_i:+.1f} to {hi_i:+.1f})"
            nstar += f" ({_nstar(n['low'])} to {_nstar(n['high'])})"
        rows.append([*key.split("|"), saving, nstar])
    head = ["corpus", "backend", "group", "mean saving (ms, 95% interval)", "N* (range)"]
    if any("saving_interval_ms" not in c for c in be.values()):
        head = ["corpus", "backend", "group", "mean saving (ms)", "N*"]
    return [f"## Break-even, {host}", "", *_table(head, rows)]


def _render_selectivity(sel: dict[str, Any]) -> list[str]:
    rows = []
    for key, cell in sorted(sel.items()):
        host, corpus, backend, _ = key.split("|")
        a = cell["all"]
        rows.append(
            [
                host,
                corpus,
                backend,
                str(cell["mismatches"]),
                f"{a['planned_or_empty']}/{a['queries']}",
                _f(a["median_candidate_fraction"], 4),
                _f(a["median_lookups"]),
                _f(a["median_decoded_bytes"]),
                f"`{cell['dir']}`",
            ]
        )
    head = [
        "host",
        "corpus",
        "backend",
        "mismatches",
        "planned or empty",
        "median candidate fraction",
    ]
    head += ["median lookups", "median decoded bytes", "source"]
    return ["## Selectivity (untimed stats pass of the G1 gates)", "", *_table(head, rows)]


def render(report: dict[str, Any]) -> str:
    """The report as Markdown; every table names its host and source directories."""
    lines = ["# Trigrep results", "", report["preamble"], ""]
    if report["voided"]:
        lines += [
            "Voided runs (samples not used): " + _sources([v["dir"] for v in report["voided"]]),
            "",
        ]
    for host, warm in report["warm"].items():
        lines += _render_warm(host, warm)
    for host, cold in report["cold"].items():
        lines += _render_cold(host, cold)
    for host, ctl in report["control"].items():
        lines += _render_control(host, ctl)
    lines += _render_builds(report["builds"])
    for host, be in report["breakeven"].items():
        lines += _render_breakeven(host, be)
    lines += _render_selectivity(report["selectivity"])
    return "\n".join(lines)


def build_report(root: Path, commits: set[str]) -> dict[str, Any]:
    """Every section, from the result directories measured at ``commits``."""

    def by_host(runs: list[Run]) -> dict[str, list[Run]]:
        out: dict[str, list[Run]] = defaultdict(list)
        for r in runs:
            out[r.host].append(r)
        return out

    warm_runs = load_runs(root, "warm_latency", commits)
    cold_runs = load_runs(root, "cold_latency", commits)
    control_runs = load_runs(root, "wrapper_control", commits)
    builds = build_section(result_dirs(root, "build_cost", commits))
    warm = {h: warm_section(rs) for h, rs in sorted(by_host(warm_runs).items())}
    cold = {h: cold_section(rs) for h, rs in sorted(by_host(cold_runs).items())}
    return {
        "commits": sorted(commits),
        "preamble": (
            "Generated by `analysis/report.py` from committed raw data at measuring commit(s) "
            + ", ".join(f"`{c[:7]}`" for c in sorted(commits))
            + ". Workload A is synthetic, drawn from each corpus's own identifiers, with "
            "equal-sized strata; any all-queries figure is a balanced synthetic mix. Hosts: "
            "`kaggle-cpu` is a dedicated Kaggle CPU session (fresh boot per run); `instabox-vm` "
            "is a shared cloud VM, "
            "whose load is recorded in each manifest."
        ),
        "voided": [
            {"dir": _rel(r.path), "reason": r.voided}
            for r in (*warm_runs, *cold_runs, *control_runs)
            if r.voided
        ],
        "warm": warm,
        "cold": cold,
        "control": {h: control_section(rs) for h, rs in sorted(by_host(control_runs).items())},
        "builds": builds,
        "breakeven": {
            **{f"{h} (warm)": breakeven_section(w, builds, h) for h, w in warm.items()},
            **{
                f"{h} (cold; repeated eviction, point values only)": breakeven_section(
                    c, builds, h, ranges=False
                )
                for h, c in cold.items()
            },
        },
        "selectivity": selectivity_section(result_dirs(root, "gate", commits)),
    }


def main() -> int:
    """CLI."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--commit",
        action="append",
        help=f"measuring commit(s); default: those listed in {COMMITS_FILE.name}",
    )
    parser.add_argument("--out", type=Path, default=ROOT / "results" / "report")
    args = parser.parse_args()
    listed = COMMITS_FILE.read_text(encoding="utf-8").split() if COMMITS_FILE.exists() else []
    commits = set(args.commit or listed)
    if not commits:
        parser.error(f"no measuring commit given and {COMMITS_FILE} lists none")
    report = build_report(ROOT, commits)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.json").write_text(
        json.dumps(report, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )
    (args.out / "report.md").write_text(render(report) + "\n", encoding="utf-8")
    sys.stdout.write(f"{args.out / 'report.md'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
