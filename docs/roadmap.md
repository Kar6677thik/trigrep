# Roadmap

Milestones from `docs/SPEC.md` §8. One branch and one pull request each.

| # | Branch | Status |
| --- | --- | --- |
| M1 Reference and bounded trigram build | `feat/m1-reference-trigram-build` | merged (#1) |
| M2 Planner and trigram gate | `feat/m2-planner-trigram-gate` | merged (#4) |
| M3 Sparse backend and second gate | `feat/m3-sparse-gate` | merged (#5) |
| M4 Final comparison and ship | `exp/m4-comparison` | merged (#6) |

## M1: done

- Repository tooling: uv, ruff, `mypy --strict`, pytest with hypothesis,
  pre-commit, commit-msg hook, CI on Ubuntu and Windows with a coverage gate
  and `pip-audit`.
- `tools/ripgrep.lock` with archive and executable hashes for Linux and
  Windows; `scripts/fetch_ripgrep.py`.
- Path domain, streaming export, trigram build in bounded memory, `mmap`
  reader, seal records, trusted and diagnostic `verify`.
- `search -F` planned through the index; every other accepted flag runs the
  reference scan; empty candidate sets validate the pattern with ripgrep.
- ADR-0001 to ADR-0004.
- Corpus manifests, capacity pilot, import-time comparison and both trigram
  builds, measured on the instabox VM.

## M1: open, carried forward

- **Benchmark host.** The home server is still being reinstalled. The M1
  builds ran on the instabox VM and are labelled that way. The Kubernetes
  memory gate must be re-run on the benchmark host before M4, together with
  the cgroup `memory.peak` cross-check of spec §4.4, which the VM run did not
  include.
- Path and invocation fixtures run in CI on both platforms. The test that
  needs a file symlink is skipped on Windows when the account lacks the
  privilege to create one; it runs on Linux.

- The capacity pilot's first estimator (byte-scaling the whole subset)
  projected 5 to 7 times too few postings. It was replaced by a stratified
  estimator before the committed run, which lands within 18%. Its time
  projections are still unreliable; they are not used for decisions.
- The search path imports in 65 ms against an 11.6 ms interpreter floor.
  M2 checks with `-X importtime` whether build-only modules
  (`concurrent.futures`, the writer) are imported on the search path.

## M2: done

- Strict subset parser with budgets, Cox-style literal analysis with the caps
  of spec §4.5, query algebra, evaluator with dense skip and posting budget,
  all query outcomes, `--stats`.
- `-i` planned by widening the query (ADR-0005); its pre-fallback gate cases
  pass, so `-i` stays in the planned row.
- Workload A drawn and frozen for both corpora (`workloads/A/`).
- `docs/soundness.md`; G2, G3 and the S1/S4 property tests in CI; G1 on
  CPython as a CI job; G1 on Kubernetes run on the instabox VM and committed
  under `results/gate/`.

## M3: done

- Sparse n-grams (ADR-0006): `build_all`, the maximal-gram cover, BLAKE2b
  keys, parameters stored and sealed, a reader refuses any other cap. S2+
  brute-force oracles at both caps under five weight tables, the `abaaaaaab`
  witness, P-sub, and the differential tests for trigram, sparse-16 and
  sparse-8.
- Both sparse indexes built within the 2 GiB memory gate (968 MB and 675 MB of
  tree PSS); G1 with the sparse backend passes on both corpora with zero
  mismatches. CI runs G1 for both backends on CPython.
- The first Kubernetes sparse build failed the memory gate at 5.4 GB: merged
  runs were joined in memory. Fixed by streaming them; the failed run is kept.
- `bench/run.py` with warm, cold and control experiments; `bench/kaggle/` runs
  experiments on a Kaggle CPU session; `bench/project.py` computes the
  host-time projection.
- Pilots: one block per stratum and corpus for warm and control on Kaggle and
  on the instabox VM, and cold on the VM. Projection H = 5.6 host hours against
  the 12-hour budget, so the full matrix runs without reductions
  (`results/host_time/`).

## M3: findings that shape M4

- **Hosts.** The benchmark host is still unavailable. Kaggle CPU sessions are
  dedicated and start on a fresh boot, but their `/proc/sys` is read-only, so
  cold runs are impossible there. The instabox VM can drop caches, but it is
  shared with other work and cannot be rebooted. M4 therefore runs warm
  latency, wrapper control and build cost on Kaggle, one session per
  repetition and each with its own G1 gates, and cold latency with its own
  build repetitions on the VM. Every table names its host.
- **Pilot medians.** These are pilot figures, not results: warm on CPython,
  ripgrep took 38 ms (VM) or 72 ms (Kaggle) against about 118 or 272 ms for
  either trigrep backend. Interpreter start-up dominates trigrep's warm time.

## M4: done

- `analysis/`: the report generator (`make report`). It selects result
  directories by measuring commit, skips pilots and dirty trees, lists voided
  runs, and writes `results/report/`: warm percentiles per run, paired
  per-query comparisons by stratum, cold descriptive tables, the wrapper
  control, build cost, break-even with a seeded bootstrap interval (warm) or a
  point value (cold), and the selectivity of both backends.
- Final pass at `5d0b533`: three Kaggle sessions (builds, four G1 gates and
  warm latency each; wrapper control in the first) and one VM pass (four G1
  gates, cold latency, three build repetitions). 16 gates, 0 mismatches; no
  voided run.
- A measurement error was found in the first final pass (`f718f23`): the
  runner's `Popen.wait(timeout=...)` polls with sleeps of up to 50 ms and
  rounded every sample up. trigrep's own wait on ripgrep had the same loop.
  Both fixed; the quantized runs are kept with a note.

## M4: findings

- **Warm, ripgrep wins on CPython** on every query (median ratio 3.7). On
  Kubernetes trigrep wins the selective strata (S1, S3 to S5) and loses the
  broad ones; the balanced mix is about even by median and worse by mean, so
  a warm index never repays its build on that mix.
- **Cold, the index wins**: median 93 against 144 ms (CPython) and 112 against
  600 ms (Kubernetes), reading 6 to 12 times fewer sectors. Cold break-even on
  the balanced mix is 122 queries (Kubernetes, trigram) to 4,203 (CPython,
  sparse).
- **The wrapper's fixed cost dominates**: about 175 ms per query on Kaggle
  (C2 / C1). With access matched, the index alone makes Kubernetes 2.6 times
  faster (C4 / C3 = 0.39).
- **Sparse n-grams are more selective but not faster**: a third of the lookups
  and of the decoded postings, a third of the candidates, at 7 to 13 times the
  index size and 5 to 7 times the build time.

## Future work (not scheduled)

- A persistent query process, to remove interpreter start-up from every query:
  the M4 wrapper control puts that cost at about 175 ms per query.
- Another posting codec or intersection method.
- Workload B (agent-informed pattern mix), spec §7.2.
- Cold runs on a dedicated host with more than one repetition per query.
