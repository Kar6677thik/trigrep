# Trigrep

Exact indexed regex search over a pinned git snapshot. The index only narrows
the set of files; the pinned ripgrep reads the candidates, so the output is
ripgrep's output, byte for byte.

**Status: all four milestones done.** Both backends, trigram and sparse
n-grams, pass the byte-for-byte gate against ripgrep on both corpora. The short
answer from the [results](#results): with a warm page cache ripgrep wins on
CPython (104 MB) by about 3.7 times per query, and the two are roughly even on
Kubernetes (236 MB), where trigrep wins selective queries and loses broad ones.
With a cold page cache trigrep is 1.4 to 1.5 times (CPython) and about 5 times
(Kubernetes) faster on the median query. Sparse n-grams read a third of the
postings but are not faster end to end.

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

Every number below comes from [results/report/report.md](results/report/report.md),
which `make report` regenerates from the committed raw data of measuring commit
`5d0b533` (listed in [analysis/measuring_commits.txt](analysis/measuring_commits.txt)).
Each result directory holds `command.txt`, the raw samples and a hardware and
software manifest. The planned benchmark host was unavailable, so two hosts were
used, and every table names its host:

- `kaggle-cpu`: a dedicated Kaggle CPU session (Intel Xeon 2.2 GHz, 4 vCPU),
  fresh boot per session, one session per repetition. It cannot drop the page
  cache, so it runs the warm experiments. Sessions differ in speed: session 2 took 25 to 35% less time than sessions 1
  and 3, which is most of the spread shown below.
- `instabox-vm`: a shared cloud VM (AMD EPYC, 4 vCPU, 8 GiB). It can drop the
  page cache, so it runs the cold experiment, with its own build repetitions.
  Its load at the start and end of each run is recorded in the manifest.

**Workload A is synthetic**: 240 queries per corpus drawn from each corpus's own
identifiers, 30 in each of 8 strata (S1 to S7 are indexable shapes; S8 is the
shapes the planner sends to a full scan). An "all" figure is a balanced
synthetic mix, not a measured real-world mix.

### Correctness

G1 runs every workload query through the CLI in ordered and unordered mode and
compares the output byte for byte with ripgrep, inside a trusted session: 16
gates at `5d0b533` (both backends, both corpora, the VM and each Kaggle
session), **0 mismatches**. CPython: 204 of 240 queries planned or answered
without candidates; Kubernetes: 194 of 240; the rest scan by design
([results/gate](results/gate/)).

### Warm latency (kaggle-cpu)

Pooled p50 / p95 / p99 in ms; each cell gives the range over the three runs
(1,200 samples per system and run).

| corpus | system | p50 | p95 | p99 |
| --- | --- | --- | --- | --- |
| CPython | ripgrep | 39-56 | 44-63 | 58-83 |
| CPython | trigrep trigram | 132-211 | 173-262 | 197-299 |
| CPython | trigrep sparse | 129-207 | 167-256 | 198-290 |
| Kubernetes | ripgrep | 169-234 | 197-277 | 238-330 |
| Kubernetes | trigrep trigram | 150-229 | 350-498 | 547-741 |
| Kubernetes | trigrep sparse | 137-212 | 336-475 | 516-690 |

Per query (median over all samples), ratio = trigrep / ripgrep:

- **CPython (104 MB): ripgrep wins.** It is faster on all 240 queries for both
  backends; median ratio 3.70 (trigram) and 3.66 (sparse), about 140 ms slower
  per query. The wrapper's fixed cost (about 175 ms, see the wrapper control) is
  several times ripgrep's whole search on a corpus this size.
- **Kubernetes (236 MB): mixed.** trigrep wins the selective strata S1, S3, S4
  and S5 (median ratio 0.84 to 0.90, 22 to 34 ms faster) and loses S2, S6, S7
  and S8 (1.28 to 1.79). Over the balanced mix the median ratio is 0.98
  (trigram; ripgrep faster on 115 of 240 queries) and 0.90 (sparse; 103 of
  240), but the mean is worse because the losses are larger than the wins.

Raw data: [warm_latency](results/warm_latency/).

### Cold latency (instabox-vm, descriptive)

Corpus and index evicted before every launch, executables warm; one cold
repetition of 5 queries per stratum, so this is descriptive, without intervals.

| corpus | system | median (ms), all 40 queries | S8 median (ms) | sectors read per launch |
| --- | --- | --- | --- | --- |
| CPython | ripgrep | 144 | 154 | 231,296 |
| CPython | trigrep trigram | 93 | 245 | 19,176 |
| CPython | trigrep sparse | 103 | 224 | 37,376 |
| Kubernetes | ripgrep | 600 | 634 | 662,296 |
| Kubernetes | trigrep trigram | 112 | 675 | 94,624 |
| Kubernetes | trigrep sparse | 123 | 682 | 77,660 |

With a cold page cache the index pays off: trigrep reads 6 to 12 times fewer
sectors and is about 5 times faster on Kubernetes. ripgrep still wins S8, where
trigrep scans everything plus its own start-up. Raw data:
[cold_latency](results/cold_latency/).

### Wrapper control (kaggle-cpu)

C1 is ripgrep; C2 is trigrep forced to scan everything, so C2 / C1 is the
wrapper's cost. C3 and C4 run ripgrep and trigrep (trigram) with ripgrep's child
held to `--no-mmap -j1`, so C4 / C3 is the index's effect with file access
matched. 3 queries per stratum.

| corpus | C2 / C1 (wrapper cost) | C4 / C3 (index, matched access) |
| --- | --- | --- |
| CPython | 4.30, +175 ms | 1.75, +81 ms |
| Kubernetes | 1.80, +178 ms | 0.39, -326 ms |

The wrapper costs about 175 ms per query on this host: starting Python,
importing trigrep, reading the index and launching ripgrep from it. With access matched, the index makes Kubernetes searches 2.6 times
faster; on CPython it does not recover the wrapper's cost. Raw data:
[wrapper_control](results/wrapper_control/).

### Build cost

F = export + that backend's index + one trusted verification, median (min-max)
over three builds; 3 workers.

| host | corpus | backend | F (s) | peak PSS (MiB, gate 2,048) | index / text | keys |
| --- | --- | --- | --- | --- | --- | --- |
| instabox-vm | CPython | trigram | 15.0 (14.7-15.0) | 368 | 15.8% | 280,471 |
| instabox-vm | CPython | sparse | 99.4 (97.8-100.0) | 836 | 203.2% | 7,128,165 |
| instabox-vm | Kubernetes | trigram | 43.5 (43.2-44.0) | 476 | 15.0% | 312,308 |
| instabox-vm | Kubernetes | sparse | 210.8 (210.6-212.6) | 692 | 106.7% | 6,872,252 |
| kaggle-cpu | CPython | trigram | 38.5 (32.4-38.6) | 356 | 15.8% | 280,471 |
| kaggle-cpu | CPython | sparse | 248.1 (178.3-256.2) | 793 | 203.2% | 7,128,165 |
| kaggle-cpu | Kubernetes | trigram | 117.8 (77.8-123.4) | 469 | 15.0% | 312,308 |
| kaggle-cpu | Kubernetes | sparse | 570.6 (374.6-591.3) | 694 | 106.7% | 6,872,252 |

Every build passed the memory gate, and all six builds of each corpus and
backend (three per host) give the same keys and postings. Raw data: [build_cost](results/build_cost/).

### Break-even

N* = ceil(F / mean per-query saving): how many queries an index must answer to
repay its build. Warm uses the Kaggle runs with a paired bootstrap interval over
queries; cold uses the VM's single cold repetition, point values only.

| corpus | backend | warm, balanced mix | warm, best stratum | cold, balanced mix |
| --- | --- | --- | --- | --- |
| CPython | trigram | never (mean -152 ms) | never | 584 |
| CPython | sparse | never (mean -149 ms) | never | 4,203 |
| Kubernetes | trigram | never (mean -57 ms) | S1: 4,822 (2,887-5,684) | 122 |
| Kubernetes | sparse | never (mean -48 ms) | S4: 17,177 (10,904-18,554) | 597 |

### Trigram against sparse n-grams

From the untimed stats pass of the gates (identical on every host): sparse
grams cut the median lookups per query from 11-12 to 4, the decoded posting
bytes to 35% (CPython) or 29% (Kubernetes), and the median candidate fraction
from 0.34% to 0.10% (CPython) or from 0.17% to 0.06% (Kubernetes). That did
not buy latency: warm, sparse is 0 to 8% faster than trigram per query, and
cold it is not faster at all, because start-up and ripgrep's verification
dominate. It costs 7 to 13 times the index size and 5 to 7 times the build
time (F). Raw data: [gate](results/gate/).

### Earlier measurements

The capacity pilot ([capacity_pilot](results/capacity_pilot/)), the corpus
manifests ([corpora](results/corpora/)) and the import-time comparison behind
[ADR-0003](docs/adr/0003-stdlib-only-runtime.md) ([import_time](results/import_time/):
65.2 ms p50 for trigrep's search path against 187.4 ms for the libraries the
engineering rules name by default) are from M1 on the instabox VM; see
[docs/design.md](docs/design.md#capacity-estimates).

### A measurement error found and fixed

The first final pass (`f718f23`) timed each launch around
`Popen.wait(timeout=...)`, which on Python 3.12 polls with sleeps of up to 50 ms
and rounded every sample up to the next poll. trigrep's own wait on ripgrep had
the same loop. Both were fixed (`5f75119`, `5d0b533`) and everything above was
measured again. The quantized runs are kept with a note
([cold_latency](results/cold_latency/)), as are the before and after pilots of
trigrep's own fix ([warm_latency](results/warm_latency/), `waitfix`): on a
pilot of 3 queries per stratum, the fix made no clear difference to the median
query and saved 17 to 27 ms on Kubernetes full scans.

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
  sessions, and every table names its host. Relative comparisons on 4 vCPU
  hosts, not production absolutes.
- Workload A is synthetic and balanced across strata; no real query log was
  available, so no figure here is a real-world mix (spec §7.2 describes a
  workload B for that).
- Cold latency is one repetition of 5 queries per stratum on a shared VM, so it
  is descriptive. Kaggle cannot drop the page cache, so there is no cold run on
  the host that ran the warm ones.
- Every query starts a Python process; on these hosts that costs about 175 ms,
  which is why ripgrep wins warm on CPython. A persistent query process is
  future work.

## Roadmap

See [docs/roadmap.md](docs/roadmap.md).

## Licence of the corpora

CPython (PSF-2.0) and Kubernetes (Apache-2.0) are fetched at pinned commits and
never committed here.
