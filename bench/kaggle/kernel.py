"""Run benchmark experiments on a Kaggle CPU session (a dedicated, single-tenant host).

``bench/kaggle/push.py`` fills in COMMIT and PLAN and pushes this file as a
private kernel. The session clones the repository at COMMIT, installs the locked
environment and the pinned ripgrep, and fetches the corpora the plan names. The plan
then builds indexes (measured, with seal records kept outside the snapshot, as
CI does: ADR-0002), gates them, and runs experiments inside trusted sessions.
A session is a fresh boot, so each warm run gets its own. The result files the
session wrote are copied to /kaggle/working/out for download.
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
PLAN: list[list[str]] = json.loads("""__PLAN__""")  # steps, see step_argv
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


def copy_new_results(repo: Path) -> None:
    """Copy the files under results/ that this session wrote, not the committed ones."""
    listing = subprocess.run(
        ["git", "ls-files", "-z", "--others", "results"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for name in filter(None, listing.split("\0")):
        (OUT / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(repo / name, OUT / name)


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
    sh(py, "scripts/fetch_corpus.py", *sorted({step[1] for step in PLAN}), cwd=repo)
    setup = {"drop_caches": can_drop_caches(), "setup_s": time.time() - t0}
    (OUT / "setup.json").write_text(json.dumps(setup, indent=2))

    status = []
    for step in PLAN:
        r0 = time.time()
        argv = step_argv(py, step)
        try:
            sh(*argv, cwd=repo)
            ok = True
        except RuntimeError as exc:
            print("FAILED", exc, flush=True)
            ok = False
        status.append({"step": step, "ok": ok, "seconds": time.time() - r0})
        copy_new_results(repo)
        if (repo / "kaggle-seals").exists():
            shutil.copytree(repo / "kaggle-seals", OUT / "seals", dirs_exist_ok=True)
        (OUT / "status.json").write_text(json.dumps(status, indent=2))
        if not ok and step[0] in {"build", "gate"}:
            break  # nothing is timed on an index that was not built or did not pass its gate
    return 0 if all(s["ok"] for s in status) else 1


def step_argv(py: str, step: list[str]) -> list[str]:
    """One plan step as a command line.

    ``["build", corpus, backend, "fresh"|"reuse", rep]``: a measured build (SPEC 6.9)
    into indexes/<corpus>, its seal record written to kaggle-seals/; ``rep`` (default 1)
    numbers the session's build among the repetitions.
    ``["gate", corpus, backend]``: G1 on that index against that seal record.
    ``["session_pilot", corpus, backend, *extra]``: ``scripts/pilot_session.py``.
    ``[experiment, corpus, run, *extra]``: ``bench/run.py``.
    """
    kind, corpus = step[0], step[1]
    if kind == "build":
        backend, export, rep = step[2], step[3], (step[4:] or ["1"])[0]
        argv = [py, "scripts/measure_build.py", "--corpus", corpus, "--backend", backend]
        argv += ["--out", "indexes", "--seal-dir", "kaggle-seals", "--host-label", HOST]
        argv += ["--rep", rep]
        return [*argv, "--fresh"] if export == "fresh" else argv
    if kind == "gate":
        backend = step[2]
        argv = [py, "scripts/gate.py", "--corpus", corpus, "--index", f"indexes/{corpus}"]
        argv += ["--backend", backend, "--expect", f"kaggle-seals/{corpus}-{backend}.json"]
        return [*argv, "--host-label", HOST]
    if kind == "session_pilot":
        argv = [py, "scripts/pilot_session.py", "--corpus", corpus, "--backend", step[2]]
        argv += ["--index", f"indexes/{corpus}", "--seal-dir", "kaggle-seals"]
        return [*argv, "--host-label", HOST, *step[3:]]
    run, extra = step[2], step[3:]
    argv = [py, "bench/run.py", "--experiment", f"experiments/{kind}.toml"]
    argv += ["--corpus", corpus, "--index", f"indexes/{corpus}", "--host-label", HOST]
    return [*argv, "--run", run, "--seal-dir", "kaggle-seals", *extra]


if __name__ == "__main__":
    sys.exit(main())
