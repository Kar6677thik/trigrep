# Roadmap

Milestones from `docs/SPEC.md` §8. One branch and one pull request each.

| # | Branch | Status |
| --- | --- | --- |
| M1 Reference and bounded trigram build | `feat/m1-reference-trigram-build` | merged (#1) |
| M2 Planner and trigram gate | `feat/m2-planner-trigram-gate` | merged (#4) |
| M3 Sparse backend and second gate | `feat/m3-sparse-gate` | in review |
| M4 Final comparison and ship | `exp/m4-comparison` | planned |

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

## M4: next

Final `build_cost`, `selectivity`, `warm_latency`, `cold_latency` and
`wrapper_control` runs, break-even and backend comparison, analysis scripts,
README results.

## Future work (not scheduled)

- A persistent query process, to remove interpreter start-up from every query.
- Another posting codec or intersection method.
- Workload B (agent-informed pattern mix), spec §7.2.
