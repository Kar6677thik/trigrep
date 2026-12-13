"""Experiment ``import_time`` (backs ADR-0003): start-up cost of the two runtime stacks.

Times fresh interpreter launches that import (a) trigrep's stdlib-only search
path and (b) the stack the engineering rules name by default (Typer,
pydantic-settings, structlog), installed into a throwaway virtualenv. Also
records ``python -c pass`` as the floor.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from bench.manifest import manifest, utc_stamp

ALT_PACKAGES = ["typer==0.20.0", "pydantic-settings==2.12.0", "structlog==25.5.0"]
WARMUPS = 3
SAMPLES = 30


def _time(argv: list[str]) -> list[float]:
    for _ in range(WARMUPS):
        subprocess.run(argv, check=True, capture_output=True)
    out = []
    for _ in range(SAMPLES):
        t0 = time.perf_counter_ns()
        subprocess.run(argv, check=True, capture_output=True)
        out.append((time.perf_counter_ns() - t0) / 1e6)
    return out


def _summary(ms: list[float]) -> dict[str, float]:
    qs = statistics.quantiles(ms, n=100)
    return {"p50_ms": statistics.median(ms), "p95_ms": qs[94], "min_ms": min(ms), "max_ms": max(ms)}


def main() -> int:
    """CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host-label", required=True)
    args = parser.parse_args()
    py = sys.executable
    with tempfile.TemporaryDirectory() as tmp:
        venv = Path(tmp) / "alt"
        subprocess.run(["uv", "venv", "-q", "--python", py, str(venv)], check=True)
        alt_py = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        subprocess.run(
            ["uv", "pip", "install", "-q", "--python", str(alt_py), *ALT_PACKAGES], check=True
        )
        cases = {
            "floor: python -c pass": [py, "-c", "pass"],
            "trigrep search path (stdlib only)": [
                py,
                "-c",
                "import trigrep.entrypoints.cli, trigrep.bootstrap, trigrep.application.search",
            ],
            "alternative: typer + pydantic_settings + structlog": [
                str(alt_py),
                "-c",
                "import typer, pydantic_settings, structlog",
            ],
        }
        samples = {name: _time(argv) for name, argv in cases.items()}
    results = {name: _summary(ms) for name, ms in samples.items()}
    out = ROOT / "results" / "import_time" / utc_stamp()
    out.mkdir(parents=True)
    with (out / "samples.jsonl").open("w") as fh:
        for name, ms in samples.items():
            for value in ms:
                fh.write(json.dumps({"case": name, "wall_ms": value}) + "\n")
    (out / "summary.json").write_text(json.dumps(results, indent=2) + "\n")
    (out / "command.txt").write_text(" ".join(["python", *sys.argv]) + "\n")
    extra = {"warmups": WARMUPS, "samples": SAMPLES, "alt_packages": ALT_PACKAGES}
    (out / "manifest.json").write_text(
        json.dumps(manifest(args.host_label, extra), indent=2) + "\n"
    )
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
