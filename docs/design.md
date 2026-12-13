# Trigrep design

The full specification is `docs/SPEC.md` (revision 3). This document is the
working design for the current milestone, as `AGENTS.md` §4 requires, and
points into the spec instead of repeating it.

Current milestone: **M1, reference and bounded trigram build**
(`docs/roadmap.md`).

## Requirements

Functional (M1):

- `trigrep index` exports the tracked text files of one commit into a
  read-only tree, builds a trigram index over it, and writes a seal record
  outside the index directory.
- `trigrep verify --expect FILE` performs the trusted verification of spec
  §4.7; bare `verify` is diagnostic only.
- `trigrep search` prints exactly what the pinned ripgrep prints for the same
  pattern and flags on the same tree. In M1 only `-F` without `-i` is
  planned; everything else accepted by the flag matrix runs the reference
  scan.

Non-functional, with numbers:

| Requirement | Target | Where it is checked |
| --- | --- | --- |
| Soundness `T(p) ⊆ C(p)` | 0 missed files | differential tests (M1: fixed strings on `corpus-mini`); full gate in M2 |
| Output | byte-identical to ripgrep 16.0.0 (executable SHA-256 pinned) | `tests/differential/`, `tests/e2e/` |
| Build memory | peak summed PSS of the build's process tree ≤ 2,097,152 kB on Kubernetes with 3 workers | `scripts/measure_build.py`, `results/build_cost/` |
| Runtime dependencies | none | `pyproject.toml` |
| Coverage | ≥ 85% on `domain/` and `application/` | CI |
| Platforms | Linux and Windows, same manifest digest | CI matrix |

## API contracts

CLI (spec §3.7):

```
trigrep index  --repo PATH --commit REV --out DIR --backend trigram --seal-out FILE [--workers N] [--force]
trigrep search --index DIR [--backend B] [-F] [scan-only flags] [-e] PATTERN
trigrep verify --index DIR --backend B [--expect FILE]
```

Exit codes follow ripgrep: 0 match, 1 no match, 2 error (usage, corrupt or
stale index, failed trust check, wrong ripgrep binary, or ripgrep's own
error, passed through).

On-disk format: ADR-0004. Seal record: ADR-0002.

## Data flow

```mermaid
flowchart LR
  subgraph build["trigrep index"]
    G[git ls-tree / cat-file --batch] --> PD[path domain + content checks]
    PD -->|text files| T[tree/ read-only]
    PD --> FT[files.bin, paths.bin, snapshot.json]
    T --> B[batches of descriptors] --> W[workers: chunked trigram extraction]
    W --> R[sorted runs] --> M[k-way merge] --> IX[lookup.bin, postings.bin, meta.json]
    IX --> S[seal record outside the directory]
  end
  subgraph query["trigrep search"]
    Q[pattern + flags] --> P{plannable?}
    P -->|no| SCAN[rg reference scan over tree/]
    P -->|yes| L[lookup + intersect] --> C{candidates}
    C -->|none| V0[rg on empty stdin: validate pattern]
    C -->|too many| SCAN
    C -->|some| V[rg --in0 over candidate paths]
  end
  S -. trusted verify .-> query
```

## Failure modes

| Failure | Behaviour |
| --- | --- |
| `rg` at the configured path is not the pinned binary | exit 2 before anything runs (`EnginePinError`) |
| Index damaged on disk | structural checks on open and on every list read; exit 2 `corrupt index` |
| Index or tree altered and resealed | detected only by `verify --expect` against the external record; a single search cannot detect it (documented) |
| Candidate file changed since the build | size or `mtime_ns` differs from `files.bin`; exit 2 `stale index` |
| Index from another format version or parameters | exit 2 with a message to rebuild |
| Pattern that ripgrep rejects | ripgrep's own error and exit 2, also when the index finds no candidates |
| ripgrep hangs | subprocess timeout `TRIGREP_VERIFY_TIMEOUT_S` (default 60 s), exit 2 |
| Huge file or single huge line | chunked with carry-over and mid-file spill; no size limit |
| Build interrupted | `snapshot.json` and `<backend>/meta.json` are written last, so a partial export or backend is never read as complete: search and verify refuse it. Rebuild a partial backend with `--force`, and a partial export into a fresh directory |

## Capacity estimates

The planning bounds are in spec §4.4: trigram postings ≤ text bytes. The
measured M1 numbers are below. They come from the **instabox VM** (AMD EPYC,
4 vCPU, 8 GiB, Debian 13), which is not the benchmark host of spec §6.1. They
size the work; they are not benchmark results.

The table is added with the committed M1 results.

## Out of scope for M1

The regex planner, `-i`, `--stats`, workload A and the gate on the corpora
(M2); the sparse backend and the benchmark harness (M3); all latency
measurements (M4). Everything in spec §2.6 stays out of scope for the whole
project.
