# ADR-0003: Standard library only on the runtime path

Status: accepted, M1 (13 December 2026). Implements departures D1 and D2 of
`docs/SPEC.md` §3.5, approved by the owner.

## Context

`AGENTS.md` §3 and §5 name Typer for the CLI, pydantic-settings for
configuration and structlog for logging, plus Prometheus and OpenTelemetry.
Trigrep is a CLI that starts a new interpreter for every query, and complete
CLI wall time is the headline measurement. Anything imported on the search
path is paid on every query and is charged to the index.

## Decision

- No runtime dependencies. `argparse` for the CLI, a frozen `Settings`
  dataclass read from `TRIGREP_*` environment variables in `settings.py`
  (`.env.example` lists them), stdlib `logging` to stderr.
- No metrics server or tracer: there is no long-lived process. Per-query
  observability is the `--stats FILE` JSON record (M2).
- The start-up cost of the alternative stack is measured, not assumed:
  `scripts/import_time.py` installs `typer`, `pydantic-settings` and
  `structlog` at pinned versions in a throwaway virtual environment and times
  fresh interpreter launches (3 warm-ups, 30 samples each) that import
  trigrep's search path, the three libraries alone, and nothing
  (`python -c pass`, the floor). Results are in `results/import_time/`.

## Alternatives

- Use the named libraries and import them lazily outside `search`. Possible,
  but it splits configuration and logging into two code paths for little
  gain.
- A persistent daemon, which would amortise any import cost. Out of scope
  (`docs/SPEC.md` §2.6); named as future work.

## Consequences

- Configuration validation is hand-written and covered by
  `tests/unit/test_settings_and_cli.py`.
- The import-time comparison is the evidence for this decision. If it shows
  no meaningful difference, the decision rests on the dependency-free
  install alone, and the README says so.
