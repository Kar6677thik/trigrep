"""``trigrep`` command line: parse, call one use case, write bytes, exit like ripgrep."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from trigrep import __version__
from trigrep.domain.errors import TrigrepError, UsageError

_STARTED = time.perf_counter()
EXIT_ERROR = 2
BACKENDS = ["trigram", "sparse"]
SCAN_ONLY_FLAGS = ("-v", "-w", "-x", "-S", "-l", "-c", "-o")
_log = logging.getLogger("trigrep")


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(
            {"level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        )


class _Parser(argparse.ArgumentParser):
    """Usage errors exit 2, which is also ripgrep's error status."""

    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        sys.stderr.write(f"trigrep: error: {message}\n")
        sys.exit(EXIT_ERROR)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="trigrep", description=__doc__)
    parser.add_argument("--version", action="version", version=f"trigrep {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    idx = sub.add_parser("index", help="export a commit and build one backend's index")
    idx.add_argument("--repo", type=Path, required=True)
    idx.add_argument("--commit", required=True)
    idx.add_argument("--out", type=Path, required=True)
    idx.add_argument("--backend", choices=BACKENDS, required=True)
    idx.add_argument("--seal-out", type=Path, required=True)
    idx.add_argument("--workers", type=int, default=3)
    idx.add_argument(
        "--sparse-max-len", type=int, choices=[16, 8], default=16, help="sparse backend only"
    )
    idx.add_argument("--force", action="store_true")

    srch = sub.add_parser("search", help="search the snapshot; output is ripgrep's")
    srch.add_argument("--index", type=Path)
    srch.add_argument("--backend", choices=BACKENDS)
    srch.add_argument("-F", "--fixed-strings", action="store_true", dest="fixed")
    srch.add_argument("-i", "--ignore-case", action="store_true", dest="ignore_case")
    for flag in SCAN_ONLY_FLAGS:
        srch.add_argument(flag, action="store_true", dest=f"scan_{flag[1]}")
    srch.add_argument("--unordered", action="store_true")
    srch.add_argument("--force-scan", action="store_true")
    srch.add_argument("--stats", type=Path, metavar="FILE", help="append one JSON record")
    srch.add_argument("-e", "--regexp", action="append", dest="regexp", default=[])
    srch.add_argument("pattern", nargs="?")

    ver = sub.add_parser("verify", help="verify the export and index")
    ver.add_argument("--index", type=Path, required=True)
    ver.add_argument("--backend", choices=BACKENDS, required=True)
    ver.add_argument("--expect", type=Path, help="seal record kept outside the index")
    return parser


def _cmd_index(args: argparse.Namespace) -> int:
    from trigrep.bootstrap import build_use_case, checked_engine  # noqa: PLC0415
    from trigrep.domain.grams.registry import build_scheme  # noqa: PLC0415
    from trigrep.domain.seal import canonical_json  # noqa: PLC0415
    from trigrep.settings import Settings  # noqa: PLC0415

    settings = Settings.from_env()
    checked_engine(settings, args.out, capture=True)
    use_case, _store = build_use_case(args.repo, args.out, args.workers)
    scheme = build_scheme(args.backend, sparse_max_len=args.sparse_max_len)
    result = use_case.run(args.commit, scheme, force=args.force)
    args.seal_out.parent.mkdir(parents=True, exist_ok=True)
    args.seal_out.write_bytes(canonical_json(result.record))
    sys.stderr.write(
        f"indexed {result.n_files} files at {result.record['commit']} "
        f"({result.stats.n_keys} keys, {result.stats.n_postings} postings); "
        f"seal {result.record['seal']} written to {args.seal_out}\n"
    )
    return 0


def _cmd_search(args: argparse.Namespace) -> int:
    from trigrep.application.search import SearchRequest  # noqa: PLC0415
    from trigrep.bootstrap import search_use_case  # noqa: PLC0415
    from trigrep.settings import Settings  # noqa: PLC0415

    patterns: list[str] = list(args.regexp)
    if args.pattern is not None:
        if patterns:
            raise UsageError("give the pattern either positionally or with -e, not both")
        patterns.append(args.pattern)
    if len(patterns) != 1:
        raise UsageError("trigrep search takes exactly one pattern")
    settings = Settings.from_env()
    index = args.index or settings.index
    if index is None:
        raise UsageError("--index or TRIGREP_INDEX is required")
    scan_flags = tuple(f for f in SCAN_ONLY_FLAGS if getattr(args, f"scan_{f[1]}"))
    request = SearchRequest(
        pattern=patterns[0],
        fixed=args.fixed,
        ignore_case=args.ignore_case,
        scan_flags=scan_flags,
        ordered=not args.unordered,
        force_scan=args.force_scan,
    )
    sys.stdout.flush()
    timings: dict[str, float] = {}
    search, reader = search_use_case(index, args.backend, settings, capture=False, timings=timings)
    try:
        outcome = search.run(request)
    finally:
        reader.close()
    if args.stats is not None:
        record = {
            "trigrep_version": __version__,
            "backend": reader.meta.get("backend"),
            "pattern": request.pattern,
            "flags": request.engine_flags(),
            "ordered": request.ordered,
            "rg_extra_args": list(settings.rg_extra_args),
            **outcome.stats,
        }
        record["phases"] = {**timings, **record["phases"]}
        record["phases"]["total_s"] = time.perf_counter() - _STARTED
        with args.stats.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
    return outcome.result.exit_code


def _cmd_verify(args: argparse.Namespace) -> int:
    from trigrep.application.verify_index import DIAGNOSTIC_BANNER  # noqa: PLC0415
    from trigrep.bootstrap import load_seal_record, verify_use_case  # noqa: PLC0415

    record = load_seal_record(args.expect) if args.expect else None
    use_case, _store = verify_use_case(args.index)
    report = use_case.verify_backend(args.backend, record)
    if record is None:
        sys.stderr.write(DIAGNOSTIC_BANNER + "\n")
    kind = "trusted" if report.trusted else "diagnostic"
    sys.stderr.write(
        f"{kind} verification passed: {report.files_checked} files, "
        f"{report.keys_checked} keys, {report.postings_checked} postings\n"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point; returns ripgrep-style exit codes (0 match, 1 none, 2 error)."""
    args = _parser().parse_args(argv)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_JsonFormatter())
    logging.basicConfig(level=logging.WARNING, handlers=[handler])
    commands = {"index": _cmd_index, "search": _cmd_search, "verify": _cmd_verify}
    try:
        return commands[args.command](args)
    except TrigrepError as exc:
        sys.stderr.write(f"trigrep: {exc}\n")
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
