# Trigrep design

The full specification is `docs/SPEC.md` (revision 3). This document is the
working design for the current milestone, as `AGENTS.md` §4 requires, and
points into the spec instead of repeating it.

Current milestone: **M5, persistent session and a larger corpus**
(`docs/roadmap.md`), **proposed and not yet approved**. The M1 to M4 designs
below still hold; each section adds what its milestone changes.

## M5: persistent session and a larger corpus (proposed)

Claim under test: once start-up is paid only once, the index beats ripgrep on
selective queries at every corpus size, and the gap grows with the corpus.
Decision record: `docs/adr/0007-persistent-session.md`.

Functional:

- `trigrep serve`, `trigrep search --socket`, the `trigrep.client` module and
  the optional C client, as in ADR-0007.
- Shorter one-shot path: the composition root is split so that search imports
  no build code. Each change is a `perf/` commit with before and after numbers.
- Third corpus: Linux v7.4 at a pinned commit, with its own workload A drawn by
  the existing generator and frozen before anything is timed.
- `bench/run.py` gains the session systems and refuses to start or finish a
  run on a coarse clock.

Non-functional, with numbers:

| Requirement | Target |
| --- | --- |
| Correctness | G1 through the session, both modes, all three corpora: 0 mismatches |
| Selective queries (S1, S3, S4), C client, warm | median ratio to ripgrep below 1 on every corpus |
| Full scans (S8), C client, warm | median within 10% of ripgrep |
| Server memory | reported per corpus; no growth over 10,000 queries |
| Build memory on Linux | at most 2 GiB, as for the other corpora |

A missed latency target is reported as a finding; it does not block the merge.
A missed correctness or memory target does.

Data flow:

```mermaid
sequenceDiagram
  participant C as client
  participant S as trigrep serve
  participant R as ripgrep
  C->>S: arguments + stdout/stderr descriptors
  S->>S: check ripgrep and index files are unchanged
  S->>S: plan, look up, check candidates
  S->>R: candidate paths, or a full scan
  R-->>C: matches, written directly
  R->>S: exit
  S->>C: exit code
```

Failure modes added in M5:

| Failure | Behaviour |
| --- | --- |
| No server at the socket, or it dies mid-query | client exits 2 with a message; no fallback |
| Client disconnects or is interrupted | the ripgrep child is killed; the server takes the next request |
| Client connects and sends nothing | dropped after a read timeout |
| Many clients at once | bounded listen queue, served one at a time; no throughput claim |
| Index rebuilt, or ripgrep replaced, under a running server | the server exits 2; restart it |
| Request malformed or above 64 KiB | that request exits 2; the server continues |
| Socket path already in use | refused if a server answers; a dead socket is replaced |
| ripgrep hangs | the existing verify timeout; that request exits 2 |

Capacity, measured on Kaggle with 3 workers (`results/build_cost/`): Linux v7.4
has 97,261 files and 1.68 GB of text. Three trigram builds took 11 to 13 min and
peaked at 590 to 593 MiB for an index of 10% of the text; two sparse builds took
60 and 61 min and peaked at 885 and 890 MiB for 86%. All are inside the 2 GiB
limit.

Linux timing pilot (`results/session_pilot/`, 8 hand-picked queries, one Kaggle
session, not a benchmark result): ripgrep 941 ms p50, the CLI 332 ms, the
persistent process 120 ms with the C client and 112 ms for a caller already
running. A query with no match takes that caller 4 ms, but rare literals take
about 100 ms, so at this size trigrep's own work outweighs start-up. The M4
gate data (`results/gate/20261213T150225Z-kubernetes-trigram/`) shows where:

| Phase | Cost | Cause |
| --- | --- | --- |
| lookup | about 290 ns per decoded document id | varints decoded byte by byte in Python |
| candidate check | about 43 us per candidate, 261 ms for 6,041 files | a `Path` built and made absolute for every `stat` |

Both are fixed in `145c3da`, together with the search imports. Before
(`640b674`) and after, interleaved in one Kaggle session per corpus, p50 over
all samples in ms, trigram backend (`results/session_pilot/20261226T12[23]*`):

| corpus | queries | one-shot CLI | prototype session, running caller | ripgrep |
| --- | --- | --- | --- | --- |
| CPython | 24 | 228 -> 183 | 20 -> 16 | 66 |
| Kubernetes | 24 | 155 -> 128 | 22 -> 17 | 184 |
| Linux | 8 | 328 -> 258 | 110 -> 69 | 810 |

- The one-shot CLI is faster on every query. ripgrep still wins all 24 on
  CPython.
- The session gains where many ids are decoded or many files are checked, at
  most about half (a rare Linux literal, 101 to 53 ms). Selective queries that already took a few milliseconds and
  full scans do not change beyond noise.
- What is left in broad and `-i` queries is mostly ripgrep verifying the
  candidates (`child_s` in the gate stats), not trigrep.
- In the Linux run, three consecutive C client samples of one query are 2 to 3
  times the others. They are kept.
