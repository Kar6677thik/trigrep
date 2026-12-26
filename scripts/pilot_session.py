"""Experiment ``session_pilot``: what start-up costs, and what a persistent process would save.

A pilot that sizes milestone M5; its numbers are not benchmark results. For each
chosen query it times, in seeded order inside a trusted session: ripgrep; the
CLI as installed for development; the CLI in a virtualenv without development
packages (whose ``.pth`` files run at every start); and a throwaway prototype of
a persistent process, reached from a Python client, from a C client and from an
already running caller. The prototype keeps the index open, checks the ripgrep
pin once, and hands the client's own stdout and stderr to ripgrep. Every output
must hold the same records as ripgrep's. Linux only.

Queries are the first N of each stratum of workload A (synthetic), or for the
``linux`` corpus, which has no workload, the hand-picked list below. A hand-picked
query whose reference output exceeds the spool cap is dropped before any timing
and listed in the summary.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from bench.clock import require_fine_clock
from bench.manifest import manifest, utc_stamp
from bench.run import (
    SPOOL_CAP_BYTES,
    SYSTEMS,
    Launch,
    Spool,
    base_env,
    first_per_stratum,
    sorted_digest,
    trigrep_argv,
    trusted_verify,
)

from trigrep.application.search import SearchRequest
from trigrep.bootstrap import search_use_case
from trigrep.settings import Settings

SEED = 1729
WARMUPS = 2
SAMPLES = 5
FLOOR_SAMPLES = 30
MAX_REQUEST = 1 << 16
READY_TIMEOUT_S = 30.0
HAND_PICKED: list[tuple[list[str], str]] = [
    (["-F"], "kmem_cache_create_usercopy"),
    (["-F"], "EXPORT_SYMBOL_NS_GPL"),
    (["-F"], "zz_absent_identifier_qx"),
    (["-F", "-i"], "SPIN_LOCK_IRQSAVE_NESTED"),
    ([], r"static int [a-z0-9_]+_probe_of\("),
    ([], r"(kzalloc|kcalloc)_node\("),
    (["-F"], "EINVAL"),
    ([], r"\b[a-z]{24}\b"),
]
SEARCH_IMPORTS = (
    "import trigrep.entrypoints.cli, trigrep.application.search, trigrep.bootstrap, "
    "trigrep.settings"
)
PY_CLIENT = """\
import os, socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
s.connect(sys.argv[1])
socket.send_fds(s, [b"\\0".join(os.fsencode(a) for a in sys.argv[2:])], [1, 2])
sys.exit(int(s.recv(16) or b"2"))
"""
C_CLIENT = r"""
#include <string.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>
int main(int argc, char **argv) {
  static char buf[65536]; size_t n = 0;
  for (int i = 2; i < argc; i++) {
    size_t l = strlen(argv[i]);
    if (n + l + 1 > sizeof buf) return 2;
    if (i > 2) buf[n++] = 0;
    memcpy(buf + n, argv[i], l); n += l;
  }
  struct sockaddr_un a = {.sun_family = AF_UNIX};
  strncpy(a.sun_path, argv[1], sizeof a.sun_path - 1);
  int s = socket(AF_UNIX, SOCK_SEQPACKET, 0);
  if (s < 0 || connect(s, (struct sockaddr *)&a, sizeof a)) return 2;
  int fds[2] = {1, 2}; char ctl[CMSG_SPACE(sizeof fds)]; memset(ctl, 0, sizeof ctl);
  struct iovec v = {buf, n};
  struct msghdr m = {.msg_iov = &v, .msg_iovlen = 1, .msg_control = ctl,
                     .msg_controllen = sizeof ctl};
  struct cmsghdr *c = CMSG_FIRSTHDR(&m);
  c->cmsg_level = SOL_SOCKET; c->cmsg_type = SCM_RIGHTS; c->cmsg_len = CMSG_LEN(sizeof fds);
  memcpy(CMSG_DATA(c), fds, sizeof fds);
  if (sendmsg(s, &m, 0) < 0) return 2;
  char r[16] = {0};
  return read(s, r, 15) > 0 ? atoi(r) : 2;
}
"""


def serve(sock_path: str, index: Path, backend: str) -> int:
    """The prototype: one request at a time, ripgrep writing to the client's own files."""
    if sys.platform == "win32":
        return 2
    search, reader = search_use_case(index, backend, Settings.from_env(), capture=False)
    saved = os.dup(1), os.dup(2)
    with reader, socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as srv:
        srv.bind(sock_path)
        srv.listen(8)
        while True:
            conn, _ = srv.accept()
            with conn:
                data, fds, _, _ = socket.recv_fds(conn, MAX_REQUEST, 2)
                if data == b"quit" or len(fds) != 2:
                    return 0
                for fd, target in zip(fds, (1, 2), strict=True):
                    os.dup2(fd, target)
                    os.close(fd)
                *flags, _, pattern = (os.fsdecode(a) for a in data.split(b"\0"))
                request = SearchRequest(
                    pattern=pattern,
                    fixed="-F" in flags,
                    ignore_case="-i" in flags,
                    scan_flags=tuple(f for f in flags if f not in {"-F", "-i"}),
                    ordered=False,
                )
                code = search.run(request).result.exit_code
                for fd, target in zip(saved, (1, 2), strict=True):
                    os.dup2(fd, target)
                conn.send(str(code).encode())


