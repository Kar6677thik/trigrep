# Trigrep: exact indexed regex search over a pinned git snapshot

Status: specification, revision 3, 13 December 2026, written before any feature code. It follows the engineering rules in `AGENTS.md`. Section 3.5 lists the departures from those rules that need owner approval. The design was argued out in earlier design notes (kept outside this repository); revisions 1 and 2 were reviewed in `docs/SPEC_REVIEW.md`, and Appendix A maps every finding of both rounds to what changed here.

Budget: 4 weeks part-time, 46 developer hours including a 4-hour reserve. Benchmark host time is budgeted separately (section 6.10).

---

## 1. Problem and sources

Coding agents call regex search constantly, and the usual tool, ripgrep, has to read every file on every query. That is fine on a small project and slow on a large monorepo. An index can cut the set of files that need to be read, but only if it never hides a real match.

**Sources (cited in the README as well):**

- **Cursor, "Fast regex search: indexing text for agent tools"**, Vicent Marti, 23 March 2026. https://cursor.com/blog/fast-regex-search
  - Cursor "routinely see[s] `rg` invocations that take more than 15 seconds" in large monorepos. This is their observation about ripgrep, not a target for this project.
  - The post walks through: the classic trigram inverted index; suffix arrays (livegrep); trigram postings with probabilistic masks (GitHub's Project Blackbird); and **sparse n-grams**: variable-length grams chosen by a deterministic weight on each pair of characters, where a gram is any substring whose two end weights are strictly greater than every weight inside it. Indexing extracts all of them (`build_all`); querying uses a covering algorithm (`build_covering`) that needs far fewer posting-list lookups.
  - Storage: one file of posting lists, and one sorted table of n-gram hashes with offsets, which is the only part that is `mmap`ed and is searched by binary search. Storing hashes is safe: a collision makes a posting list broader, never wrong.
  - The index is anchored to a git commit, with live edits layered on top.
  - The post publishes **no index size, build time or query latency figures**. Measuring those is the point of this project.
- **Russ Cox, "Regular Expression Matching with a Trigram Index, or How Google Code Search Worked"**, January 2012. https://swtch.com/~rsc/regexp/regexp4.html. The source for the regex-to-trigram-query analysis (exact, prefix and suffix sets; AND for concatenation, OR for alternation) used in section 4.5.
- **Zobel, Moffat and Sacks-Davis, "Searching Large Lexicons for Partially Specified Terms using Compressed Inverted Files"**, VLDB 1993. https://www.vldb.org/conf/1993/P290.PDF. Cited by Cursor as the first publication of the n-gram index idea.
- **GitHub, "The technology behind GitHub's new code search"**, February 2023. https://github.blog/engineering/architecture-optimization/the-technology-behind-githubs-new-code-search/. Background on Blackbird. Cursor's post names GitHub code search and ClickHouse's text index as users of sparse n-grams; I take that attribution from Cursor's post.
- **ripgrep**, Andrew Gallant. https://github.com/BurntSushi/ripgrep, its `GUIDE.md`, and for exact behaviour the 16.0.0 sources `crates/core/flags/defs.rs` and `crates/core/flags/hiargs.rs`. The baseline, the verifier and the definition of correct output.
- **Unicode `CaseFolding.txt`**, entries `0345`, `017F` and `212A`, for the case-insensitive rules in section 4.5.

**Goal.** Build both indexes on my hardware, check on a frozen differential suite that they never drop a match, and measure honestly where an index beats a full scan and where it does not:

1. A trigram index (the 2012 design) with a sound regex planner.
2. A sparse n-gram index with the covering query.
3. A controlled comparison of the two: posting lists read, candidate fraction, index cost and break-even against ripgrep.

This is a developer tool. What is measured is an end-to-end comparison of "index, then let ripgrep verify a few files" against "let ripgrep walk everything". It is not a faster regex engine, and I do not claim it reproduces Cursor's system or any agent traffic.

---

## 2. Scope and non-goals

### 2.1 In scope (committed)

- A Python library and CLI, `trigrep`, that indexes **one immutable snapshot**: the tracked text files of one git commit, exported into a directory the index owns.
- **Two backends, both committed**: `trigram` first, then `sparse`. `sparse` starts only after `trigram` passes the correctness gate (section 5). If only trigrams pass, a correct and measured trigram-only result ships and the README headline calls it **partial scope**.
- Exact results: candidates are verified by ripgrep itself, so the output is ripgrep's output.
- Benchmarks against ripgrep on pinned CPython and Kubernetes snapshots.

### 2.2 Flag matrix

`trigrep search` takes exactly one pattern. Every ripgrep flag falls in one of three rows. Flags mean what they mean in ripgrep 16.0.0.

| Class | Flags | What happens |
| --- | --- | --- |
| **Planned** | one pattern, positional or a single `-e`; `-F`; `-i`; `-F -i` together | The index picks candidates and ripgrep verifies them. Output is the default line format (`path:line:text`). |
| **Scan-only** | `-v`, `-w`, `-x`, `-S`, `-l`, `-c`, `-o` | The reference command of section 5.2 runs over the whole tree with the flag passed through. Output is whatever ripgrep prints for that flag (for `-l` the path, for `-c` `path:count`). No index benefit; counted as a flag fallback. |
| **Refused** | everything else, including `-U`, `-P`, a repeated `-e`, `-g`, `-t`, `-A/-B/-C`, `--crlf`, path arguments | Exit code 2 with a trigrep usage error. `-U` is refused because multiline search is a non-goal; `-P` because PCRE2 is optional in ripgrep builds. |

`-i` is planned only if its extra gate cases (section 5.4) pass by the end of week 2. Otherwise `-i` moves to the scan-only row, stratum S7 is labelled "scan", and the README says so.

Trigrep-only flags: `--index`, `--unordered` (section 5.3), `--stats FILE`, `--force-scan` (benchmark control, section 6.2).

### 2.3 Regex subset the planner understands

The planner has its own strict parser. The rule for everything in this section is: **any doubt means no plan**, and the query goes to ripgrep unchanged.

- Literal scalars, including non-ASCII (as UTF-8 bytes), and escaped punctuation such as `\.` `\(` `\\`; `\t`.
- Concatenation, alternation, groups `( )` and `(?: )`.
- Simple character classes only: `[` , an optional leading `^`, then single literal scalars, escaped punctuation, ranges between two literal scalars, and `\d \w \s`. Outside classes: `\d \w \s \D \W \S` and `.`.
- Repetition `*`, `+`, `?`, `{n}`, `{n,}`, `{n,m}` with `m ≤ 1000`, and the lazy forms.
- Zero-width assertions `^`, `$`, `\b`, `\B`.

Not planned, by construction of the parser: nested classes, POSIX classes (`[[:alpha:]]`), set operations (`&&`, `--`, `~~`), a `-`, `]`, `[`, `&` or `~` in a class that is not escaped, inline flags, named groups, `\p{..}`, `\x`/`\u` escapes, backreferences, lookaround, empty classes, and anything else the parser does not recognise.

### 2.4 Outcomes of a query

Four outcomes, none of which can lose a match or hide an error.

1. **Planned, with candidates.** Ripgrep verifies the candidate files.
2. **Planned, no candidates.** The index says no file can match. That does not show the pattern compiles (`zzz(\w{1000}){10}` is inside the grammar and still too large for ripgrep). So trigrep runs the pinned ripgrep once with the same flags and pattern over an **empty input stream**. If ripgrep exits 2, its diagnostics and exit code are passed on; otherwise trigrep exits 1. The cost of this run is part of every miss measurement.
3. **Sent straight to the reference command** (a full scan by ripgrep, section 5.2), with no planning attempt, when:
   - the pattern contains an LF byte or the escape `\n`;
   - the pattern is outside the subset of section 2.3;
   - a parser or planner budget is exhausted (section 4.5);
   - a scan-only flag is present;
   - the plan is `ALL`: a nullable pattern, a branch shorter than 3 bytes (`foo|a`), only wide classes (`\w+\d`);
   - the candidate set is larger than `SCAN_FRACTION = 0.5` of the files, or the posting budget is exhausted (section 4.5).
   
   Because this is a real ripgrep run, an invalid pattern produces ripgrep's own error and exit code 2 (for example a backreference under the default engine), and a valid but unplannable pattern gets a scan. Each reason is counted separately: unsupported, plan-`ALL`, flag, threshold, budget.
4. **Refused** (section 2.2).

### 2.5 Snapshot and path domain

The manifest is every blob at the commit that passes all of these filters. A file that fails one is left out of `tree/`, so it is absent on both sides of every comparison, and is counted per reason in `meta.json`. Exclusion is not a build failure.

| Filter | Excluded and counted as |
| --- | --- |
| mode is `100644` or `100755` | `symlink`, `submodule`, `other_mode` |
| path is valid UTF-8 | `path_not_utf8` |
| path contains no LF, CR or control byte | `path_control_char` |
| path is representable on Windows (no `< > : " \| ? * \`, no trailing dot or space, no reserved device name in any component) | `path_not_portable` |
| no alias anywhere in the namespace: for every path, every leading run of components (each directory prefix and the full path) must have only one spelling among all paths that are equal after Unicode case folding. This catches `Dir/a` against `dir/b`, and a file `A` against a directory `a/` | `path_case_collision` (every file under every spelling in the group) |
| content has no NUL byte | `binary` |
| content decodes as UTF-8 | `content_not_utf8` |

The path filters are applied on every platform and before anything is written, so the manifest and its digest are the same on Windows and Linux, and a case-insensitive filesystem can never merge two directories of the export. A file named `-` is kept; it is always addressed as `./-`.

Ripgrep's ignore rules exist to hide untracked junk in a working tree. This project searches **an explicit manifest of tracked text files**, not ripgrep's default discovery: both sides run with `--no-ignore --hidden`. That narrows "ripgrep's default ignore and binary rules" from the design notes, and it replaces their "refuse a changed working tree" contract with an exported copy (section 4.7). Both changes are listed for approval in section 3.5.

### 2.6 Non-goals

- No daemon, no live overlay for uncommitted edits, no incremental update. Rebuild for a new commit.
- No search of a working copy. Searches run only against the exported tree.
- No frequency-trained weight table; CRC32 pair weights only.
- No suffix arrays, no probabilistic masks, no positional postings, no ranking.
- No multiline search, no PCRE2, no globs, file types or context lines.
- No `git grep` comparison, no second posting codec, no threshold-tuning experiments (all removed in revision 2).
- No Linux-kernel corpus.
- No concurrency or throughput claims: one query at a time. Timings are service time for an isolated CLI call, not queued latency.
- No claim that this reproduces Cursor's product, traffic or latency.

---

## 3. Architecture

### 3.1 Layers

Clean architecture as in `AGENTS.md` section 3. Inner layers never import outer ones; `tests/unit/test_layering.py` walks the import graph and fails on a violation.

| Layer | Contents | May import |
| --- | --- | --- |
| `domain/` | regex AST and parser, literal analysis, boolean query algebra, gram schemes, weights, posting codec and set operations, manifest and snapshot value objects, exceptions. Pure: no I/O, no subprocess, no `mmap`. | stdlib only |
| `application/` | use cases and the ports (`typing.Protocol`) | `domain` |
| `adapters/` | git, filesystem, on-disk index, ripgrep | `application`, `domain` |
| `entrypoints/` | `argparse` CLI: parse, call a use case, write bytes | `application`, `bootstrap` |
| `bootstrap.py` | composition root: the only place that builds concrete adapters | everything |

### 3.2 Package layout

```
src/trigrep/
  domain/
    regex_ast.py        # node dataclasses
    regex_parser.py     # strict subset parser -> AST or Unplannable(reason)
    casefold.py         # -i rewrite of the AST
    literals.py         # AST -> LiteralQuery (exact / prefix / suffix analysis)
    query.py            # LiteralQuery, GramQuery, algebra, simplifier, budgets
    grams/base.py       # GramScheme protocol
    grams/trigram.py
    grams/sparse.py     # build_all, build_covering
    weights.py          # CRC32 bigram weight
    postings.py         # delta + varint codec, intersect, union
    manifest.py         # FileEntry, path domain, path ordering, manifest digest
    snapshot.py         # SnapshotId
    errors.py           # TrigrepError hierarchy
  application/
    ports.py
    build_index.py      # BuildIndex
    search.py           # Search
    verify_index.py     # VerifyIndex
  adapters/
    git_snapshot.py     # SnapshotSource: git ls-tree + git cat-file --batch
    fs_tree.py          # TreeStore
    run_files.py        # sorted runs and k-way merge
    disk_index_writer.py
    mmap_index_reader.py
    memory_index.py     # in-memory IndexWriter/IndexReader for tests
    ripgrep_verifier.py
    stats_file.py
  entrypoints/cli.py
  settings.py           # frozen dataclass from TRIGREP_* env vars and flags
  bootstrap.py
bench/                  # harness package: runner, cache control, memory sampler, recorder
experiments/            # one TOML file per experiment
workloads/A/            # frozen seeded query sets (synthetic)
workloads/dev/          # development queries, disjoint from A
tools/ripgrep.lock      # pinned ripgrep version; archive and executable SHA-256 per platform
scripts/                # fetch_corpus.py, gen_workload.py, pilot_capacity.py, drop_caches.sh, hooks/
analysis/               # tables and plots from results/
results/                # committed raw data
tests/                  # unit/ contract/ property/ differential/ e2e/ fixtures/
docs/                   # SPEC.md, design.md, soundness.md, roadmap.md, adr/
```

### 3.3 Ports

All in `application/ports.py`, all small.

| Port | Methods | Implementations |
| --- | --- | --- |
| `SnapshotSource` | `resolve(rev) -> CommitId`; `iter_blobs(commit) -> Iterator[Blob]` | `GitSnapshotSource`; `FakeSnapshotSource` |
| `TreeStore` | `write(path, data) -> FileStat`; `stat(path) -> FileStat`; `walk()`; `root` | `FsTreeStore`; in-memory fake |
| `IndexWriter` | `add_postings(doc_id, keys)`; `finish(meta)` | `DiskIndexWriter`; `MemoryIndex` |
| `IndexReader` | `meta`; `lookup(key) -> PostingRef \| None`; `read(ref) -> Sequence[int]`; `file(doc_id) -> FileEntry` | `MmapIndexReader`; `MemoryIndex` |
| `Verifier` | `scan_all(args)`; `scan_files(args, paths)`; `validate(args)`; each returns `VerifyResult(stdout, stderr, exit_code)` | `RipgrepVerifier`; `PyReVerifier` (tests only) |
| `StatsSink` | `record(QueryStats)` | `JsonStatsFile`; null sink |

`GramScheme` is a domain protocol, not a port, because it is pure:

```python
class GramScheme(Protocol):
    name: str

    def index_grams(self, line: bytes) -> Iterable[bytes]: ...
    def query_grams(
        self, literal: bytes
    ) -> Sequence[bytes] | None: ...  # None means "no constraint"
    def key(self, gram: bytes) -> int: ...  # unsigned 64-bit
```

Every implementation of a port or of `GramScheme` passes one shared contract suite in `tests/contract/`.

### 3.4 SOLID in this project

- **Open/closed:** a new backend is a new `GramScheme` class registered in `bootstrap.py`. The planner, the index format and the search use case do not change. This is why the planner is split in two stages (section 4.5).
- **Liskov:** the gram-scheme contract (section 4.6, rule S2) is the same test for `trigram` and `sparse`.
- **Dependency inversion:** `Search` receives `IndexReader`, `Verifier`, `GramScheme` and `StatsSink` through its constructor. No module-level state.
- **YAGNI:** one posting codec, one lookup layout, one intersection method.

### 3.5 Departures from `AGENTS.md` and from the design notes: require owner approval

**Status: all eight approved by the owner on 13 December 2026.**

`AGENTS.md` says that a conflict with a rule means stop and ask, and an ADR written by me does not waive a rule. These are the specific exceptions I am asking for. **The rest of this document assumes they are granted; M1 does not start until they are.** The last column is what happens if one is refused.

| # | Rule or agreed design | Departure | Reason | If not approved |
| --- | --- | --- | --- | --- |
| D1 | §5 pydantic-settings, structlog; §3 Typer | stdlib only on the runtime path: `argparse`, a typed frozen `Settings` dataclass read from `TRIGREP_*` in one module (`.env.example` still checked in), stdlib `logging` with a JSON formatter to stderr | Import time is paid on every query and is part of what is measured. Week 1 commits `python -X importtime` numbers for both options to `results/import_time/`. | Add the three packages, import them lazily outside `search`, and report the measured start-up cost. |
| D2 | §5 Prometheus metrics, OpenTelemetry traces | none; `--stats FILE` writes one JSON record per query | No long-lived process to scrape. | Add a `stats` exporter that writes Prometheus text format to a file. |
| D3 | §7 open-loop Poisson load | closed loop, one query at a time | A single-user CLI has no queue. Results are labelled service time. | Add an open-loop arrival experiment over the CLI as a stretch item. |
| D4 | §2 CI container build; §8 containers and Kubernetes manifests | none | Nothing is deployed, and a container would blur page-cache measurements. Dependabot, `pip-audit` and the dataset licence check are kept. | Add a build-only Dockerfile to CI. |
| D5 | §4 network timeouts, retries, async; §5 pytest-asyncio; §6 docker compose | not applicable: no network and no asyncio. Every subprocess has a timeout (`TRIGREP_VERIFY_TIMEOUT_S`, default 60), nothing is retried. Integration tests use the real `rg` and `git` binaries. | Nothing to apply them to. | — |
| D6 | Design notes: two commands, `build` and `search` | `trigrep index`, `search`, `verify` | `verify` is the trust check of section 4.7; `index` is the name the project brief uses. | Rename `index` to `build`; `verify` stays. |
| D7 | Design notes: "ripgrep's default ignore and binary rules"; "refuse if the working tree differs" | explicit manifest of tracked text files searched with `--no-ignore --hidden`; search runs on an exported copy checked by trusted verification against a seal record | One frozen file set and identical invocation semantics for both sides (sections 2.5, 4.7, 5.2). | Stop and redesign section 5; this one is structural. |
| D8 | §9 `make up` | `make setup`, `make index`, `make bench` | No service to bring up. | — |

Everything else in `AGENTS.md` applies in full: authorship and git workflow (§1, §2), layers and ADRs (§3), `docs/design.md` before each milestone (§4), Python 3.12 with uv, ruff, `mypy --strict`, pytest and hypothesis (§5), the test pyramid and the 85% coverage gate on `domain/` and `application/` (§6), and every honesty rule in §7 other than D3.

### 3.6 Dependencies

Ask-before-adding applies; this list is part of the approval request. Exact versions are pinned in `uv.lock` in week 1.

| Dependency | Group | Why |
| --- | --- | --- |
| (none) | runtime | The query path uses only the stdlib (`mmap`, `struct`, `zlib`, `hashlib`, `bisect`, `subprocess`, `argparse`, `tomllib`). |
| ruff | dev | lint and format |
| mypy | dev | `--strict` |
| pytest | dev | tests |
| hypothesis | dev | property tests |
| pytest-cov | dev | coverage gate |
| pre-commit | dev | runs the above plus the commit-msg hook |
| matplotlib | `analysis` (optional) | plots from `results/` |

External tools, not Python packages: **ripgrep 16.0.0** (section 5.1), git ≥ 2.40, `fincore` from util-linux on the benchmark host, and `py-spy` through `uvx` when profiling.

Not proposed: numpy or a native extension. Either is added only as a `perf/` change after a py-spy profile shows the hotspot, with before and after numbers committed (`AGENTS.md` §5). `pyarrow` would be needed only for the deferred workload B.

### 3.7 CLI

```
trigrep index   --repo PATH --commit REV --out DIR --backend {trigram,sparse} --seal-out FILE
                [--sparse-max-len {16,8}] [--workers N] [--force]
trigrep search  --index DIR [--backend B] [-F] [-i] [scan-only flags] [--unordered] [--stats FILE] [--force-scan] [-e] PATTERN
trigrep verify  --index DIR --backend B --expect FILE     # trusted verification
trigrep verify  --index DIR --backend B                   # diagnostic only
```

`--seal-out` is mandatory: the seal record is written outside the index directory at build time (section 4.7). An `info` command is deferred; `snapshot.json` and `meta.json` are readable as they are.

Exit codes for `search` follow ripgrep: 0 match, 1 no match, 2 error. `TRIGREP_INDEX` can replace `--index`. There is no `explain` command; the plan, the lookups and the fallback reason are fields of the `--stats` record.

Make targets (all listed by `make help`): `setup`, `check`, `gate`, `corpora`, `index CORPUS=… BACKEND=…`, `bench EXP=…`, `report`, `reproduce`.

---

## 4. Index format, query planning and the soundness rule

### 4.1 Snapshot identity

| Field | Meaning |
| --- | --- |
| `commit` | full 40-hex commit SHA (SHA-1 repositories only; SHA-256 object format is refused) |
| `manifest_digest` | SHA-256 over `path NUL blob_oid LF` for every manifest file, in doc-id order |
| `format_version` | integer, currently `1` |
| `backend`, `backend_params` | `trigram` with `{len: 3, key: "be24"}`, or `sparse` with `{min_len: 3, max_len: 16, weight: "crc32-bigram", key: "blake2b8-le"}`. These are the values the builder **actually used**: `max_len` is 8 if the capacity rule of section 4.4 was applied. |

Two indexes are comparable only if `commit`, `manifest_digest` and `format_version` match. The stored `backend_params` are the only source of gram parameters at query time (section 4.5).

Blobs are read with `git ls-tree -r -z` and `git cat-file --batch`, not from a checkout. That gives the exact committed bytes on Windows and Linux alike: no end-of-line conversion, no `export-ignore`, no smudge filters.

### 4.2 Files on disk

One snapshot directory holds the export once and one subdirectory per backend. Both backends are therefore built, gated and timed against **the same exported files with the same recorded sizes and timestamps**.

```
<dir>/
  snapshot.json     # commit, manifest digest, counts, exclusions by reason,
                    # SHA-256 and byte length of files.bin and paths.bin
  files.bin         # file table, one fixed record per document
  paths.bin         # UTF-8 paths, '/' separated, concatenated
  tree/             # the manifest files, read-only
  trigram/
    meta.json       # backend, backend_params, format_version, SHA-256 of snapshot.json,
                    # SHA-256 and byte length of lookup.bin and postings.bin, build stats
    lookup.bin      # sorted key table; the only file that is mmap'ed
    postings.bin    # posting lists, back to back
    SEAL            # local copy of SHA-256(meta.json): a convenience, not a trust anchor
  sparse/
    meta.json, lookup.bin, postings.bin, SEAL
```

`trigrep index` exports the commit when `<dir>` has no snapshot. When it has one, the commit must match and the export is re-hashed against `snapshot.json` (and sizes and timestamps against `files.bin`) before it is reused for the second backend.

All integers are little-endian. Each `.bin` file starts with a 16-byte header: 8-byte magic (`TRGFILE1`, `TRGPATH1`, `TRGLKUP1`, `TRGPOST1`), `u32` format version, `u32` reserved.

- **Digest chain without self-reference.** `snapshot.json` holds the digests of `files.bin` and `paths.bin` and the manifest digest. A backend's `meta.json` holds the digest of `snapshot.json` and of its own two `.bin` files, and nothing about itself. The digest of `meta.json` is the **seal**. This chain shows that the files are consistent with each other. It does not show where they came from: anyone who changes a posting can recompute every digest in the directory. The trusted copy of the seal is therefore kept outside the directory (section 4.7). `meta.json` and `snapshot.json` are small; per-file metadata lives only in `files.bin`.
- **Document ids** are `u32`, assigned in ripgrep's `--sort path` order: entries sorted by name inside each directory, which is a byte-wise comparison of the tuple of path components, not of the whole path string. The gate checks this order against ripgrep.
- **`files.bin`** record, 44 bytes: `path_off u32`, `path_len u16`, `pad u16`, `size u64`, `mtime_ns i64` (of the file written into `tree/`), `blob_oid 20 bytes`.
- **`lookup.bin`** entry, 24 bytes: `key u64`, `offset u64` into `postings.bin`, `n_docs u32`, `n_bytes u32`. Sorted by `key`, searched by binary search over the mapping.
- **`postings.bin`**: for each key, the strictly increasing document ids as the first id followed by gaps, each an unsigned LEB128 varint. Codec id `dv1`. A list is read with one positional read of `n_bytes`.
- **Keys**, both `u64`:
  - `trigram` (`be24`): `b0 << 16 | b1 << 8 | b2`. Exact, no collisions.
  - `sparse` (`blake2b8-le`): `int.from_bytes(hashlib.blake2b(gram, digest_size=8).digest(), "little")`. This is BLAKE2b with an 8-byte output parameter, which is not a truncation of the default 64-byte digest. A collision merges two posting lists, which widens a candidate set and cannot drop a file.
  - Golden vectors for both key functions and for the codec are committed in `tests/unit/` when each is implemented.
- **The writer refuses to overflow.** A path offset beyond `u32`, a path longer than `u16`, more than `2^32 − 1` documents, a posting list longer than `u32` bytes or an offset beyond `u64` is a build error, never a wrapped value.
- **The reader validates structure on every open and every read**, and exits 2 with `corrupt index` on:
  - a wrong magic or version; a file whose length is not header plus a whole number of records (`files.bin`: 44 bytes, `lookup.bin`: 24 bytes);
  - a path slice that starts before the payload of `paths.bin` (offset below 16) or ends beyond the file, or that is not valid UTF-8;
  - a lookup entry whose `offset` is inside the header (below 16), whose `offset + n_bytes` is beyond the end of `postings.bin`, or whose `n_docs` is zero or above the file count;
  - a posting list that does not decode to **exactly `n_docs`** ids consuming exactly `n_bytes`, is not strictly increasing, or has an id outside the file table.

  Malformed fixtures for each of these are built with all digests recomputed, so the tests reach the structural check itself and do not stop at a digest failure.

**Versioning.** Another `format_version`, an unknown codec, backend, weight or key scheme, or parameters outside the supported set: exit code 2 before any lookup, with a message to rebuild. There is no migration code.

### 4.3 Posting-list operations

One fixed method, chosen before any measurement and not tuned on the benchmark queries: if one list is at least `GALLOP_RATIO = 32` times longer than the other, look each element of the short list up in the long one with `bisect` (`O(m log n)` after decoding, for lengths `m ≤ n`); otherwise intersect as sets. Whether a different codec or method would be faster is future work, noted in the roadmap.

### 4.4 Build: bounded unit of work

The caps bound a single file and a single line, not only the number of runs.

1. **Export, streamed.** Resolve the commit and compute the path domain from the tree listing alone. Each blob is then read from `git cat-file --batch` in pieces of `CHUNK_BYTES`: the NUL check, an incremental UTF-8 decoder, the blob hash and the write to a temporary file all run per piece, so no blob is ever held whole in memory. A blob that passes is renamed into `tree/`; one that fails is deleted and counted. Doc ids are assigned when the export is complete.
2. **Dispatch by descriptor.** The parent queues batch *descriptors* (a contiguous doc-id range and its paths), never file contents; workers open the files themselves. A batch is closed when adding the next file would pass `BATCH_BYTES = 8 MiB`, and a file larger than that is a batch of its own, processed in chunks like any other. At most `workers` batches are in flight and none is prepared ahead. Default `--workers 3` on the 4-core host.
3. A worker reads a file in chunks of `CHUNK_BYTES = 1 MiB`. Grams are taken per line; a chunk boundary inside a line carries over the last `max_len − 1` bytes of that line (2 for `trigram`; 15 or 7 for `sparse`, from the build's own `max_len`), so the gram set is the same as for the whole line. Nothing containing LF is ever indexed.
4. Distinct keys for the current file are kept in a set capped at `FILE_SET_MAX_KEYS = 200,000`. When the cap is hit **mid-file**, the set is moved into the run buffer and cleared. A later part of the same file can then emit the same `(key, doc_id)` again; duplicates are removed at merge.
5. The run buffer holds flat `(key, doc_id)` pairs and is flushed as a sorted run at `RUN_MAX_POSTINGS = 1,000,000`.
6. The final step is a real k-way merge by `(key, doc_id)` with duplicate removal (`heapq.merge`, fan-in `MERGE_FANIN = 64`, multi-pass above that). Runs are not assumed to cover disjoint id ranges.
7. Write `lookup.bin`, `postings.bin`, `meta.json`, `SEAL`; delete `runs/`.

A file that cannot be processed within these caps does not exist by construction; there is no per-file size limit. A test fixture built at test time, a single 9 MiB line with no line break, goes through export, chunk carry-over, mid-file spill and merge, and must give the same index as `MemoryIndex`.

**Memory gate.** The deciding metric is the **maximum over the build of the summed `Pss` of the process tree**, read from `/proc/<pid>/smaps_rollup` (kB) at 10 Hz, and it must be at most **2.0 GiB (2,097,152 kB)** for the Kubernetes build with 3 workers. Two other numbers are reported beside it and do not decide the gate: each process's `ru_maxrss`, and the cgroup `memory.peak` from one run inside `systemd-run --user --scope` (which includes page cache). Sampling can miss a short spike; the cgroup figure is the cross-check. The sampler is built in week 1.

**Capacity pilot (week 1, before the full builds).** `scripts/pilot_capacity.py` runs gram extraction and run writing on the 20 largest manifest files plus a seeded 2% sample of each corpus, for both gram schemes (the sparse side uses a throwaway `build_all`), at 1 and 3 workers. It records bytes per second, distinct keys, postings, peak temporary disk, projected merge passes, and the gate metric, to `results/capacity_pilot/`. Full builds are projected from it. Decision rules, fixed now: if the projected Kubernetes build exceeds the memory gate, lower `FILE_SET_MAX_KEYS` and `RUN_MAX_POSTINGS` and re-run the pilot; if the projected sparse build exceeds 3 hours, build with `--sparse-max-len 8` and record it as a scope change; if it still does, profile before any other sparse work. Lowering the cap changes the stored `backend_params` and the seal (sections 4.1, 4.5) and **does not waive the memory gate**: the pilot is re-run at 8 and the gate applies unchanged.

For orientation only: GitHub's tree listing for the pinned Kubernetes commit is reported to show about 27,600 regular blobs and about 244 MB before filtering, with single files above 5 MB. Those are unverified metadata counts, not manifest measurements or memory estimates; the week-1 manifest replaces them.

Upper bounds used for planning, with `T` the manifest's text bytes: trigram postings ≤ `T`; sparse postings are expected to be ≤ `2T`, which a property test checks as `len(build_all(s)) ≤ 2·len(s)`.

### 4.5 Query planning

Planning has two stages so that both backends share everything that is hard to get right.

**Budgets, checked before anything is allocated.** Exceeding any of them sends the query straight to the reference command (section 2.4), counted as a budget fallback.

| Budget | Value |
| --- | --- |
| pattern length | `PATTERN_MAX_BYTES = 4096` |
| AST depth / nodes | `AST_MAX_DEPTH = 64`, `AST_MAX_NODES = 4096` |
| nodes after repetition expansion | `PLAN_MAX_NODES = 8192`, computed arithmetically before expanding |
| literal leaves / total literal bytes in a query | `QUERY_MAX_LITERALS = 1024`, `QUERY_MAX_LITERAL_BYTES = 65,536` |
| decoded posting bytes per query | `POSTING_BUDGET_BYTES = 8 MiB` |

**Query algebra.** A `LiteralQuery` is a formula over `Lit(bytes)`, `And`, `Or` and `ALL` (no constraint). The planner cannot express "nothing". The identities are part of the specification:

- `Lit("") = ALL`. In stage 2, a literal shorter than 3 bytes becomes `ALL`.
- `And(x, ALL) = x`; `And()` with no operands is `ALL`.
- `Or(x, ALL) = ALL`. `Or` is only ever built over a non-empty set.
- Dropping an operand of an `And` is always allowed. Dropping an operand of an `Or` is never allowed; the `Or` becomes `ALL` instead.
- If every operand of an `And` is skipped during evaluation, the result is `ALL`, never the empty set.
- Only a posting list that is actually empty, or a key that is absent from the lookup table, yields an empty candidate set.

**Stage 1, backend-independent: regex AST → `LiteralQuery`.** For each node the analysis computes, following Cox:

- `exact`: either *unknown*, or a finite set that contains **every complete string** the node can match;
- `prefix`, `suffix`: non-empty sets such that every match starts (ends) with a member; `""` means no information, and a node that can match the empty string always has `""` in both (asserted in code);
- `query`: a `LiteralQuery` that any line containing a match must satisfy.

`q(e)` means `Or(Lit(s) for s in exact)` when `exact` is known and `query` otherwise; `P(e)` and `S(e)` mean `exact` when known, else `prefix` / `suffix`.

| Construct | Result |
| --- | --- |
| Literal scalar | `exact = {its UTF-8 bytes}` |
| `^`, `$`, `\b`, `\B`, empty | `exact = {""}` (assertions consume no bytes) |
| Positive class whose expanded member set has at most `CLASS_MAX = 8` scalars | `exact =` the members |
| Larger class, negated class, `\d \w \s \D \W \S`, `.` | unknown; `prefix = suffix = {""}`; `query = ALL` |
| Alternation `a\|b` | `exact = exact(a) ∪ exact(b)` if both known and the union fits `SET_MAX`; otherwise unknown with `prefix = P(a) ∪ P(b)`, `suffix = S(a) ∪ S(b)`, `query = Or(q(a), q(b))` |
| Concatenation `ab` | if both exact and `\|exact(a)\| · \|exact(b)\| ≤ SET_MAX` and no product string exceeds `EXACT_MAX_LEN`: `exact = exact(a) × exact(b)`. Otherwise unknown, with `prefix = P(a)`, extended to `exact(a) × P(b)` only when `exact(a)` is known and the product fits; `suffix` the mirror image; `query = And(q(a), q(b), boundary)` |
| `e?` | `exact(e) ∪ {""}` if known and it fits; otherwise `prefix = suffix = {""}`, `query = ALL` |
| `e*`, `e{0,…}` | unknown; `prefix = suffix = {""}`; `query = ALL` |
| `e+` | unknown; `prefix = P(e)`, `suffix = S(e)`, `query = q(e)` |
| `e{n,m}`, `n ≥ 1` | rewritten to `k = min(n, REPEAT_EXPAND_MAX = 4)` copies of `e` followed by `e*`. The rewritten language is a superset. |
| Root | `q(root)` if exact; otherwise `And(query, Or(Lit(p) for p in prefix), Or(Lit(s) for s in suffix))` |

Caps: `SET_MAX = 64` strings per set, `EXACT_MAX_LEN = 64` bytes, `AFFIX_MAX_LEN = 32` bytes.

**How an oversized set is handled.** This is the rule revision 1 got wrong.

- An `exact` set is **never shortened**. A shortened string is not a complete match and must not be concatenated as one. (Counter-example from the review: for `[ab][ab][ab][ab][ab][ab][cd]Z`, keeping six-byte prefixes as "exact" and appending `Z` would demand `a` or `b` right before `Z` and reject `aaaaaacZ`.)
- When an `exact` set would exceed a cap, the size is computed first and the set is not built. The node becomes *unknown*. Its `prefix` and `suffix` are derived separately from its operands as in the table, and each operand's own requirement `q(·)` stays in `query`.
- Only `prefix` and `suffix` sets may be shortened: prefixes to their first `k` bytes, suffixes to their last `k`, for the largest `k ≤ AFFIX_MAX_LEN` that brings the set within `SET_MAX`. A shorter prefix of a prefix is still a prefix. `k = 0` always works and gives `{""}`.
- `boundary = Or(Lit(s + p))` over shortened copies of `S(a)` and `P(b)`, shortened until the product is within `SET_MAX`. A suffix of the left match followed by a prefix of the right match is a substring of the whole match, so this is a necessary condition. If only `{""}` is left on both sides, `boundary = ALL`.

How the named cases come out:

- **Alternation.** `(pika|rai)chu` gives `Or(Lit("pikachu"), Lit("raichu"))`. `foo|a` and `foo|` have a branch with no usable literal, so the whole query is `ALL`.
- **Classes.** `[rbc]at` gives three literals. `duck\sand\srun` gives `And(Lit("duck"), Lit("and"), Lit("run"))`. A dot or wide class breaks adjacency: `ab.cd` requires `ab` and `cd`, each too short for a gram, so it scans; it never requires `abcd`.
- **Repetition.** `(ab)+c` requires `ab` and the boundary literal `abc`. `x*`, `x{0,2}` and `\d{3}` contribute nothing. `(ab){3}` becomes `ababab`.
- **`-F`** yields an AST that is a plain concatenation of literal scalars, which then goes through the same pipeline, including the `-i` rewrite below. It is not turned into a `Lit` directly.

**Case-insensitivity (`-i`).** The index stays case-sensitive. After parsing (regex or fixed string) and before the analysis, the AST is rewritten:

1. An ASCII letter becomes a class of its lower and upper forms. For `k`/`K` the class also contains U+212A KELVIN SIGN; for `s`/`S` it also contains U+017F LATIN SMALL LETTER LONG S. Those are the only non-ASCII scalars whose simple case folding is an ASCII letter.
2. **Every non-ASCII scalar** in the pattern becomes a wide class (no constraint), whether or not it is a letter. U+0345 is a combining mark that folds to U+03B9, so a literal byte key for it would exclude a line that ripgrep matches.
3. A positive class is first expanded to its member set (ranges included), then closed under rule 1, and only then compared with `CLASS_MAX`. So `[K]` becomes the three scalars `K`, `k` and U+212A, and `[a-z]` is wide. A class with any non-ASCII member becomes wide.
4. ASCII non-letters are unchanged.
5. If anything in the pattern is not covered by rules 1–4, the query is not planned.

Long literals under `-i` lose selectivity as the caps bite, more so on the sparse backend, where long grams have too many case variants. That is measured as stratum S7, not hidden. Folding keys at index time is the alternative, recorded in ADR-0005 and not built.

**Stage 2, backend-specific: `LiteralQuery` → `GramQuery`.** Each `Lit(s)` becomes `And(Gram(g) for g in scheme.query_grams(s))`, or `ALL` when the scheme returns `None`.

- **`trigram`.** `index_grams(line)`: every 3-byte window. `query_grams(s)`: every 3-byte window of `s`; `None` if `len(s) < 3`.
- **`sparse`.** Each adjacent byte pair has weight `zlib.crc32` of the two bytes. With `min_len = 3` and `max_len` taken from the index, a substring of length `min_len` to `max_len` is *eligible* if the weights of its first and last pairs are both strictly greater than every pair weight inside it. A 3-byte substring has no interior, so every trigram is eligible. Eligibility depends only on the substring's own bytes and length.
  - `index_grams(line)` = `build_all`: every eligible substring of the line, at most `max_len` work per position.
  - `query_grams(s)` = `build_covering`: the eligible substrings of `s` that are maximal, meaning not contained in another eligible substring of `s`; `None` if `len(s) < 3`.
  - Ties are decided by the strict inequality alone, by the same function at build and query time.
  - At query time only the pair weights of the literal are computed. The 65,536-entry table is built in index workers only, never per query.

Grams are byte strings. A gram may start or end in the middle of a UTF-8 sequence; that is fine because both sides slice the same bytes.

**The query scheme is built from the index, and from nothing else.** Maximality depends on `max_len`: for the literal `abaaaaaab` the two end pairs are both `ab` and outweigh the interior `ba` and `aa` pairs, so with `max_len = 16` the only maximal interval is the whole nine-byte literal, while an index built with `max_len = 8` never stored that key. A reader that assumed 16 would find no candidates and report a clean miss on a matching file. Therefore:

- `bootstrap.py` constructs the `GramScheme` for a search **only** from the `backend`, `min_len`, `max_len`, `weight` and `key` recorded in that backend's `meta.json`. There is no CLI flag, environment variable or module constant for them on the query side; `--sparse-max-len` exists on `trigrep index` alone (default 16, alternative 8).
- `Search` refuses, before any lookup and with exit code 2, an index whose parameters are missing, unknown, outside the supported set (`max_len` 16 or 8, `min_len` 3, `crc32-bigram`, `blake2b8-le`; for `trigram`, `len` 3 and `be24`) or different from the scheme it was handed.
- The same parameters are part of the seal record (section 4.7), so a trusted verification also pins them.

**Evaluation.** The simplifier flattens nested `And`/`Or`, removes duplicates and applies the algebra above. `And` nodes evaluate their smallest list first (by `n_docs`), stop at an empty result, and skip a gram whose list covers more than `DENSE_SKIP_FRACTION = 0.5` of the files. Decoded lists are cached per query by key up to `POSTING_BUDGET_BYTES`; going over is a budget fallback, not an error. `SCAN_FRACTION`, `DENSE_SKIP_FRACTION` and `GALLOP_RATIO` are fixed here, before any measurement. If they are ever tuned it will be on `workloads/dev/`, never on workload A.

### 4.6 The soundness rule

Let `M` be the manifest. For a planned query (pattern `p`, flags from the planned row of section 2.2), let `T(p) ⊆ M` be the files in which ripgrep 16.0.0, run as the reference command of section 5.2, reports at least one match, and let `C(p) ⊆ M` be the files trigrep passes to the verifier.

> **Soundness.** For every snapshot and every planned query: `T(p) ⊆ C(p)`.
> The index may add files to the candidate set. It may never remove a file that matches.

Soundness covers matches only. It says nothing about whether a pattern compiles; error equivalence is a separate obligation (E below). It is also a statement about a trusted session (section 4.7): a directory verified against a seal record kept outside it.

| Rule | Statement | Tested by |
| --- | --- | --- |
| **S1 literal soundness** | If a line contains a match of `p`, the line satisfies `LiteralQuery(p)`, reading `Lit(s)` as "`s` is a substring of the line". | Pinned `rg` is the oracle for acceptance and line semantics; Python `re` is a secondary check on the common ASCII case-sensitive subset only. Hypothesis draws patterns from the grammar over a small alphabet (`a b c A K k s S _ é`, U+212A, U+017F, U+0345, one three-byte scalar) and draws lines two ways: at random, and **built to match** by sampling the pattern, so the implication is not vacuous. Exhaustive check of about 200 fixed patterns against every string of length ≤ 6 over `{a, b}`. Fixed witnesses: `^foo$`, `ab.cd` against `abécd`, `ab.*cd`, `ab(x){0,2}cd`, `a*`, `foo\|`, `foo\|é`, the seven-class counter-example above against `aaaaaacZ`, lines ending in LF, CRLF and no final newline. Each cap is tested at its value, one below and one above. |
| **S2 gram soundness** | For every literal `t` and every line `d` that contains `t`: `query_grams(t) ⊆ index_grams(d)`. `None` is no constraint. | Contract test for both schemes, plus the stronger checks below, because S2 alone would accept an empty cover. |
| **S2+ sparse oracles** | `build_all` equals an independent brute-force list of eligible intervals; `build_covering` equals an independent brute-force list of maximal eligible intervals. | Every string of length ≤ 9 over a 3-symbol alphabet under five weight tables (real CRC32, all equal, two-valued, increasing, decreasing), and for each such string **every embedded substring** as the query. All of it is run at **both** supported caps, 16 and 8. Added cases: lengths 7, 8, 9, 15, 16, 17 and 40; equal end weights versus equal interior weights; repeated pairs; literals of length 0–2; arbitrary byte slices that split a UTF-8 sequence. The `abaaaaaab` witness: the test first asserts the weight ordering it relies on, then builds a corpus holding only that literal and `xyz` at each cap and requires the literal's file to be a candidate when read with the stored parameters. Cross-configuration: handing `Search` a scheme with a cap other than the stored one is refused, in both directions. |
| **S3 index fidelity** | The posting list for `key(g)` contains every document with a line whose `index_grams` include `g`. | Disk index equals `MemoryIndex` on drawn corpora; codec round-trip; chunk carry-over equals whole-line extraction; mid-file spill with duplicate removal equals a single pass; multi-pass merge equals one in-memory build; the 9 MiB single-line fixture; a singleton batch larger than `BATCH_BYTES`. |
| **S4 monotone evaluation** | Every cap, skip and shortcut replaces a subformula by `ALL` or by a superset. | Unit test per identity in the algebra; forced key collisions; forced dense skips, including "all operands skipped gives `ALL`"; in these tests only recall is required. |
| **E error equivalence** | For any pattern and accepted flags, trigrep's exit code is ripgrep's, and when ripgrep exits 2 the diagnostics are ripgrep's. | Gate cases: empty manifest, key absent from the lookup table, invalid backreference, valid but unsupported pattern, literal LF, `zzz(\w{1000}){10}`, excessive nesting. |

Properties on top:

- **P-end.** Hypothesis draws a tiny corpus (up to 8 files) and a pattern, builds a real on-disk index with each backend, and asserts `candidates ⊇ files ripgrep matches`, then that output, exit code and diagnostics equal ripgrep's.
- **P-sub.** For pure literals of length ≥ 3, with exact keys and no evaluation shortcuts, the sparse candidate set is a subset of the trigram candidate set. The argument: every trigram *occurrence* in the literal extends to a maximal eligible interval, and a document holding that interval holds the trigram. Byte coverage alone would not show this. P-sub is not required under collisions or dense skips.
- **P-useful.** A planner that always scans would pass every test above. So candidate sets are asserted **before** fallback: a fixed list of patterns must come out planned with a candidate set strictly smaller than the manifest on the mini corpus, and the gate summary reports the share of S1–S6 queries that were planned.

The tests are evidence, not a proof. The exhaustive checks are exhaustive only over their stated bounds. The written argument for S1–S4 lives in `docs/soundness.md` and is reviewed before each backend's gate.

### 4.7 Trust boundary: a verified immutable export, anchored outside the directory

**The seal record.** `trigrep index --seal-out FILE` writes, at build time and outside the index directory, a small JSON record:

```
{ "seal": "<SHA-256 of <backend>/meta.json>", "commit": "...", "manifest_digest": "...",
  "format_version": 1, "backend": "sparse", "backend_params": { ... },
  "trigrep_version": "...", "built_utc": "..." }
```

For the two benchmark corpora the records are committed as `results/seals/<corpus>-<backend>.json`. For any other index, the user keeps the file wherever they trust and passes its path.

**Trusted verification** is `trigrep verify --index DIR --backend B --expect FILE`. It exits 2 unless all of this holds:

- the seal in the record equals the SHA-256 of `<backend>/meta.json`, and the record's `commit`, `manifest_digest`, `format_version`, `backend` and `backend_params` equal those in `snapshot.json` and `meta.json`;
- the digest chain of section 4.2 holds down to every `.bin` file;
- the index root, every intermediate directory, every index file and every file under `tree/` is a real directory or regular file: no symbolic link, junction or other reparse point anywhere on the way, not only at the leaves;
- the set of paths found by walking `tree/`, **files and directories both**, equals exactly the set implied by the manifest: nothing missing, nothing extra, no entry of the wrong type;
- every manifest file hashes to its recorded blob id, **and** its size and `mtime_ns` equal `files.bin`, so a file that was merely touched fails here rather than later as a stale candidate;
- the structural checks of section 4.2 pass for every lookup entry and every posting list.

**Bare `trigrep verify`** (no `--expect`) runs the same checks against the local `SEAL` and prints `DIAGNOSTIC ONLY: internal consistency, not provenance`. It is useful for finding disk damage. It cannot establish trust: in a three-file index where only document 0 contains `abc`, changing that one-byte posting to 1 and recomputing the local digests leaves a list that is sorted, in range and the same length over unchanged blobs, and bare verify passes while `-F abc` misses the file. Bare verify never satisfies the gate, the benchmark harness or a CI cache restore.

**What the seal does and does not establish.** The seal shows that the directory is byte-for-byte the one the builder produced. That the builder's posting lists were complete when produced is established by the builder itself and rule S3, not by the seal.

**Exactness is claimed for a trusted session and nothing else.** A trusted session is: a trusted verification passes; searches run; the verified files and the directory membership are not changed in between. If any part of the directory is replaced, restored from a cache or rebuilt, the session ends and a new trusted verification is needed. `make gate` and `make bench` enforce this mechanically: they refuse to start without a committed seal record, run the trusted verification before the first query and **again after the last one**, and void the whole session if the second one fails.

**What a single search does on its own is best effort**, and is documented as that: it builds its gram scheme from `meta.json` and refuses incompatible parameters, checks magics and versions, runs the structural checks on every entry and list it touches, and compares each candidate's size and `mtime_ns` with `files.bin`, exiting 2 with `stale index` on a difference. It cannot detect an edit to a file that is not a candidate, a file added to `tree/`, a same-size edit with the timestamp restored, or a wrong posting list that is well formed.

**Tests**, for trusted verify, bare verify and search separately: an edited file; a touched but unchanged file; an added file; an added empty directory; a deleted file; a file replaced by a link; a linked intermediate directory; a damaged posting list; the **resealed wrong posting** above (bare verify passes, trusted verify fails); and a **substituted valid index** (a correct index of another commit, or of the same commit with another backend or cap, put in place: trusted verify fails on the binding).

The trusted verification is outside the timed region, every results table says so, and its wall time enters the fixed cost of the break-even analysis (section 6.8). The tree is written read-only.

---

## 5. The correctness gate: differential testing against ripgrep

### 5.1 Pinned ripgrep

**ripgrep 16.0.0** (released 22 November 2026). A hash of the release archive cannot vouch for the program that actually runs, so `tools/ripgrep.lock` records, for each platform used (`x86_64-unknown-linux-musl`, `x86_64-pc-windows-msvc`), **two** values:

- `archive_sha256`: copied once from the release's `.sha256` asset in week 1, and from then on checked against the committed value, not against the download;
- `executable_sha256`: the SHA-256 of the extracted `rg` binary, computed in week 1 from an archive that passed the first check, and committed.

`make setup` downloads the archive, checks it, extracts the executable to `tools/bin/` read-only, and checks the executable hash.

The pinned-engine contract covers **every** command, ordinary `search` included: before starting any child, trigrep hashes the file at `TRIGREP_RG_PATH` and refuses, with exit code 2, anything whose SHA-256 is not the `executable_sha256` for the platform. The version string is not trusted. Within one command the same verified executable is used for the reference, candidate verification, validation and the scan fallback. The hashing time on each search is a named phase in `--stats` and part of the measured CLI time. A test substitutes a different program that prints the same `rg --version` text and requires the refusal.

Checked against the 16.0.0 sources while writing this: `--in0` exists and reads NUL-terminated paths, from stdin when given `-`; an empty list is an error ("requires at least one path"); with no path argument ripgrep guesses between the current directory and stdin; sorting or a single file forces one thread; automatic memory maps are used only for at most ten paths that are all files. My development machine currently has ripgrep 15.2.0; nothing run there counts as a 16.0.0 result.

### 5.2 Exact invocations

Every run uses `cwd = <index>/tree`, the environment variables `RIPGREP_CONFIG_PATH` and `RIPGREP_THREADS` removed, and the same common prefix:

```
COMMON = rg --no-config --no-ignore --hidden --color never --no-heading -H -n
```

| Run | Command | stdin |
| --- | --- | --- |
| Reference (ordered) | `COMMON --sort path FLAGS -e PATTERN .` | null device |
| Baseline (as timed) | `COMMON FLAGS -e PATTERN .` | null device |
| Verify candidates | `COMMON [--sort path] FLAGS -e PATTERN --in0=-` | binary stream of UTF-8 records `./dir/file` (native separator on Windows), each NUL-terminated, in doc-id order |
| Validate (no candidates) | `COMMON FLAGS -e PATTERN -` | empty stream |
| Scan fallback | the reference command, or the baseline command under `--unordered` | null device |

- Discovery always gets the explicit path `.`, so ripgrep never guesses about stdin, and prints paths as `./dir/file`. Candidates are given with the same `./` prefix (native separator on Windows), so both sides print identical path bytes. A file named `-` is `./-`.
- The candidate list goes through `--in0=-`, so there is **one** verify process per query, no argument-length estimate and no batching. Verify is never called with an empty list; that case is the validate run.
- Each record of the list is a separate input root for ripgrep. `--sort path` orders the entries found under one root; it does not reorder separate roots. In ordered mode the output order across candidates is therefore the order of the list, which is why the list is written in doc-id order and why doc-id order must equal the reference's walk order. The stream is written as bytes, never through a text-mode pipe.
- `--no-ignore --hidden` are passed on every run, including runs over explicit files, where they change nothing.
- The tree contains exactly the manifest and no file with a NUL, so ripgrep's different treatment of discovered and explicitly named files (ignore rules, binary detection) has nothing to act on.

### 5.3 Normalisation

- **Ordered mode (default):** none. Standard output must be **byte-identical** to the reference.
- **`--unordered` mode and the timed baseline:** output order across files is not compared. Both outputs are split at LF, the records are sorted byte-wise, and the SHA-256 of the result must be equal. Records are unambiguous because neither a path in the manifest nor a matched line can contain LF.
- **Checked independently of the output comparison, in both modes:** the exit code, and for runs that exit 2 the standard error text. Errors are compared once per query; there are no batches.
- Windows prints native separators on both sides; the byte-identical claim is per platform. The authoritative gate runs on Linux; the Windows CI job runs G2 and G4 with the pinned Windows binary.

### 5.4 Query corpus

G1–G4 apply to **every implemented backend**. Final sign-off needs both backends green; a trigram-only pass is the partial-scope result.

| Set | Contents | Where it runs |
| --- | --- | --- |
| G1 frozen workload | every query of workload A (section 6.3), both modes | CPython in CI; Kubernetes on the benchmark host (`make gate CORPUS=kubernetes`), summary committed to `results/gate/` |
| G2 fixtures | cases adapted from ripgrep's own `tests/` (MIT/Unlicense, attributed) inside or near the subset, plus this project's own list below | CI, on `tests/fixtures/corpus-mini/` |
| G3 drawn patterns | hypothesis patterns from the full grammar, deliberately including unsupported and invalid ones; 300 examples per backend in CI with a fixed seed, 5,000 in the local `thorough` profile | CI, on the mini corpus |
| G4 regressions | one minimised case for every mismatch ever found | CI |

`corpus-mini` is about 60 hand-written files turned into a throwaway git repository at test time, most of them unrelated filler so that no test gram is dense and no query reaches the scan threshold: CRLF lines, a UTF-8 BOM, non-ASCII identifiers, `FOO`, one file containing U+212A followed by `at`, one containing U+017F followed by `at`, a line with `foo` followed by U+03B9, a very long line, an empty file, a file without a final newline; a file named `-`, names with spaces, a dot-file, a tracked file that a `.gitignore` in the tree would ignore, directories whose names sort differently by component and by whole string; and files that must be excluded (binary, Latin-1 content, two paths that differ only in case, `Dir/a` beside `dir/b`, a file `A` beside `a/b`, a path with a control character).

G2's own cases, each compared with the reference on output, exit code and diagnostics:

- **Paths and invocation:** path spelling for discovery versus candidates; a single candidate; exactly two candidates that are not adjacent in doc-id order and live in different directories, on both platforms; `./-`; hidden and ignored-but-tracked files; directory ordering; an empty manifest; every directory-alias group absent from both sides.
- **Case folding:** `-F -i foo` against `FOO`; `-i [K]at` against the file with U+212A followed by `at`; `-F -i sat` against the file with U+017F followed by `at`; `-i [a-z]`; `-i` with `foo` followed by U+0345 against `fooι`. For the first three the test asserts the **pre-fallback candidate set** as well as the final bytes: the outcome must be planned, the target file must be a candidate, and the candidates must be fewer than the manifest. A query that passed only by scanning fails the case.
- **Sparse parameters:** the `abaaaaaab` witness at caps 16 and 8, and the cross-configuration refusals of section 4.6.
- **Engine pin:** a substituted executable with the same version string is refused by `search`, `index`, the gate and the harness.
- **Errors (rule E):** the list in section 4.6.
- **Caps:** patterns on both sides of `SET_MAX`, `CLASS_MAX`, `EXACT_MAX_LEN` and each budget.

If the CPython gate is too slow for CI and a subset is used there, the full CPython gate must also be run on the host and committed, like Kubernetes. A cached index in CI is used only if the **trusted** verification passes on the restored copy against the committed seal record (which includes sizes and timestamps); otherwise it is rebuilt and the new seal must equal the committed one.

### 5.5 What counts as a failure

Any one of: a differing byte of standard output in ordered mode; a differing record multiset in unordered mode; a differing exit code; differing diagnostics on an exit-2 case; a crash or timeout in trigrep; a trusted verification failing before or after the run, or a missing seal record; an executable whose hash is not the pinned one; a P-useful or pre-fallback candidate assertion failing.

The tolerance is zero. There is no allow-list: CI fails if `tests/differential/` contains `xfail` or `skip`. **CI blocks merges on G1 (CPython), G2, G3 and G4.** No Kubernetes number is published unless a passing Kubernetes gate summary from the same commit, with the index seal, is in `results/gate/`. A mismatch is fixed by widening the plan, never by narrowing the test.

---

## 6. Benchmark methodology

### 6.1 Hosts

- **Benchmark host:** home server, Intel i5-8250U (4 cores, 8 threads), 8 GB RAM, Linux, no GPU. The machine is being reinstalled; distribution, kernel, filesystem, storage model and whether the disk is rotational are captured in each run's manifest. CPU governor `performance`, nothing else running, mains power.
- **Development host:** Windows 11 laptop. Timings taken there are never reported.

### 6.2 Systems compared

All systems search the **same exported `tree/`** on the same filesystem: one export per corpus, shared by both backends (section 4.2), with one set of recorded sizes and timestamps.

| System | What is timed |
| --- | --- |
| `rg` (baseline) | the baseline command of section 5.2: default threads, default memory-map choice |
| `trigrep[trigram]`, `trigrep[sparse]` | the whole `trigrep search --unordered` process: interpreter start, index open, planning, posting reads, candidate checks, and the ripgrep child (verify, validate or scan) |

Complete CLI wall time is the headline. A wrapper around ripgrep has fixed costs that an index does not explain, so three things are reported **beside it, never instead of it**:

- **Per-phase times** from `--stats` in a separate pass: start-up and index open, engine hash check, plan, lookup and decode, candidate path checks, child process time; plus child invocation kind, files and bytes handed to the child, candidates before fallback, and the fallback reason.
- **Wrapper control:** `trigrep search --force-scan` (skip the index, run the scan fallback) against plain `rg` on a control set of 3 queries per stratum (27 with both S4 halves; 24 is used below, taking 3 from S4 as a whole). The difference is the wrapper's cost with no index benefit.
- **Engine-setting control** on the same control set: ripgrep verifies a short candidate list with one thread when there is a single file and may use memory maps for at most ten files, while a directory walk uses neither rule. So the control set is also run with `--no-mmap -j1` on both sides. The four settings are named in section 6.6. A saving is attributed to gram selection only where it survives these controls; path discovery and file-access mode are named as separate contributors.

### 6.3 Workload A (committed, synthetic, balanced)

`scripts/gen_workload.py --corpus NAME --seed 1729` draws queries from the corpus's own identifiers and from fixed templates, measures each one with ripgrep, and writes `workloads/A/<corpus>.jsonl`. Rules:

- Sampling is without replacement; no pattern appears twice in a corpus's set.
- S1–S4 are run with `-F`; S5–S6 and S8 as regexes; S7 with `-i` (half with `-F`).
- 30 queries per stratum, S4 being one stratum of two halves, so 8 strata and 240 queries per corpus. If a stratum cannot be filled, it keeps what exists and the shortfall is recorded in `workloads/A/MANIFEST.json`; it is not padded from another stratum.
- **Output-cap screening happens before the freeze, with the reference only.** Every system must print the same records, so the reference command's output size is the output size. A drawn query whose reference output exceeds the 64 MiB spool cap is discarded and redrawn while the set is being built. After the freeze no query is ever removed: an overflow in a later run is a failed run.
- Selection uses ripgrep and trigram statistics of the corpus only. It does not depend on the sparse backend, which does not exist when the set is frozen.
- The cold-run ids (`workloads/A/cold_ids.json`) are the first 5 queries of each stratum in seeded order; for S4 that is the first 3 of S4a and the first 2 of S4b. A stratum with fewer than 5 queries contributes all it has, and the block counts in section 6.6 shrink accordingly; the actual counts are printed with every table.
- The files and the cold id list are frozen by SHA-256 when the trigram gate merges, before any timing exists. Later changes need an ADR.

| Stratum | Shape | Selection rule |
| --- | --- | --- |
| S1 | rare long literal | identifier of ≥ 8 bytes found in more than 0 and at most 0.1% of files |
| S2 | common literal | identifier of ≥ 5 bytes found in more than 5% of files |
| S3 | short literal | 3–4 bytes, any non-zero frequency |
| S4a (half of S4) | trivial miss | absent literal containing a trigram that occurs nowhere in the corpus (15 queries) |
| S4b (half of S4) | miss with survivors | absent literal all of whose trigrams occur in at least one common file (15 queries) |
| S5 | alternation | 2–4 literals of ≥ 5 bytes joined by `\|` |
| S6 | literal with wildcards | fixed templates such as `def \w+_test\(`, `foo.*bar`, small classes |
| S7 | case-insensitive | S1 and S2 literals not otherwise used, with `-i` |
| S8 | scans | patterns that plan to `ALL` (`\w+\d`, `foo\|a`), chosen to have bounded output; no `-v` |

Each query also carries a selectivity bin from its measured match-file fraction, with disjoint endpoints: `0`; `(0, 0.1%]`; `(0.1%, 1%]`; `(1%, 10%]`; `(10%, 100%]`. Results are tabulated by stratum and by bin, and for each backend separately as planned, plan-`ALL`, threshold fallback and budget fallback.

Workload A is **synthetic**, and its equal-sized strata make any all-queries figure a **balanced synthetic mix**, labelled that way. These are not observed queries from anyone.

### 6.4 Cache states

- **Warm.** Two discarded executions of each (system, query), then the timed samples.
- **Cold (Linux).** What is done, stated exactly and not claimed as proof:
  A cold block is one query and one repetition. Inside it, **for each system in turn**:
  1. A root helper (`scripts/drop_caches.sh` under `sudo -n`) runs `sync` and writes `3` to `/proc/sys/vm/drop_caches`. Nothing else runs privileged. The host is my own dedicated machine.
  2. Unprivileged, the command about to be timed is run once against a small **warm-up index** built from `corpus-mini` on the same disk (for the baseline, `rg` over its tree; for trigrep, `trigrep search` with that backend). That makes the binary, the interpreter and the imported modules resident without touching the corpus or its index.
  3. That system's sample is timed.

  So there is one reset per timed launch, not one per block, and no system benefits from pages another system just read.
  
  Cold therefore means **cold corpus and cold index, warm executables**, and every cold table says so. A reset before every query models repeated eviction, not a normal working session.
- **Validation of the reset.** A pilot before the cold runs uses `fincore` on a sample of tree files and on the index files to show that the reset leaves them non-resident and that step 2 does not bring them back. During the runs, each block records `Cached` from `/proc/meminfo`, the helper's exit status, and the device's sectors-read delta, as diagnostics.
- **Failed resets, declared in advance.** A reset has failed if the helper exits non-zero, or if a `fincore` spot check of `lookup.bin` and five fixed tree files after step 2 shows any resident page. A failed reset for any system voids the **whole block** (all systems for that query and repetition), which is repeated in full; the diagnostics are kept and the number of repeated blocks is reported. No sample is ever dropped because of its timing or its read count: zero device reads can be a legitimate cheap miss.
- **Cold (Windows).** Not measured. I know of no way to evict a directory tree from the Windows standby list that is both unprivileged and verifiable.

### 6.5 Procedure

- One query at a time, closed loop. The unit is a **block**: one query, one repetition, every system once, in an order shuffled with the run seed and recorded. Systems are interleaved per repetition, not per query.
- The timer (`time.perf_counter_ns`) runs from spawning the child to its exit. Standard output and standard error are drained the same way for every system, into spool files on tmpfs capped at 64 MiB. Queries were screened against this cap before the freeze (section 6.3); a spool that overflows during a run fails that run. Normalising, sorting and hashing happen **after** the timer stops.
- Every sample's exit code and normalised output hash must equal the baseline's; one mismatch voids the run.

### 6.6 Timed matrix

| Experiment | Blocks | Systems or settings per block | Samples per block | Runs | Timed launches |
| --- | --- | --- | --- | --- | --- |
| `warm_latency` | 480 queries (240 per corpus) | 3 | 5 (after 2 warm-ups) | 3 | 21,600 (30,240 with warm-ups) |
| `cold_latency` | **240 cold blocks**: 80 queries (40 per corpus) × 3 repetitions | 3 | 1 | 1 | **720**, each preceded by its own reset and warm-up |
| `wrapper_control` | 48 queries (24 per corpus) | 4 | 5 | 1 | 960 |

The three warm runs are on separate boots. If only the trigram backend passes its gate, warm and cold have 2 systems per block.

The four `wrapper_control` settings, all run on every control block in an order shuffled per block with the run seed, all warm, all with the trigram backend (the backend that is certain to exist; sparse is not added to the controls):

| Setting | Command |
| --- | --- |
| C1 | baseline `rg`, defaults (section 5.2) |
| C2 | `trigrep search --backend trigram --unordered --force-scan` |
| C3 | baseline `rg` with `--no-mmap -j1` added |
| C4 | `trigrep search --backend trigram --unordered`, with `--no-mmap -j1` added to its ripgrep child through the benchmark-only setting `TRIGREP_RG_EXTRA_ARGS`, which is recorded in the stats |

C2 against C1 is the wrapper's cost. C4 against C3 is the index benefit with thread count and file access matched. The default-setting comparison for the same queries comes from `warm_latency`.

### 6.7 Statistics

- For each run separately, per (corpus, stratum, system): **p50, p95, p99** over that run's samples, with the count. A warm cell has 150 samples per run, from 30 queries; those are not 150 independent observations, and the p99 rests on one or two of them. The table gives the three runs' values side by side and their spread, not a pooled figure.
- The primary comparison is paired at the query level: per query, the median over samples of each system; per stratum, the distribution of the per-query difference and ratio against the baseline, and **the number of queries where ripgrep is faster**.
- Cold results come from 5 query identities per stratum. They are **descriptive only**: per-query medians and the range, no p95 or p99, no interval.
- Counts after any voided block or removed query are printed with every table.
- From the untimed stats pass: candidate files and fraction, posting lists looked up, posting bytes decoded, outcome class.

### 6.8 Break-even analysis

For a group of queries with weights `w` (a stratum, a bin, or the balanced synthetic mix), let `F` be the fixed cost: build wall time (export plus that backend's index) plus one trusted verification (a trusted session needs both). Let `d = Σ w·(t_rg − t_tg)` be the weighted mean saving per query, from per-query medians.

```
N* = ceil(F / d)   if d > 0
N* = never         if d ≤ 0
```

- The mean is used because total time is additive.
- Uncertainty: a paired bootstrap over queries (10,000 resamples, fixed seed, the same weights) gives an interval for `d`; `F` is taken at its minimum and maximum over the three builds. The reported range for `N*` combines them. **If the interval for `d` includes zero, the upper end of `N*` is reported as unbounded**, not as a finite number.
- Reported with its bootstrap range per backend and corpus for the **warm** state only. For the cold state a single point value is given, from the descriptive per-query medians, with no interval and with the note that it models a cache reset before every query.
- Groups where the index never pays for itself are rows in the same table.
- No statement is made about whether a real session would amortise a build; this project has no session data for these repositories.

### 6.9 Index cost

Three build repetitions per corpus, so 12 measured backend builds in all. One repetition is: a fresh export into an empty directory (timed), then the trigram index and the sparse index on that export (each timed). The cost of a backend on its own is reported as export time plus its own index time, so the shared export is charged to each. The indexes used for the gate and for every timed query are the two from the first repetition, which share one export; their seal records are the committed ones. Recorded per build: wall and CPU time; the memory gate metric of section 4.4 with the two secondary figures; bytes of each index file as a share of the manifest's text bytes; number of keys and postings; peak temporary disk; `tree/` size, reported separately because the export is a second copy of the corpus; trusted verification wall time.

### 6.10 Host-time budget and stop rule

The budget for the final pass is **12 host hours**, counting everything that runs on the host for it: the 12 measured builds, the gates for both backends on both corpora, every trusted verification, the three experiments, and reruns.

The figures below are assumptions, not measurements. Week 3 replaces them: one warm block and one cold block are piloted on each corpus, and build and gate times come from the builds and gates already done by then.

| Item | Assumption | Hours |
| --- | --- | --- |
| `warm_latency` | 30,240 launches at 0.5 s | 4.2 |
| `cold_latency` | 720 launches at 12 s each for reset, warm-up and run (240 blocks of 3) | 2.4 |
| `wrapper_control` | 960 launches plus warm-ups at 0.5 s | 0.2 |
| Builds, gates, verification | unknown until the pilot; at the 3-hour rule of section 4.4, three Kubernetes sparse builds alone would be 9 hours | from the pilot |
| Reruns | 15% of the sum above | from the pilot |

The projection `H` is the sum with measured values. If `H` exceeds 12 hours, reductions are applied **in this order**, each disclosed in the README, until it fits:

1. warm samples per block from 5 to 3;
2. cold runs on Kubernetes only;
3. build repetitions from 3 to 1 for any corpus and backend whose single build takes more than an hour; that cell is then reported as one measurement with no spread, and the README says the three-repetition rule was not met there;
4. drop control settings C3 and C4.

**Stop rule.** If `H` is still above 12 hours after all four, the full matrix is not started. The trigram-only matrix on both corpora is run instead if its own projection fits, and the result is labelled partial scope with the sparse gate and build results published beside it. If even that does not fit, the project publishes gate results, build costs and the pilot blocks, and says that the latency comparison was not completed. No experiment is left half-run and then summarised.

Experiments (`make bench EXP=<name>`): `import_time`, `capacity_pilot`, `build_cost`, `selectivity` (untimed stats pass), `warm_latency`, `cold_latency`, `wrapper_control`, `breakeven` (derived), `backend_comparison` (derived: lookups, candidate fraction, index bytes, build time, break-even, trigram against sparse).

### 6.11 Honesty rules

- Every number in the README traces to `results/<experiment>/<UTC timestamp>/` containing `samples.jsonl`, `command.txt`, `git rev-parse HEAD`, the experiment file, the seed, and `manifest.json`: CPU, RAM, OS, kernel, storage, Python, git, the ripgrep version and executable SHA-256, the environment and flags used, and the path and content of the seal record the session was verified against.
- All outcomes are published, whichever way they fall. When ripgrep wins, the table says so; I expect that warm on CPython for several strata, but nothing is decided in advance.
- Synthetic workloads are labelled synthetic in every caption.
- Null results stay in the README, with the reason.
- Limitation stated up front: one 4-core laptop-class CPU, a pure-Python indexer and wrapper, two repositories, one query at a time, a trusted exported snapshot. Ratios between systems on this host, not production absolutes.
- Plots come only from `analysis/` scripts over committed raw data.

---

## 7. Datasets and pinned commits

### 7.1 Corpora

Both SHAs were resolved from the release tags through the GitHub API on 12 December 2026 (annotated tag dereferenced to its commit).

| Corpus | Repository | Tag | Commit SHA |
| --- | --- | --- | --- |
| CPython | https://github.com/python/cpython | `v3.14.0` (tagged 7 Oct 2025) | `ebf955df7a89ed0c7968f79faec1de49f61ed7cb` |
| Kubernetes | https://github.com/kubernetes/kubernetes | `v1.34.0` (tagged 27 Aug 2025) | `f28b4c9efbca5c5c0af716d9f2d5702667ee8a45` |

`scripts/fetch_corpus.py` does a depth-1 fetch of the exact SHA into `corpora/<name>.git` (git-ignored) and fails if the fetched commit differs. Week 1 commits `results/corpora/<timestamp>/manifest.json` for each: file counts, exclusions by reason, text bytes, largest files, manifest digest. Licences (PSF-2.0 for CPython, Apache-2.0 for Kubernetes) are recorded there. No corpus content is committed here except short patterns in the workload files.

### 7.2 Workload B: agent-informed pattern mix — deferred, optional stretch

Not part of the 4-week plan. It is attempted only if both backends are gated and the final comparison is published with time to spare. The section stays so that the constraints are fixed before anyone starts.

- **Dataset:** `nebius/SWE-agent-trajectories` on Hugging Face, https://huggingface.co/datasets/nebius/SWE-agent-trajectories. Licence **CC-BY-4.0**. 12 Parquet shards. Revision `68195a1450865274106246d0d0296a1d6807b88e`. Raw shards are never committed.
- **What a pilot on shard 0 showed** (run while the design notes were written): 6,670 trajectories covering 307 distinct `instance_id`s; first command tokens of 12,843 `search_dir`, 9,137 `search_file`, 1,301 `grep` and zero `rg`; 7,115 of the directory searches had an observation starting `Found <number> match(es) for`. One non-random shard and a conservative parser, not a dataset-wide rate. If B is attempted, the first version uses this one shard.
- **Order of work.** First freeze the tool semantics: read the SWE-agent definition of `search_dir` at the version the dataset used and write down how it treats its argument (in particular whether metacharacters are regex syntax or literal text) and how arguments are quoted and parsed. No mapping is written before that.
- **Extraction.** Turns emitted by the agent that contain exactly one fenced block (bare, `bash`, `sh`, `shell`) and are immediately followed by a `user` observation. `search_dir` is the source; `search_file` is tabulated separately as file-local and not used; `grep` and `rg` are counted only. Observations are classified as found, valid miss (kept), too many results, or malformed call (excluded, counted). Logged commands are **never executed**.
- **Mapping.** Each term is assigned to exactly one shape class by a published, mutually exclusive rule that covers every length (including 1–2 byte and medium-length terms, which map to "scan" and to a pooled literal class). Terms that fit no class are reported as **unmapped mass**. Weights are normalised over the mapped classes only.
- **What is not transferred.** Shape cannot give selectivity on an unrelated commit. The original hit and miss rates are reported as a description of that dataset and are **not** used as stratum weights; S4 gets no weight from them. The unknown selectivity split is handled by a sensitivity range (all rare to all common, miss share 0 to the observed share).
- **Weighting.** Equal total weight per `instance_id`, with the unweighted mix beside it.
- **Published artefacts.** Reviewed aggregates only (class counts, weights, unmapped mass), with attribution. Raw logged terms are not committed.
- **Labels and limits.** An agent-informed pattern mix; not a replay, not Cursor's traffic, nothing about agent latency, and no inference about session amortisation from action counts on other repositories. Until B is done the project is labelled a developer tool.

---

## 8. Milestones

Four milestones, one per week, one branch and one PR each. There is no separate M0: the skeleton work is the first part of M1 and is inside its hours. Each milestone ends with green `make check`, updated `docs/design.md` and `docs/roadmap.md`, and the measurable result below. Developer hours: 11 + 11 + 11 + 9 = 42, plus a 4-hour reserve for a failed gate or a rerun. The plan stays at four weeks; when something slips, the declared cuts are used, not more time.

| # | Week | Branch | Work, in order | Measurable result |
| --- | --- | --- | --- | --- |
| **M1 Reference and bounded trigram build** | 1 (11 h) | `feat/m1-reference-trigram-build` | Owner approval of section 3.5. **Checkpoint first (target: 4 hours in):** repo, uv, ruff, mypy, hooks, CI on Ubuntu; `tools/ripgrep.lock` with both hashes; one end-to-end fixture on `corpus-mini` (export → trigram index → `search -F` → compared with the reference command); and a check that the benchmark host is reachable and installed. Then: path domain and corpus manifests; the reference, verify-candidates and validate invocations with their path fixtures; streaming export; capacity pilot and memory sampler; streaming trigram build and reader; seal records and trusted `verify`. Windows CI job. ADRs 0001 (architecture), 0002 (verified export and seal), 0003 (stdlib-only runtime), 0004 (index format), written as each decision is implemented. | Checkpoint fixture green in CI. `results/corpora/`, `results/import_time/`, `results/capacity_pilot/` committed. Path and invocation fixtures pass against the pinned executable on both platforms. Both trigram indexes built on the host within the 2.0 GiB gate (`results/build_cost/`), seal records committed in `results/seals/`, trusted verification passing. S2 and S3 tests green for `trigram`. |
| **M2 Planner and trigram gate** | 2 (11 h) | `feat/m2-planner-trigram-gate` | Subset parser with budgets, literal analysis, algebra and simplifier, evaluator, all four query outcomes, `--stats`. Workload A drawn, screened and frozen with the cold id list. `docs/soundness.md`. Last, if time allows: the `-i` rewrite and its gate cases (ADR-0005); otherwise `-i` becomes scan-only. | **Trigram gate:** 0 mismatches on G1–G4 in CI and on Kubernetes (`results/gate/…/summary.json`, naming the seal record). S1, S4, E, P-end and P-useful green. Coverage ≥ 85% on `domain/` and `application/`. |
| **M3 Sparse backend and second gate** | 3 (11 h) | `feat/m3-sparse-gate` | `build_all`, `build_covering`, key hashing, scheme-from-`meta.json` construction and refusals, brute-force oracles at both caps, contract tests, sparse builds on the shared exports. ADR-0006 sparse gram definition, cover and stored parameters. Benchmark harness: blocks, per-system cold resets and the `fincore` pilot, spooling, recorder. One warm and one cold block piloted on each corpus; host-time projection `H` computed. | **Sparse gate:** 0 mismatches on G1–G4 in CI and on Kubernetes. S2+ (both caps, `abaaaaaab`) and P-sub green. Both sparse indexes built within the memory gate at the cap recorded in their seals. `results/host_time/` with measured seconds per launch, per cold launch and per build, and the reductions chosen under section 6.10. |
| **M4 Final comparison and ship** | 4 (9 h) | `exp/m4-comparison` | One final pass of `build_cost`, `selectivity`, `warm_latency`, `cold_latency`, `wrapper_control` under the stop rule; derived `breakeven` and `backend_comparison`; analysis scripts; README in the required order with limitations; `make reproduce`. | Final tables with links to raw data and seal records; gate summaries from the same commit; `make reproduce` rebuilds every headline table from `results/`. |

**If the M1 checkpoint slips past the first 6 hours**, cuts start immediately rather than at the end: the Windows CI job is reduced to G2 path fixtures only, and ADR-0004 moves to M2.

**If I fall behind later, cut in this order, before touching either backend or either corpus:** workload B (already deferred); `-i` planning (to scan-only); control settings C3 and C4; cold runs on CPython; warm samples 5 → 3. If the sparse gate is not green by the end of week 3 plus the reserve, week 4 runs the trigram-only matrix and the README headline reads "partial scope: trigram only".

**Stretch, only after M4:** an `info` command; workload B; promoting `-w`, `-l`, `-c`, `-o` from scan-only to planned, each with gate cases.

### Definition of done

- `make check` and `make gate` are green on `main` for every implemented backend, each gate run inside a trusted session against a committed seal record.
- `make reproduce` rebuilds every headline table from committed raw data; `make bench` reruns the measurements on the host.
- The README states the hardware, the pinned commits, the ripgrep version and executable digest, the sparse cap actually used, the trusted-session condition and the honest scope, and every number links to `results/`.
- The README shows where ripgrep wins and gives the break-even table with its `never` and unbounded rows.

---

## 9. Risks

| Risk | Likelihood | Mitigation |
| --- | --- | --- |
| The planner drops a match. | Medium; the worst failure this project can have. | Obligations S1–S4 tested separately; exact sets never shortened; explicit algebra; matching-line construction; exhaustive small oracles; zero-tolerance gate; any doubt widens to `ALL` or to a scan. Every mismatch becomes a permanent regression case. |
| A pattern ripgrep rejects produces "no match" instead of an error. | Medium | The validate run on every empty candidate set; LF, unsupported forms and budget exhaustion go straight to ripgrep; rule E in the gate. |
| `-i` planning has a hole in Unicode folding. | Medium | Every non-ASCII scalar widens; classes expanded before the cap; the listed gate cases; scan-only fallback if they are not green by the end of week 2. |
| Reference and verifier see different bytes or print different paths. | Medium | One tree, explicit `.` and `./` spelling, `--in0=-`, a defined path domain, and fixtures for each case, run against the pinned binary on both platforms. |
| The exported tree or index is altered, resealed or swapped after the build. | Low | Exactness is claimed only inside a trusted session: `verify --expect` against a seal record stored outside the directory, before and after every gate and benchmark session. Bare verify is diagnostic only; search-time checks are documented as best effort. |
| The reader assumes gram parameters the writer did not use. | Medium once the cap can be lowered | The query scheme is built only from the sealed `backend_params`; mismatches are refused before lookup; both caps are gated with the `abaaaaaab` witness. |
| A different `rg` runs than the one pinned. | Low | Executable hash, not version string, checked by every command including `search`; substitution test. |
| Ripgrep wins outright; interpreter start and a second process are a fixed cost. | High | Publish it. Per-phase times and the wrapper control show where the time goes. A persistent process is named as future work, not built. |
| A single large file or line breaks the memory gate. | Medium | Chunked reading, capped per-file set with mid-file spill, bounded in-flight batches; pilot on the largest files in week 1 with decision rules fixed in advance. |
| Pure-Python sparse build is too slow on Kubernetes. | Medium | Measured in the week-1 pilot. Fixed rule: above a projected 3 hours, build with cap 8 (stored and sealed; the memory gate still applies); then profile. Native code only as a measured `perf/` change. |
| The sparse cover takes all of week 3. | Medium | Soundness needs the cover to be a subset of `build_all`, not to be minimal. The 4-hour reserve goes here first. Trigram-only is the declared partial result. |
| Sparse brings no benefit, or a larger index for the same candidates. | Medium | That is an outcome of the controlled comparison and is reported with numbers. |
| The benchmark host is not reinstalled in time. | Medium | CI carries the correctness gate; the Kubernetes gate and all timings wait for the host. If it is still down in week 3, the README ships with gate results and builds only, says so, and timings follow. |
| The cache reset does not do what the label says. | Medium | `fincore` pilot, predeclared failure criteria, whole-block repeats, exact procedure in every caption. No cold numbers on Windows. |
| Host time exceeds what is available. | Medium | A 12-host-hour budget that counts builds, gates and reruns; warm and cold pilot blocks in week 3; a fixed reduction order and a stop rule (section 6.10). |
| M1 is overloaded. | Medium | An end-to-end checkpoint and the host check come first; cuts start at hour 6 if it slips; `info` is deferred. |
| The CPython index build is too slow for CI. | Medium | Cache accepted only after trusted verification against the committed seal; otherwise a subset in CI plus the full gate on the host, both committed. |
| A new ripgrep release changes output or flags. | Low | Version and binary digest pinned and checked; an upgrade is its own PR with a full gate run. |
| The workload or thresholds are tuned to the index. | Medium | Thresholds fixed in this document; workload A frozen by hash before any timing; a separate development query set. |
| The owner does not approve a departure in section 3.5. | Low | Each has a stated fallback; D7 is the only structural one and is settled before M1 starts. |

---

## 10. Interview questions I should be able to answer

1. **Why can an n-gram index give false positives but never false negatives? What would break that?**
   Every gram the query asks for is necessary for a match, so removing files that lack one is safe; having the grams is not sufficient, so ripgrep verifies. It breaks if the planner requires something a match need not contain, if build and query disagree on what a gram is, or if a shortcut narrows instead of widening. Section 4.6.
2. **Why must `foo|a` search the whole corpus?**
   A file can match through the `a` branch alone, and `a` is shorter than any gram; `Or(x, ALL)` is `ALL`.
3. **You capped the exact set at 64 strings. What happens at string 65?**
   The set is dropped, not shortened: a shortened string is not a complete match. The seven-class counter-example. Prefixes and suffixes may be shortened because a prefix of a prefix is still a prefix.
4. **Walk through `foo(bar|baz)+\d{3}`.**
   Exact `{foobar, foobaz}`; `+` keeps prefix and suffix but drops exactness; `\d{3}` is a wide class. Result: `Or(Lit(foobar), Lit(foobaz))`.
5. **What is a sparse n-gram and why is the covering query sound?**
   A substring whose two end-pair weights beat every pair weight inside. That depends only on the substring's own bytes, so an eligible substring of a required literal is eligible in every line containing it. Soundness needs the cover to be a subset of those; it does not need it to be minimal.
6. **Why is the sparse candidate set never larger than the trigram one for a literal?**
   Every trigram occurrence extends to a maximal eligible interval, and a document with that interval has the trigram. With exact keys and no shortcuts only.
7. **What happens with equal weights?**
   The inequality is strict, so a tie with an interior pair means "not eligible", decided identically at build and query time, and tested against a brute-force oracle with tie-heavy tables.
8. **Why do hashed keys not hurt correctness?**
   A collision merges two posting lists: longer list, wider candidate set, and verification removes the extras. What does hurt is the reader and writer disagreeing on the gram definition, for example the maximum length: `abaaaaaab` at 16 against an index built at 8. So the reader takes its parameters from the sealed index.
9. **An empty candidate set means exit code 1, right?**
   Not until ripgrep has compiled the pattern. Soundness is about matches; a pattern inside my grammar can still be rejected. Hence the validate run.
10. **How does posting-list skew change the intersection strategy?**
    Similar lengths: one pass (a set intersection in CPython). Very different lengths: look each element of the short list up in the long one, `O(m log n)` with independent binary searches; true galloping would give `O(m log(n/m))`, which I did not implement. Start with the shortest list and stop on empty.
11. **Build an index larger than RAM.**
    Bound the unit of work: chunked reads with carry-over, a capped per-file set that spills mid-file, sorted runs, a k-way merge with bounded fan-in that removes duplicates. Peak memory is set by the caps, not the corpus, and is checked by a pilot before the full build.
12. **`-i` without a second index: what can go wrong?**
    `-F -i` skipping the expansion; `K` and `ſ`; a combining mark that folds to a letter; a class that grows past the cap once folded. Why every non-ASCII scalar is widened.
13. **Why is the output byte-identical to ripgrep, and what did that force?**
    The verifier is ripgrep; one exported tree; the same `./` path spelling on both sides; candidates fed through `--in0`; doc ids in `--sort path` order, which is component-wise; errors from a real ripgrep run.
14. **What exactly do you trust, and how could a search be wrong without a bug?**
    The claim holds inside a trusted session: the directory matches a seal record kept outside it. Checksums stored next to the data show consistency, not provenance: a wrong posting can be resealed locally. The seal shows the bytes are the builder's; S3 is what says the builder was right. An edit to a non-candidate file is invisible to a single search, which is why verification brackets every session and is counted in the fixed cost.
15. **What must a cold-cache benchmark control?**
    What is cold and what is deliberately warm, how eviction is done and checked, never excluding a sample by its outcome, interleaving systems per repetition, keeping hashing outside the timer. Why I report nothing cold from Windows.
16. **Is your speed-up due to the index?**
    Only the part that survives the wrapper control and the matched thread and memory-map control. Skipping the directory walk and reading a few files with different access settings are separate effects.
17. **When does the index cost more than a scan, and how is break-even defined?**
    No usable literal, candidates that are most of the corpus, or a fixed start-up cost larger than a warm scan of a small tree. `N* = ceil(F / d)` with the fixed cost including verification, `never` when `d ≤ 0`, and an unbounded upper end when the interval for `d` includes zero.
18. **Design this for a 100 GB monorepo that changes every second.**
    What I did not build: a commit-anchored base index with an overlay of changed files that are always scanned, shards, a persistent process, trained weights, a native indexer; and which of those my measurements point to first.

---

## Appendix A. Review disposition

Findings are numbered as in `docs/SPEC_REVIEW.md`.

### A.1 First review (revision 1)

| # | Finding | Disposition | Where |
| --- | --- | --- | --- |
| 1 | Exact sets shortened on overflow | Adopted. Exact sets are never shortened; overflow makes the node unknown; affixes derived separately; sizes computed before allocation; budgets for pattern, AST, expansion and literal bytes; algebra stated; caps tested on both sides. | 4.5, 4.6 (S1, S4) |
| 2 | Case-folding holes | Adopted, keeping query-time expansion as the owner decided rather than scanning all `-i`. Fold after parsing for `-F` and regex; K/S specials; every non-ASCII scalar widened; classes expanded before the cap; unfamiliar class syntax not planned; gate cases added; scan-only fallback if not green in week 2. | 2.2, 2.3, 4.5, 5.4 |
| 3 | Empty candidates do not certify a valid regex | Adopted. Validate run over an empty stream; LF, unsupported forms and budget exhaustion go straight to the reference; rule E and its cases; no batching, so errors are compared once. | 2.4, 4.6, 5.2, 5.3 |
| 4 | Reference and verifier must see the same bytes | Adopted with one change. Explicit `.` and `./` spelling, identical common flags, `--in0=-` (confirmed in the 16.0.0 sources), stdin never guessed, path fixtures, exit code and diagnostics checked independently. **Change:** paths outside the supported domain are excluded from the manifest and counted per reason, not a build failure (owner decision); they are absent on both sides. | 2.5, 5.1–5.4 |
| 5 | Snapshot trust boundary | Adopted: the verified-immutable-export model. Exactness only after `trigrep verify`; seal as the trusted digest; search-time checks best effort and listed; tests for edit, addition, deletion, replacement and damage; verify untimed but counted in the fixed cost. | 4.2, 4.7, 6.8 |
| 6 | Bound the unit of work | Adopted. Chunked reads with 15-byte carry, capped per-file set with mid-file spill, bounded in-flight batches, true merge with duplicate removal (disjoint-run concatenation dropped), week-1 pilot with fixed decision rules, gate metric and units defined, sampler in week 1. The reviewer's Kubernetes counts are quoted as unverified. | 4.4, 8 |
| 7 | Strengthen the oracles | Adopted. Brute-force all/maximal oracles, every embedded substring, lengths 15/16/17, ties, UTF-8 slices, `None` as no constraint, collisions and dense skips tested for recall only, positive witnesses, matching-line construction, `rg` as primary oracle, candidate sets checked before fallback, "prove" replaced by "check on the frozen suite". | 1, 4.6 |
| 8 | Separate wrapper cost from index benefit | Adopted. Per-phase stats, `--force-scan` control, matched `--no-mmap -j1` control, environment cleared, binary digest recorded, same tree, bounded posting cache, no per-query weight table, `--version` no longer used as a floor. | 4.5, 6.2, 6.11 |
| 9 | Cache controls and timed boundary | Adopted. Privilege limited to eviction, real-CLI warm-up on a separate small index, `fincore` pilot, predeclared failure criteria with whole-block repeats, no outcome-based exclusion, frozen cold ids, per-repetition interleaving, hashing outside the timer, bounded spools, exit codes checked. | 6.4, 6.5 |
| 10 | Protect workload and estimator | Adopted. Thresholds fixed here; separate development queries; sampling rules, disjoint bins, shortfall rule, S4 split, fallback classes per backend, "balanced synthetic mix" label, per-run tails, paired summaries, cold results descriptive, bootstrap on paired differences, unbounded upper break-even, verification in the fixed cost. | 4.5, 6.3, 6.7, 6.8 |
| 11 | Miss rates are not selectivity | Adopted, and workload B is deferred to an optional stretch. If attempted: tool semantics first, exclusive mapping, unmapped mass, miss rates descriptive only, no session-amortisation claim, aggregates only. | 7.2 |
| 12 | Reschedule around both gates | Adopted: the reviewer's four-week plan with a 4-hour reserve, gates per implemented backend, one final timing pass, reduced matrix with a host-time estimate, validated CI caches. `git grep`, `explain`, codec and threshold experiments removed; extra output modes are scan-only. **Partly different:** `-i` planning stays in week 2 as the last item, with the scan-only fallback, because the owner chose to keep it. | 2.2, 5.4, 6.6, 6.10, 8 |
| 13 | Governing contract | Adopted. Rules referred to as `AGENTS.md`; departures listed for owner approval with fallbacks; one flag matrix; `-U` and `-P` refused; explicit manifest instead of default discovery stated; timings labelled service time. | 2.2, 2.5, 3.5 |
| 14 | Reproducible disk format | Adopted. BLAKE2b with `digest_size=8`, byte order for both keys, golden vectors, `SEAL` for `meta.json`, bounds checks, per-file data kept out of `meta.json`. | 4.2 |
| 15 | Complexity and evidence claims | Adopted. `O(m log n)` named as the implemented method; no past-tense measurement claims; ripgrep digest pinned in `tools/ripgrep.lock`; the 15.2.0 development binary noted as not evidence. | 4.3, 5.1, 10 |

### A.2 Second review (revision 2)

First-round findings that the second review marked partially resolved are closed by the second-round items shown.

| First-round finding | Second-round status | Closed by |
| --- | --- | --- |
| 4 same bytes on both sides | partial: directory aliases | second-round 3 |
| 5 trust boundary | partial: optional seal, stats after verify | second-round 1 and 3 |
| 6 unit of work | partial: export and files larger than a batch | second-round 4 |
| 8 wrapper cost | partial: shared tree, unnamed controls | second-round 3 and 6 |
| 10 workload and estimator | partial: cold intervals, screening | second-round 7 |
| 12 schedule | partial: early work, cold units, host budget | second-round 6 |
| 14 disk format | partial: path-table bounds, decoded counts | second-round 4 |
| 15 evidence claims | partial: archive versus executable hash | second-round 5 |

| # | Finding | Disposition | Where |
| --- | --- | --- | --- |
| 1 | BLOCKER: anchor verification outside the directory | Adopted. Seal record written outside the index at build time and committed under `results/seals/`, bound to commit, manifest, format and backend parameters. `verify --expect` is the only trusted verification and is required for gates, benchmarks, exact sessions and restored caches; bare verify is labelled diagnostic. Verification brackets each session; links rejected at root, intermediate directories and index files; tests for a resealed wrong posting and a substituted valid index; the seal is stated not to establish posting completeness. | 3.7, 4.2, 4.7, 5.4, 5.5 |
| 2 | BLOCKER: bind the sparse cover to the stored maximum | Adopted. `backend_params` record the lengths, weight and key scheme actually used; the query scheme is constructed only from them; incompatible or mismatched parameters are refused before lookup; both caps gated with the `abaaaaaab` witness, cross-configuration tests and boundary lengths 7–9 and 15–17; lowering the cap does not waive the memory gate. | 4.1, 4.4, 4.5, 4.6, 5.4 |
| 3 | MAJOR: exported namespace and stats | Adopted. Component-alias and file/directory conflicts excluded before writing; walked path set including directories compared exactly; `--in0=-` fed binary native-prefixed UTF-8 records in doc-id order, with the note that sorting does not reorder input roots; two non-adjacent survivors gated on both platforms; `verify` checks size and `mtime_ns`; one shared export for both backends, export cost charged to each standalone build figure. | 2.5, 4.2, 4.7, 5.2, 5.4, 6.2, 6.9 |
| 4 | MAJOR: resource and format gaps | Adopted. Descriptor queue, oversized singleton batches, streamed validation, hashing and export; 9 MiB single-line fixture; overflow refused on write; record alignment, path slices, offsets beyond the header and exact decoded counts validated; malformed fixtures with digests recomputed. | 4.2, 4.4, 4.6 |
| 5 | MAJOR: pin what executes | Adopted. Archive and executable hashes recorded separately; every command including `search` checks the executable hash; one verified executable per command for all four roles; substitution test. The per-search hashing cost is measured as its own phase. | 5.1, 5.4, 6.2 |
| 6 | MAJOR: experiment and calendar | Adopted. M0 folded into M1 with an end-to-end checkpoint and host check first and `info` deferred; cold arithmetic corrected to 240 blocks and 720 launches with a reset and warm-up before each system; warm and cold pilot blocks; projection includes 12 builds, gates, verification and reruns; 12-host-hour stop rule; four control settings named and counted. Schedule kept at four weeks, using the declared cuts. | 6.4, 6.6, 6.9, 6.10, 8 |
| 7 | MINOR: freeze and reporting rules | Adopted. Selection independent of the sparse backend; output cap screened with the reference before the freeze and a later overflow is a failed run; cold S4 ids specified (3 + 2) with the shortfall rule; bootstrap intervals for warm results only. | 6.3, 6.5, 6.8 |
| 8 | MINOR: case-fold tests must exercise filtering | Adopted. `[K]` closure corrected to three scalars; Kelvin-sign and long-s target files; filler files to avoid dense skips and the threshold; pre-fallback candidates asserted. | 4.5, 5.4 |
