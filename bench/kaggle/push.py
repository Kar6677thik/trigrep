r"""Push ``bench/kaggle/kernel.py`` as a private Kaggle CPU kernel for one commit and plan.

    python bench/kaggle/push.py --slug trigrep-bench-pilot --commit <sha> \\
        --plan '[["build", "cpython", "trigram", "fresh"], ["gate", "cpython", "trigram"],
                 ["warm_latency", "cpython", "1", "--per-stratum", "1", "--label", "pilot"]]'

Fetch the results afterwards with ``kaggle kernels output <user>/<slug> -p <dir>``.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> int:
    """CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slug", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--plan", required=True, help="JSON list of steps (bench/kaggle/kernel.py)")
    parser.add_argument(
        "--user", default=None, help="Kaggle user name (default: from the CLI config)"
    )
    args = parser.parse_args()
    plan = json.loads(args.plan)
    user = (
        args.user or json.loads((Path.home() / ".kaggle" / "kaggle.json").read_text())["username"]
    )
    source = (HERE / "kernel.py").read_text(encoding="utf-8")
    source = source.replace("__COMMIT__", args.commit).replace("__PLAN__", json.dumps(plan))
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "kernel.py").write_text(source, encoding="utf-8")
        meta = {
            "id": f"{user}/{args.slug}",
            "title": args.slug,
            "code_file": "kernel.py",
            "language": "python",
            "kernel_type": "script",
            "is_private": True,
            "enable_gpu": False,
            "enable_tpu": False,
            "enable_internet": True,
            "dataset_sources": [],
            "competition_sources": [],
            "kernel_sources": [],
        }
        (Path(tmp) / "kernel-metadata.json").write_text(
            json.dumps(meta, indent=2), encoding="utf-8"
        )
        return subprocess.run(["kaggle", "kernels", "push", "-p", tmp], check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
