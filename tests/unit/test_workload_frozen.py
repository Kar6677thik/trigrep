"""Workload A is frozen by SHA-256 (SPEC 6.3); a change needs an ADR and a new hash."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

WORKLOADS = Path(__file__).resolve().parents[2] / "workloads" / "A"
MANIFEST = json.loads((WORKLOADS / "MANIFEST.json").read_text(encoding="utf-8"))
COLD = json.loads((WORKLOADS / "cold_ids.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("corpus", sorted(MANIFEST))
def test_workload_matches_its_frozen_hash(corpus: str) -> None:
    entry = MANIFEST[corpus]
    data = (WORKLOADS / entry["file"]).read_bytes()
    assert hashlib.sha256(data).hexdigest() == entry["sha256"]
    rows = [json.loads(line) for line in data.decode().splitlines()]
    assert len({(r["pattern"], tuple(r["flags"])) for r in rows}) == len(rows)
    assert {r["id"] for r in rows} >= set(COLD[corpus])
    assert entry["synthetic"] is True
