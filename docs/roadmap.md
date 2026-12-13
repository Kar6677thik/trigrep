# Roadmap

Milestones from `docs/SPEC.md` §8. One branch and one pull request each.

| # | Branch | Status |
| --- | --- | --- |
| M1 Reference and bounded trigram build | `feat/m1-reference-trigram-build` | merged (#1) |
| M2 Planner and trigram gate | `feat/m2-planner-trigram-gate` | in review |
| M3 Sparse backend and second gate | `feat/m3-sparse-gate` | next |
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

## M3: next

Sparse n-gram backend (`build_all`, `build_covering`, BLAKE2b keys,
parameters stored and sealed, both caps gated), sparse gate, benchmark
harness and its pilot, host-time projection.

## Future work (not scheduled)

- A persistent query process, to remove interpreter start-up from every query.
- Another posting codec or intersection method.
- Workload B (agent-informed pattern mix), spec §7.2.
