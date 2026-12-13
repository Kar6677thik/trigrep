"""The report's statistics and its selection of result directories."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest
from analysis.report import build_report, render
from analysis.stats import (
    Percentiles,
    break_even,
    break_even_range,
    mean_saving_interval,
    paired,
    quantile,
)
from hypothesis import given
from hypothesis import strategies as st

HEAD = "a" * 40
OTHER = "b" * 40
FINITE = st.floats(min_value=-1e6, max_value=1e6, allow_nan=False)


def test_quantile_matches_the_inclusive_method() -> None:
    assert quantile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.5
    assert quantile([5.0], 0.99) == 5.0
    assert quantile([1.0, 2.0, 3.0, 4.0, 5.0], 0.95) == pytest.approx(4.8)
    with pytest.raises(ValueError, match="no values"):
        quantile([], 0.5)


@given(st.lists(FINITE, min_size=1, max_size=50), st.floats(min_value=0, max_value=1))
def test_quantile_stays_within_the_values(values: list[float], q: float) -> None:
    assert min(values) <= quantile(values, q) <= max(values)


@given(st.lists(FINITE, min_size=1, max_size=50))
def test_percentiles_are_ordered(values: list[float]) -> None:
    p = Percentiles.of(values)
    assert p.n == len(values)
    assert p.p50 <= p.p95 <= p.p99


def test_paired_uses_only_shared_queries() -> None:
    base = {"q1": 10.0, "q2": 20.0, "q3": 5.0}
    sys_ = {"q1": 5.0, "q2": 40.0, "q4": 1.0}
    got = paired(base, sys_)
    assert got == {"queries": 2, "median_ratio": 1.25, "median_diff": 7.5, "baseline_faster": 1}


def test_break_even_is_never_without_a_saving() -> None:
    assert break_even(10.0, 0.0) is None
    assert break_even(10.0, -1.0) is None
    assert break_even(10.0, 3.0) == 4
    assert break_even(9.0, 3.0) == 3


def test_break_even_range_pairs_cost_with_bound() -> None:
    got = break_even_range([10.0, 12.0, 20.0], (2.0, 1.0, 4.0))
    assert got == {"point": 6, "low": 3, "high": 20}
    assert break_even_range([10.0], (2.0, -0.5, 4.0))["high"] == "unbounded"
    assert break_even_range([10.0], (-1.0, -2.0, -0.5)) == {
        "point": None,
        "low": None,
        "high": "unbounded",
    }


def test_saving_interval_is_seeded_and_brackets_the_mean() -> None:
    savings = [0.1 * i - 2.0 for i in range(40)]
    first = mean_saving_interval(savings, resamples=500)
    assert first == mean_saving_interval(savings, resamples=500)
    mean, lo, hi = first
    assert mean == pytest.approx(sum(savings) / len(savings))
    assert lo <= mean <= hi
    assert mean_saving_interval([3.0, 3.0], resamples=50) == (3.0, 3.0, 3.0)


# --- a synthetic results tree ------------------------------------------------------


def _write(
    d: Path, manifest: dict[str, Any], summary: dict[str, Any], rows: list[dict[str, Any]]
) -> None:
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (d / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (d / "samples.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _man(head: str = HEAD, host: str = "vm", dirty: bool = False) -> dict[str, Any]:
    return {"trigrep_head": head, "trigrep_dirty": dirty, "host_label": host}


# per query: rg, trigram, sparse milliseconds; q0 favours rg, the rest trigrep
TIMES = {"q0": (10.0, 30.0, 30.0), "q1": (200.0, 50.0, 40.0), "q2": (300.0, 60.0, 50.0)}
STRATUM = {"q0": "S1", "q1": "S1", "q2": "S8"}


def _latency_rows(experiment: str, scale: float = 1.0, **extra: Any) -> list[dict[str, Any]]:
    return [
        {
            "experiment": experiment,
            "run": 1,
            "corpus": "c",
            "id": q,
            "stratum": STRATUM[q],
            "system": system,
            "sample": sample,
            "wall_ns": int(ms * scale * 1e6) + sample,
            **extra,
        }
        for q, times in TIMES.items()
        for system, ms in zip(("rg", "trigrep[trigram]", "trigrep[sparse]"), times, strict=True)
        for sample in range(3)
    ]


def _build_row(backend: str, rep: int, *, exported: bool, index_s: float) -> dict[str, Any]:
    return {
        "corpus": "c",
        "backend": backend,
        "rep": rep,
        "exported": exported,
        "export_s": 4.0 if exported else 0.5,
        "index_s": index_s,
        "trusted_verify_s": 1.0,
        "peak_tree_pss_kb": 1024 * 100,
        "memory_gate_pass": True,
        "n_keys": 10,
        "n_postings": 20,
        "bytes": {"lookup.bin": 100, "postings.bin": 50},
        "bytes_share_of_text": {"lookup.bin": 0.1, "postings.bin": 0.05},
    }


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    res = tmp_path / "results"
    for run in (1, 2, 3):
        _write(
            res / "warm_latency" / f"t{run}-c-run{run}",
            _man(),
            {"corpus": "c", "run": run, "voided": None},
            [{**r, "run": run} for r in _latency_rows("warm_latency")],
        )
    # excluded: a pilot, another commit, a dirty tree; counted: a voided run
    _write(
        res / "warm_latency" / "t0-c-run1-pilot",
        _man(),
        {"corpus": "c", "run": 1},
        _latency_rows("w", 100),
    )
    _write(
        res / "warm_latency" / "t5-c-run1",
        _man(OTHER),
        {"corpus": "c", "run": 1},
        _latency_rows("w", 100),
    )
    _write(
        res / "warm_latency" / "t6-c-run1",
        _man(dirty=True),
        {"corpus": "c", "run": 1},
        _latency_rows("w", 100),
    )
    _write(
        res / "warm_latency" / "t7-c-run4",
        _man(),
        {"corpus": "c", "run": 4, "voided": "reset failed"},
        _latency_rows("w", 100),
    )
    _write(
        res / "cold_latency" / "t1-c-run1",
        _man(),
        {"corpus": "c", "run": 1, "voided": None},
        _latency_rows("cold_latency", 2.0, sectors_read=8),
    )
    ctl = [
        {"corpus": "c", "id": q, "stratum": STRATUM[q], "system": s, "wall_ns": int(ms * 1e6)}
        for q in TIMES
        for s, ms in (("C1", 20.0), ("C2", 110.0), ("C3", 70.0), ("C4", 120.0))
    ]
    _write(
        res / "wrapper_control" / "t1-c-run1",
        _man(),
        {"corpus": "c", "run": 1, "voided": None},
        ctl,
    )
    for rep in (1, 2, 3):
        _write(
            res / "build_cost" / f"b{rep}-tri",
            _man(),
            {},
            [_build_row("trigram", rep, exported=True, index_s=10)],
        )
        _write(
            res / "build_cost" / f"b{rep}-sp",
            _man(),
            {},
            [_build_row("sparse", rep, exported=False, index_s=40)],
        )
    gate_rows = [
        {
            "id": q,
            "stratum": STRATUM[q],
            "ordered": ordered,
            "outcome": "planned" if q != "q2" else "scan_plan_all",
            "candidates": 5,
            "lookups": 3,
            "stats": {"n_files": 100, "decoded_posting_bytes": 64},
        }
        for q in TIMES
        for ordered in (True, False)
    ]
    _write(
        res / "gate" / "g1-c-trigram",
        _man(),
        {
            "corpus": "c",
            "backend": "trigram",
            "mismatches": 0,
            "outcomes": {"planned": 2, "scan_plan_all": 1},
        },
        gate_rows,
    )
    return tmp_path


def test_report_selects_by_commit_and_skips_pilots(tree: Path) -> None:
    rep = build_report(tree, {HEAD})
    warm = rep["warm"]["vm"]["c"]
    assert warm["runs"] == [1, 2, 3]
    assert [v["dir"] for v in rep["voided"]] == ["results/warm_latency/t7-c-run4"]
    # q0 is the one query rg wins
    assert warm["paired"]["all|trigrep[trigram]"]["baseline_faster"] == 1
    assert warm["paired"]["S8|trigrep[sparse]"]["queries"] == 1
    assert warm["percentiles"]["1"]["all|rg"]["n"] == 9


def test_build_cost_uses_the_fresh_export_for_both_backends(tree: Path) -> None:
    builds = build_report(tree, {HEAD})["builds"]
    assert builds["vm|c|trigram"]["fixed_s"]["median"] == 4.0 + 10 + 1
    assert builds["vm|c|sparse"]["fixed_s"]["median"] == 4.0 + 40 + 1
    assert builds["vm|c|sparse"]["builds"][0]["index_bytes"] == 150


def test_break_even_from_mean_saving(tree: Path) -> None:
    be = build_report(tree, {HEAD})["breakeven"]["vm (warm)"]
    s8 = be["c|trigram|S8"]
    # saving on q2 is 240 ms per query; F = 15 s
    assert s8["mean_saving_ms"] == pytest.approx(240.0, abs=0.01)
    assert s8["n_star"]["point"] == math.ceil(15 / 0.24)
    s1 = be["c|trigram|S1"]
    assert s1["queries"] == 2


def test_control_and_selectivity(tree: Path) -> None:
    rep = build_report(tree, {HEAD})
    ctl = rep["control"]["vm"]["c"]
    assert ctl["wrapper_cost_C2_vs_C1"]["median_ratio"] == pytest.approx(5.5)
    sel = rep["selectivity"]["vm|c|trigram|g1-c-trigram"]["all"]
    assert sel["planned_or_empty"] == 2
    assert sel["median_candidate_fraction"] == 0.05
    assert sel["median_decoded_bytes"] == 64


def test_render_names_hosts_and_sources(tree: Path) -> None:
    md = render(build_report(tree, {HEAD}))
    assert "## Warm latency, vm (balanced synthetic workload A)" in md
    assert "`results/warm_latency/t1-c-run1`" in md
    assert "## Break-even, vm (warm)" in md
    assert "pilot" not in md


def test_cold_break_even_is_point_only(tree: Path) -> None:
    be = build_report(tree, {HEAD})["breakeven"]
    cold = next(v for k, v in be.items() if k.startswith("vm (cold"))
    cell = cold["c|trigram|S8"]
    assert "saving_interval_ms" not in cell
    # cold times are doubled in the fixture: q2 saves 480 ms against F = 15 s
    assert cell["n_star"] == {"point": math.ceil(15 / 0.48)}
    assert "| mean saving (ms) | N* |" in render(build_report(tree, {HEAD}))
