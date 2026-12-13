"""The benchmark runner's pure parts: query selection, block order, agreement checks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from bench.run import (
    SYSTEMS,
    Experiment,
    RunVoided,
    block_order,
    check_block,
    select_rows,
    sorted_digest,
)

ROOT = Path(__file__).resolve().parents[2]


def _rows() -> list[dict[str, Any]]:
    return [{"id": f"q-{s}-{i}", "stratum": s} for s in ("S1", "S2") for i in range(5)]


def test_selection() -> None:
    rows = _rows()
    assert select_rows(rows, "all", []) == rows
    assert [r["id"] for r in select_rows(rows, "control", [])] == [
        "q-S1-0",
        "q-S1-1",
        "q-S1-2",
        "q-S2-0",
        "q-S2-1",
        "q-S2-2",
    ]
    assert [r["id"] for r in select_rows(rows, "cold_ids", ["q-S2-4", "q-S1-0"])] == [
        "q-S1-0",
        "q-S2-4",
    ]
    with pytest.raises(ValueError, match="queries must be"):
        select_rows(rows, "some", [])


def test_block_order_is_seeded_and_a_permutation() -> None:
    systems = ["rg", "trigrep[trigram]", "trigrep[sparse]"]
    a = block_order(1729, 1, "cpython", "q", 0, systems)
    assert a == block_order(1729, 1, "cpython", "q", 0, systems)
    assert sorted(a) == sorted(systems)
    orders = {tuple(block_order(1729, 1, "cpython", f"q{i}", 0, systems)) for i in range(40)}
    assert len(orders) > 1


def _sample(system: str, out: bytes, code: int = 0) -> dict[str, Any]:
    return {
        "id": "q",
        "system": system,
        "exit": code,
        "stdout_sorted_sha256": sorted_digest(out),
        "stderr_sha256": None,
    }


def test_check_block() -> None:
    check_block([_sample("rg", b"a\nb\n"), _sample("trigrep[trigram]", b"b\na\n")])
    with pytest.raises(RunVoided, match="differs"):
        check_block([_sample("rg", b"a\n"), _sample("trigrep[sparse]", b"")])
    with pytest.raises(RunVoided, match="differs"):
        check_block([_sample("C1", b"a\n"), _sample("C2", b"a\n", code=1)])


@pytest.mark.parametrize("name", ["warm_latency", "cold_latency", "wrapper_control"])
def test_committed_experiments_load(name: str) -> None:
    exp = Experiment.load(ROOT / "experiments" / f"{name}.toml")
    assert exp.name == name
    assert set(exp.systems) <= set(SYSTEMS)