def start_server(
    script: Path, sock: Path, corpus: str, index: Path, backend: str
) -> subprocess.Popen[bytes]:
    """Run ``script --serve`` and wait until it listens; the script fixes which source it uses."""
    argv = [sys.executable, str(script), "--serve", str(sock), "--corpus", corpus]
    server = subprocess.Popen(
        [*argv, "--index", str(index), "--backend", backend], env=pinned_env()
    )
    t0 = time.perf_counter()
    while not sock.exists():
        if server.poll() is not None or time.perf_counter() - t0 > READY_TIMEOUT_S:
            server.kill()
            raise SystemExit("the prototype did not start")
        time.sleep(0.01)
    return server


def pinned_env() -> dict[str, str]:
    """This checkout's ripgrep, also for a baseline checkout that has none of its own."""
    settings = Settings.from_env()
    return {
        **base_env(),
        "TRIGREP_RG_PATH": str(settings.rg_path),
        "TRIGREP_RG_LOCK": str(settings.rg_lock),
    }


def held_call(sock_path: str, args: list[str], spool: Path) -> tuple[int, int, bytes, bytes]:
    """The same request from a process that is already running, such as an editor or an agent."""
    if sys.platform == "win32":
        raise SystemExit("Linux only")
    out_path, err_path = spool / "held-out", spool / "held-err"
    with out_path.open("wb") as out, err_path.open("wb") as err:
        t0 = time.perf_counter_ns()
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as s:
            s.connect(sock_path)
            payload = b"\0".join(os.fsencode(a) for a in args)
            socket.send_fds(s, [payload], [out.fileno(), err.fileno()])
            code = int(s.recv(16) or b"2")
        wall = time.perf_counter_ns() - t0
    return wall, code, out_path.read_bytes(), err_path.read_bytes()


def clean_venv(where: Path, src: Path = ROOT / "src") -> list[str]:
    """A console script in a virtualenv that holds trigrep and nothing else."""
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(where)], check=True)
    site = next((where / "lib").glob("python*/site-packages"))
    (site / "trigrep.pth").write_text(f"{src}\n", encoding="utf-8")
    script = where / "trigrep"
    script.write_text(
        "import sys\nfrom trigrep.entrypoints.cli import main\nsys.exit(main())\n",
        encoding="utf-8",
    )
    return [str(where / "bin" / "python"), str(script)]


def load_rows(corpus: str, per_stratum: int) -> list[dict[str, Any]]:
    """Workload A queries, or the hand-picked list for a corpus without a workload."""
    path = ROOT / "workloads" / "A" / f"{corpus}.jsonl"
    if path.exists():
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
        return first_per_stratum(rows, per_stratum)
    return [
        {"id": f"{corpus}-hand-{i}", "stratum": "hand-picked", "flags": f, "pattern": p}
        for i, (f, p) in enumerate(HAND_PICKED)
    ]