- G1 at `145c3da`: 0 mismatches on CPython and Kubernetes (`results/gate/`).

These are pilots, one session per corpus; the README figures stay those of M4
until the final M5 runs.

Linux sparse pilot (`results/session_pilot/20261226T130736Z-linux-sparse/`, same 8 queries, at
`640b674`, before the faster decode). The two backends ran in different
sessions, and the sessions differ in speed (ripgrep 903 against 941 ms), so this
is an indication only. Prototype session, running caller, ms:

| query | trigram at `640b674` | trigram at `145c3da` | sparse at `640b674` |
| --- | --- | --- | --- |
| rare literal (`kmem_cache_create_usercopy`) | 103 | 53 | 8 |
| regex with a rare literal (`static int ..._probe_of\(`) | 114 | 72 | 70 |
| all 8, p50 over all samples | 112 | 69 | 60 |

On CPython and Kubernetes sparse was no faster end to end (M4). Here it may be,
at about five times the build time and nine times the index size. The final
Linux runs therefore include both backends, interleaved.

Steps, each ending in green checks:

1. Hot-path work (search imports, posting decode, candidate check), clock guard,
   pilot results.
2. Session server, Python client, contract and failure tests, G1 through the
   session on CPython in CI.
3. C client.
4. Linux corpus: pin, manifest, workload freeze, gates.
5. Final runs on Kaggle, three sessions per corpus; report and README.

Out of scope: live edits, automatic server start, Windows sessions, concurrent
queries, cold-cache runs (the only host that can drop its cache currently has
an unreliable clock), and workload B.

## M4: final comparison

Functional:

- `analysis/report.py` (stdlib only) turns committed raw results into
  `results/report/report.md` and `report.json`. It reads only result
  directories whose manifest names a commit in `analysis/measuring_commits.txt`
  with a clean tree, skips names ending in `pilot` or `smoke`, and lists
  voided runs instead of using them. Nothing is selected by hand.
- Statistics (`analysis/stats.py`): inclusive quantiles; per-query medians
  compared pairwise with the baseline; N* = ceil(F / d) with F = export + the
  backend's index + one trusted verification, and d the mean per-query saving
  over equally weighted queries. Warm N* carries a paired bootstrap interval
  over queries (10,000 resamples, seed 1729) and a range over the build
  repetitions; cold N* is a point value.
- Hosts: warm latency, wrapper control, builds and gates run on Kaggle CPU
  sessions, one per repetition, from `bench/kaggle/` with a plan of steps;
  cold latency, gates and builds run on the instabox VM from
  `bench/final_vm.sh`. Every table names its host.

Data flow:

```mermaid
flowchart LR
  K[Kaggle session x3] -->|results/, status.json, seals| R[(results/ at commit)]
  V[instabox VM: final_vm.sh] -->|results/| R
  R --> A[analysis/report.py]
  M[analysis/measuring_commits.txt] --> A
  A --> O[results/report/report.md + report.json]
  O --> D[README results]
```

Gate: every G1 gate at the measuring commit passes with zero mismatches, no
run is voided, and every README number traces to `results/report/`.

Failure modes added in M4:

| Failure | Behaviour |
| --- | --- |
| A wait with a timeout polls and quantizes timings | launches are waited for blocking, the deadline enforced by a timer that kills the child; a killed launch voids the run |
| A Kaggle step fails | the session stops after a failed build or gate step; `status.json` records each step |
| Results from another commit or a dirty tree | not selected by the report |

## M3: sparse backend, second gate, benchmark harness

Functional:

- `domain/grams/sparse.py`: CRC32 pair weights, `build_all` as `index_grams`,
  the maximal-gram cover as `query_grams`, 8-byte BLAKE2b keys (ADR-0006).
  `trigrep index --backend sparse [--sparse-max-len 8]` builds next to an
  existing trigram index on the same export; a search builds its scheme from
  the stored parameters only.
- `bench/run.py` runs one `experiments/*.toml` on one corpus inside a trusted
  session. A block is one query and one repetition with every system once, in
  a seeded order; output is spooled to tmpfs under a 64 MiB file-size limit
  and checked against the baseline after the timer stops. Cold blocks drop the
  page cache before each system (`scripts/drop_caches.sh` under `sudo -n`),
  warm the executable on corpus-mini, and check residency with `mincore(2)`.
- Every manifest records the host's load average and its busiest processes,
  because the only Linux host available is shared.

Gate: zero mismatches on G1 for the sparse backend on both corpora, G2 and G3
on corpus-mini for trigram, sparse-16 and sparse-8, S2+ and P-sub green, both
sparse builds within the 2 GiB memory gate.

Capacity, measured: the CPython sparse index holds 7.1 M keys (`lookup.bin`
1.65 times the text bytes); Kubernetes holds 6.9 M keys and 70 M postings.

Failure modes added in M3:

| Failure | Behaviour |
| --- | --- |
| Index built with one sparse cap, read as another | refused with exit 2 before any lookup |
| Merge pass over many runs | written in 64 Ki-record blocks; the first Kubernetes sparse build held a whole merged run in memory and failed the memory gate, kept in `results/build_cost/` |
| Benchmark output above 64 MiB | the child hits the file-size limit and the run is void |
| Cache reset fails or a probed file stays resident | the whole block is repeated, at most three times, then the run is void |

