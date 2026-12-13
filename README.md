# Trigrep

Exact indexed regex search over a pinned git snapshot. The index only narrows
the set of files; the pinned ripgrep reads the candidates, so the output is
ripgrep's output, byte for byte.

**Status: milestone M3 of 4.** Both backends, trigram and sparse n-grams, are
built and gated against ripgrep on both corpora. The latency comparison comes
in M4 ([roadmap](docs/roadmap.md)). Until then this README makes no speed
claims.

## Problem

Coding agents run regex searches constantly. ripgrep reads every file on every
query, which is fine on a small repository and slow on a large monorepo. An
index can shrink the set of files that must be read, but only if it never
hides a real match.

This project is modelled on Cursor's post
["Fast regex search: indexing text for agent tools"](https://cursor.com/blog/fast-regex-search)
(Vicent Marti, March 2026), which describes trigram indexes and **sparse
n-grams** with a covering query, but publishes no index size, build time or
latency figures. Measuring those honestly is the point here. Other sources:

- Russ Cox, [Regular Expression Matching with a Trigram Index](https://swtch.com/~rsc/regexp/regexp4.html) (2012): the regex-to-trigram query analysis.
- Zobel, Moffat and Sacks-Davis, [Searching Large Lexicons for Partially Specified Terms using Compressed Inverted Files](https://www.vldb.org/conf/1993/P290.PDF) (VLDB 1993).
- GitHub, [The technology behind GitHub's new code search](https://github.blog/engineering/architecture-optimization/the-technology-behind-githubs-new-code-search/) (2023).
- [ripgrep](https://github.com/BurntSushi/ripgrep) by Andrew Gallant, version 16.0.0: the baseline, the verifier and the definition of correct output.

The full specification is [docs/SPEC.md](docs/SPEC.md).

## Architecture

```mermaid
flowchart LR
  git[(pinned commit)] -->|ls-tree, cat-file| export[read-only tree/ + file table]
  export --> build[bounded build: trigram or sparse n-grams] --> idx[(lookup.bin, postings.bin, meta.json)]
  idx --> seal[seal record kept outside the index]
  q[pattern] --> plan{plannable?}
  plan -->|yes| look[posting lookups] --> rgc[rg over candidate files]
  plan -->|no| rgs[rg over the whole tree]
```

Layers (`domain`, `application`, `adapters`, `entrypoints`) and the composition
root are described in [ADR-0001](docs/adr/0001-architecture.md).

## Quick start

Needs [uv](https://docs.astral.sh/uv/) and git.

```sh
make setup                       # environment, hooks, pinned ripgrep (hash-checked)
make check                       # lint, types, tests
make corpora                     # fetch CPython v3.14.0 and Kubernetes v1.34.0 (depth 1)
make index CORPUS=cpython        # export, build, seal (BACKEND=sparse for sparse n-grams)
uv run trigrep search --index indexes/cpython -F 'PyErr_SetString'
make verify CORPUS=cpython        # trusted verification against the seal record
                                 # (make index rewrites results/seals/<corpus>-trigram.json)
```

`make help` lists every target. A rebuilt export has new file timestamps and
therefore a new seal; verify a fresh build against the record it wrote
([ADR-0002](docs/adr/0002-verified-export-and-seal.md)).

## Results

**M1 numbers are from a cloud VM (instabox: AMD EPYC, 4 vCPU, 8 GiB, Debian 13),
not from the benchmark host**, which is being reinstalled. They size the work and
check the memory gate. They are not benchmark results, and there are no latency
numbers yet. All runs were made at commit `1d87555` with a clean tree. Each
result directory holds `command.txt` and a hardware and software manifest.

| Trigram build, 3 workers | CPython v3.14.0 | Kubernetes v1.34.0 |
| --- | --- | --- |
| manifest files / text bytes | 5,054 / 103.8 MB | 27,022 / 236.2 MB |
| build wall time (export + index) | 14.4 s | 41.7 s |
| peak summed PSS of the build processes (gate 2 GiB) | 471 MiB | 711 MiB, pass |
| index size (lookup + postings) as share of text | 15.8% | 15.0% |
| trusted verification | 1.6 s | 4.4 s |

Raw data: [build_cost](results/build_cost/), [corpora](results/corpora/),
[seals](results/seals/), [capacity_pilot](results/capacity_pilot/),
[import_time](results/import_time/). Details and the pilot's accuracy (its first
estimator was 5 to 7 times too low and was replaced) are in
[docs/design.md](docs/design.md#capacity-estimates).

**Correctness gate (G1).** Every query of the frozen, synthetic workload A (240
per corpus, 8 strata) is run through the CLI in ordered and unordered mode and
compared byte for byte with ripgrep, inside a trusted session.

| G1, instabox VM | CPython trigram | CPython sparse | Kubernetes trigram | Kubernetes sparse |
| --- | --- | --- | --- | --- |
| mismatches | 0 | 0 | 0 | 0 |
| planned / no candidates / scanned | 188 / 16 / 36 | 175 / 29 / 36 | 176 / 18 / 46 | 167 / 27 / 46 |
| S1-S6 planned or answered without candidates | 96.7% | 96.7% | 92.8% | 92.8% |

Raw data: [results/gate](results/gate/). Sparse builds (max_len 16) peaked at
968 MB (CPython) and 675 MB (Kubernetes) of summed PSS, within the 2 GiB gate.
The first Kubernetes sparse build failed that gate at 5.4 GB and is kept in
[build_cost](results/build_cost/) with the cause. Sparse build times were
measured while other jobs loaded the shared VM, so they are not reported as
build costs.

Start-up cost on the same VM: importing trigrep's search path takes 65.2 ms p50,
against 187.4 ms p50 for importing only the libraries the engineering rules name
by default ([ADR-0003](docs/adr/0003-stdlib-only-runtime.md)).

## Design decisions

- [ADR-0001](docs/adr/0001-architecture.md) layered architecture, single composition root
- [ADR-0002](docs/adr/0002-verified-export-and-seal.md) search a verified read-only export, trusted through an external seal
- [ADR-0003](docs/adr/0003-stdlib-only-runtime.md) standard library only on the runtime path
- [ADR-0004](docs/adr/0004-index-format.md) on-disk index format v1
- [ADR-0005](docs/adr/0005-case-insensitive-planning.md) plan `-i` by widening the query, not by folding the index
- [ADR-0006](docs/adr/0006-sparse-grams.md) sparse n-grams: definition, covering query and stored parameters
- [Why the index never drops a match](docs/soundness.md): the soundness argument behind the gate

## Limitations

- One immutable snapshot; no live edits, no incremental update.
- Pure Python indexer and wrapper; one query at a time.
- Patterns outside the planner's regex subset, and the flags `-v -w -x -S -l
  -c -o`, run a full ripgrep scan (spec §2.2, §2.3).
- Exactness is claimed only inside a trusted session (a passing
  `verify --expect` against a seal record kept outside the index).
- The planned benchmark host (a 4-core i5-8250U home server) is unavailable.
  Numbers come from a shared cloud VM (instabox) and from dedicated Kaggle CPU
  sessions, and every table names its host.

## Roadmap

See [docs/roadmap.md](docs/roadmap.md).

## Licence of the corpora

CPython (PSF-2.0) and Kubernetes (Apache-2.0) are fetched at pinned commits and
never committed here.