def screen(rows: list[dict[str, Any]], index: Path, settings: Settings) -> list[dict[str, Any]]:
    """Rows whose reference output fits under the spool cap, as workload A was screened."""
    kept = []
    for row in rows:
        launch = SYSTEMS["rg"](index, settings, row)
        with subprocess.Popen(
            launch.argv,
            cwd=launch.cwd,
            env=launch.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as proc:
            assert proc.stdout is not None  # noqa: S101
            size = 0
            while size < SPOOL_CAP_BYTES and (chunk := proc.stdout.read(1 << 20)):
                size += len(chunk)
            if size < SPOOL_CAP_BYTES:
                kept.append(row)
            else:
                proc.kill()
    return kept


def floors(clean_py: str, spool: Spool) -> list[dict[str, Any]]:
    """Interpreter and import cost alone, in seeded order, plus one import trace."""
    dev = sys.executable
    src = f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r}); "
    cases = {
        "python -I -S -c pass": [dev, "-I", "-S", "-c", "pass"],
        "python -c pass (dev venv)": [dev, "-c", "pass"],
        "python -c pass (clean venv)": [clean_py, "-c", "pass"],
        "search imports (dev venv)": [dev, "-c", SEARCH_IMPORTS],
        "search imports (clean venv)": [clean_py, "-c", SEARCH_IMPORTS],
        "search imports (-I -S)": [dev, "-I", "-S", "-c", src + SEARCH_IMPORTS],
    }
    rng = random.Random(SEED)
    out = []
    for i in range(WARMUPS + FLOOR_SAMPLES):
        names = list(cases)
        rng.shuffle(names)
        for name in names:
            wall, code, _, err = spool.time(Launch(cases[name], ROOT, base_env()))
            if code != 0:
                raise SystemExit(f"{name} failed: {err.decode(errors='replace')}")
            if i >= WARMUPS:
                out.append({"kind": "floor", "case": name, "sample": i - WARMUPS, "wall_ns": wall})
    return out