## M2: planner and gate

Functional:

- `trigrep search` plans any pattern inside the subset of spec §2.3, with or
  without `-F` and `-i`. The planner is two stages: `domain/regex/` parses the
  pattern (strict; anything unrecognised is a scan) and computes the literal
  query (Cox's exact, prefix and suffix sets with the caps of spec §4.5);
  `domain/planner.py` maps each literal to the scheme's grams. The algebra in
  `domain/query.py` simplifies as it builds.
- The evaluator (`application/search.py`) visits `And` nodes smallest list
  first, skips grams denser than half the files, caches decoded lists, and
  stops at an 8 MiB decoded-posting budget (counted as 4 bytes per document id).
- Outcomes and their fallback reasons follow spec §2.4; `--stats FILE` appends
  one JSON record per query with the outcome, lookups, decoded bytes,
  candidates before fallback, the ripgrep child kind and per-phase times
  (`open_s`, `pin_check_s`, `plan_s`, `lookup_s`, `check_s`, `child_s`,
  `total_s`).
- `-i` is planned by widening the query (ADR-0005).
- Workload A is drawn by `scripts/gen_workload.py` (seed 1729) and frozen by
  SHA-256 in `workloads/A/MANIFEST.json`, checked by
  `tests/unit/test_workload_frozen.py`.
- `scripts/gate.py` runs G1: trusted verify, every workload query through the
  CLI and the reference command in both modes, trusted verify again.

Gate: zero mismatches on G1 (CPython in CI, Kubernetes on a Linux host), G2
and G3 on corpus-mini in CI, and the soundness argument in
`docs/soundness.md`.

Failure modes added in M2:

| Failure | Behaviour |
| --- | --- |
| Pattern outside the subset, or not valid UTF-8 | `scan_unsupported`: the reference scan, so an invalid pattern gets ripgrep's own error |
| Parser or planner budget exhausted | `scan_budget` before anything large is built |
| Every gram dense, or more than half the files are candidates | `scan_threshold` |
| Pattern with no usable literal (`foo\|a`, `\w+\d`) | `scan_plan_all` |
| Pattern valid in the subset but too large for ripgrep, no candidates | the validate run on empty input reports ripgrep's error, exit 2 |

## Requirements (M1)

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

| Measure (instabox VM, 3 workers) | CPython v3.14.0 | Kubernetes v1.34.0 |
| --- | --- | --- |
| manifest files / text bytes | 5,054 / 103,762,264 | 27,022 / 236,191,938 |
| excluded (binary, not UTF-8, symlink) | 143, 19, 4 | 568, 2, 5 |
| build wall time (export + index) | 14.4 s (0.9 + 13.5) | 41.7 s (3.8 + 38.0) |
| peak summed PSS of the build tree | 481,933 kB | 727,908 kB (gate 2,097,152 kB: pass) |
| keys / postings | 280,471 / 8,810,521 | 312,308 / 26,099,369 |
| lookup.bin + postings.bin, share of text bytes | 6.5% + 9.3% | 3.2% + 11.9% |
| runs / merge passes / temporary run bytes | 14 / 1 / 105.7 MB | 44 / 1 / 313.2 MB |
| trusted verification | 1.6 s | 4.4 s |

Capacity pilot (`results/capacity_pilot/`), checked against the builds above:

- Postings, stratified projection (largest 20 files counted once, seeded 2%
  sample scaled to the remaining bytes): 10.37 M for CPython (measured 8.81 M,
  +18%) and 21.70 M for Kubernetes (measured 26.10 M, -17%). The first
  estimator, byte-scaling the whole subset, gave 1.81 M and 3.89 M, 4.9 and 6.7
  times too low, because the largest files have few distinct trigrams per
  byte. It is kept in the record as `byte_scaled_*`.
- Time projections are not reliable from this pilot: stratified gives 28 s and
  57 s (measured 13.5 s and 38.0 s), byte-scaled gives 6.9 s and 15.0 s. The
  pilot's small builds are dominated by fixed costs. Use the measured builds.
- Throwaway sparse `build_all` (cap 16, single process, not the M3
  implementation): projected 33.8 M postings and 148 s for CPython, 61.4 M and
  354 s for Kubernetes. That is far below the 3-hour rule of spec §4.4, so M3
  plans for cap 16.

Import time (`results/import_time/`, fresh interpreter, 30 samples): floor
`python -c pass` 11.6 ms p50; trigrep's search path 65.2 ms p50 (p95 69.9);
importing only typer, pydantic-settings and structlog 187.4 ms p50 (p95
199.0).

## Out of scope for M1

The regex planner, `-i`, `--stats`, workload A and the gate on the corpora
(M2); the sparse backend and the benchmark harness (M3); all latency
measurements (M4). Everything in spec §2.6 stays out of scope for the whole
project.
