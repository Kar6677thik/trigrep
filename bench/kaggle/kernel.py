"""Run benchmark experiments on a Kaggle CPU session (a dedicated, single-tenant host).

``bench/kaggle/push.py`` fills in COMMIT and PLAN and pushes this file as a
private kernel. The session clones the repository at COMMIT, installs the locked
environment and the pinned ripgrep, fetches both pinned corpora, builds both
backends, and keeps the seal records it wrote outside the snapshot, as CI does
(ADR-0002). Each experiment then runs inside a trusted session against them.
Everything is copied to /kaggle/working/out for download.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

COMMIT = "__COMMIT__"
PLAN: list[list[str]] = json.loads("""__PLAN__""")  # [experiment, corpus, run, extra args...]
REPO = "https://github.com/Kar6677thik/trigrep.git"
WORK = Path("/kaggle/temp/trigrep") if Path("/kaggle").exists() else Path("/tmp/trigrep")  # noqa: S108
OUT = Path("/kaggle/working/out") if Path("/kaggle").exists() else WORK / "out"
HOST = "kaggle-cpu"


def sh(*argv: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    """Run a command, echo it, and fail loudly."""
    print("+", " ".join(argv), flush=True)
    res = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    print(res.stdout[-4000:], res.stderr[-4000:], sep="\n", flush=True)
    if res.returncode != 0:
        msg = f"{argv[0]} exited {res.returncode}"
        raise RuntimeError(msg)
    return res.stdout


def can_drop_caches() -> bool:
    """Whether this container may write /proc/sys/vm/drop_caches."""
    if sys.platform == "win32":
        return False
    try:
        os.sync()
        Path("/proc/sys/vm/drop_caches").write_text("3\n")
    except OSError as exc:
        print("drop_caches unavailable:", exc, flush=True)
        return False
    return True


def main() -> int:
    """Set up, build, run the plan, collect."""
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    repo = WORK / "repo"
    if not repo.exists():
        sh("git", "clone", "--quiet", REPO, str(repo))
    sh("git", "checkout", "--quiet", COMMIT, cwd=repo)
    sh(sys.executable, "-m", "pip", "install", "--quiet", "uv==0.12.23")
    uv = [sys.executable, "-m", "uv"]
    sh(*uv, "sync", "--locked", "--python", "3.12", cwd=repo)
    py = str(repo / ".venv" / "bin" / "python")
    sh(py, "scripts/fetch_ripgrep.py", cwd=repo)
    sh(py, "scripts/fetch_corpus.py", "--all", cwd=repo)
    builds: dict[str, float] = {}
    setup = {"drop_caches": can_drop_caches(), "setup_s": time.time() - t0, "builds": builds}

    corpora = sorted({row[1] for row in PLAN})
    for corpus in corpora:
        commit = sh(py, "scripts/fetch_corpus.py", "--print-commit", corpus, cwd=repo).strip()
        for backend in ("trigram", "sparse"):
            b0 = time.time()
            sh(
                str(repo / ".venv" / "bin" / "trigrep"), "index",
                "--repo", f"corpora/{corpus}.git", "--commit", commit,
                "--out", f"indexes/{corpus}", "--backend", backend, "--workers", "3",
                "--seal-out", f"kaggle-seals/{corpus}-{backend}.json",
                cwd=repo,
            )  # fmt: skip
            builds[f"{corpus}-{backend}"] = time.time() - b0
    shutil.copytree(repo / "kaggle-seals", OUT / "seals", dirs_exist_ok=True)
    (OUT / "setup.json").write_text(json.dumps(setup, indent=2))

    status = []
    for experiment, corpus, run, *extra in PLAN:
        r0 = time.time()
        argv = [py, "bench/run.py", "--experiment", f"experiments/{experiment}.toml"]
        argv += ["--corpus", corpus, "--index", f"indexes/{corpus}", "--host-label", HOST]
        argv += ["--run", run, "--seal-dir", "kaggle-seals", *extra]
        try:
            sh(*argv, cwd=repo)
            ok = True
        except RuntimeError as exc:
            print("FAILED", exc, flush=True)
            ok = False
        status.append({"experiment": experiment, "corpus": corpus, "run": run, "extra": extra,
                       "ok": ok, "seconds": time.time() - r0})  # fmt: skip
        shutil.copytree(repo / "results", OUT / "results", dirs_exist_ok=True)
        (OUT / "status.json").write_text(json.dumps(status, indent=2))
    return 0 if all(s["ok"] for s in status) else 1


if __name__ == "__main__":
    sys.exit(main())