def main() -> int:  # noqa: PLR0915 - straight-line driver
    """CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--backend", default="trigram")
    parser.add_argument("--per-stratum", type=int, default=3)
    parser.add_argument("--host-label")
    parser.add_argument("--seal-dir", type=Path, default=ROOT / "results" / "seals")
    parser.add_argument(
        "--baseline", metavar="REV", help="also time this commit's CLI and session, interleaved"
    )
    parser.add_argument("--serve", metavar="SOCKET", help="internal: run the prototype")
    args = parser.parse_args()
    index = args.index.resolve()
    if args.serve:
        return serve(args.serve, index, args.backend)
    if args.host_label is None:
        parser.error("--host-label is required")
    require_fine_clock()
    before = trusted_verify(index, args.corpus, args.seal_dir.resolve(), [args.backend])
    settings = Settings.from_env()
    drawn = load_rows(args.corpus, args.per_stratum)
    rows = screen(drawn, index, settings)
    dropped = [r["id"] for r in drawn if r not in rows]
    samples: list[dict[str, Any]] = []
    # output goes to tmpfs; executables beside the index, as tmpfs may be mounted noexec
    with (
        tempfile.TemporaryDirectory(dir="/dev/shm") as tmpfs,
        tempfile.TemporaryDirectory(dir=index.parent) as tmp,
    ):
        work = Path(tmp)
        spool = Spool(Path(tmpfs) / "spool")
        clean = clean_venv(work / "venv")
        (work / "client.py").write_text(PY_CLIENT, encoding="utf-8")
        (work / "client.c").write_text(C_CLIENT, encoding="utf-8")
        subprocess.run(
            ["gcc", "-O2", "-static", "-o", str(work / "client"), str(work / "client.c")],
            check=True,
        )
        samples += floors(clean[0], spool)
        trace = subprocess.run(
            [clean[0], "-X", "importtime", "-c", SEARCH_IMPORTS],
            capture_output=True,
            text=True,
            check=True,
        ).stderr
        sock = str(Path(tmpfs) / "s")
        old_tree, old_sock = work / "baseline", Path(tmpfs) / "s0"
        served = (args.corpus, index, args.backend)
        servers = [start_server(Path(__file__).resolve(), Path(sock), *served)]
        git = ["git", "-C", str(ROOT), "worktree"]
        try:
            old_cli: list[str] = []
            if args.baseline:
                subprocess.run([*git, "add", "--detach", str(old_tree), args.baseline], check=True)
                old_cli = clean_venv(work / "venv0", old_tree / "src")
                script = old_tree / "scripts" / "pilot_session.py"
                servers.append(start_server(script, old_sock, *served))
            rng = random.Random(SEED)
            for row in rows:
                query = [*row["flags"], "-e", row["pattern"]]
                cli = ["search", "--index", str(index), "--backend", args.backend, "--unordered"]
                tree, env = index / "tree", pinned_env()
                launches: dict[str, Launch | None] = {
                    "rg": SYSTEMS["rg"](index, settings, row),
                    "cli": Launch([*trigrep_argv(), *cli, *query], tree, env),
                    "cli_clean_venv": Launch([*clean, *cli, *query], tree, env),
                    "session_python_client": Launch(
                        [clean[0], "-I", "-S", str(work / "client.py"), sock, *query], tree, env
                    ),
                    "session_c_client": Launch([str(work / "client"), sock, *query], tree, env),
                    "session_open_caller": None,
                }
                if args.baseline:
                    launches["baseline_cli_clean_venv"] = Launch(
                        [*old_cli, *cli, *query], tree, env
                    )
                    launches["baseline_session_open_caller"] = None
                order = list(launches)
                rng.shuffle(order)
                want: tuple[int, str] | None = None
                for system in order:
                    launch = launches[system]
                    for i in range(WARMUPS + SAMPLES):
                        wall, code, stdout, stderr = (
                            held_call(
                                str(old_sock) if system.startswith("baseline") else sock,
                                query,
                                spool.root,
                            )
                            if launch is None
                            else spool.time(launch)
                        )
                        got = (code, sorted_digest(stdout))
                        want = want or got
                        if got != want:
                            raise SystemExit(f"{system} differs on {row['id']}: {stderr[:300]!r}")
                        if i >= WARMUPS:
                            samples.append(
                                {
                                    **{k: row[k] for k in ("id", "stratum", "flags", "pattern")},
                                    "kind": "query",
                                    "system": system,
                                    "sample": i - WARMUPS,
                                    "wall_ns": wall,
                                    "exit": code,
                                    "stdout_bytes": len(stdout),
                                }
                            )
        finally:
            for server in servers:
                server.terminate()
                server.wait()
            if old_tree.exists():
                subprocess.run([*git, "remove", "--force", str(old_tree)], check=True)
    require_fine_clock()
    after = trusted_verify(index, args.corpus, args.seal_dir.resolve(), [args.backend])

    def p50(rows_: list[dict[str, Any]]) -> float:
        return round(float(statistics.median(r["wall_ns"] for r in rows_)) / 1e6, 2)

    queries = [s for s in samples if s["kind"] == "query"]
    systems = sorted({s["system"] for s in queries})
    summary = {
        "corpus": args.corpus,
        "backend": args.backend,
        "baseline": args.baseline,
        "queries": len(rows),
        "dropped_over_spool_cap": dropped,
        "floors_p50_ms": {
            c: p50([s for s in samples if s.get("case") == c])
            for c in sorted({s["case"] for s in samples if s["kind"] == "floor"})
        },
        "all_p50_ms": {y: p50([s for s in queries if s["system"] == y]) for y in systems},
        "per_query_p50_ms": {
            r["id"]: {
                y: p50([s for s in queries if s["id"] == r["id"] and s["system"] == y])
                for y in systems
            }
            for r in rows
        },
        "trusted_verify_before": before,
        "trusted_verify_after": after,
    }
    out = ROOT / "results" / "session_pilot" / f"{utc_stamp()}-{args.corpus}-{args.backend}"
    out.mkdir(parents=True)
    with (out / "samples.jsonl").open("w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(s) + "\n" for s in samples)
    (out / "importtime.txt").write_text(trace, encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (out / "command.txt").write_text(" ".join(["python", *sys.argv]) + "\n", encoding="utf-8")
    extra = {"seed": SEED, "warmups": WARMUPS, "samples": SAMPLES}
    (out / "manifest.json").write_text(
        json.dumps(manifest(args.host_label, extra), indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
